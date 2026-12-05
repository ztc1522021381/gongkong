"""极简 agent loop —— 照着 Pi 的结构写，但只用 ASGI 的最终形态。

核心事实：agent = 一个 while 循环
    model(messages, tools) -> 文本 + 工具调用
    -> 执行工具 -> 把结果塞回 messages
    -> 直到模型不再调用工具

这个文件里没有花招。所有复杂度都在 tools.py 和 llm.py 里。
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from llm import StreamDone, TextDelta, ThinkingDelta, ToolCallRequest
from tools import ToolBox, ToolResult


# ------------------------------------------------------------------ events ---
@dataclass
class Event:
    kind: str
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------- agent ---
class Agent:
    def __init__(
        self,
        stream_fn: Callable,
        toolbox: ToolBox,
        system_prompt: str,
        max_turns: int = 30,
        on_event: Callable[[Event], None] | None = None,
        tool_timeout: float = 120.0,
    ):
        self.stream_fn = stream_fn
        self.toolbox = toolbox
        self.system_prompt = system_prompt
        self.max_turns = max_turns
        self.on_event = on_event or (lambda e: None)
        self.tool_timeout = tool_timeout
        self.messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self.usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self.tool_calls_total = 0
        self.turns_used = 0

    def _emit(self, kind: str, **data: Any) -> None:
        self.on_event(Event(kind, data))

    async def run(self, user_message: str) -> str:
        """跑完一轮用户请求，返回最终文本。"""
        self.messages.append({"role": "user", "content": user_message})
        self._emit("user", text=user_message)

        final_text = ""
        for turn in range(1, self.max_turns + 1):
            self.turns_used = turn
            self._emit("turn_start", turn=turn)

            stream = self.stream_fn(self.messages, self.toolbox.schemas())
            done: StreamDone | None = None
            async for ev in stream:
                if isinstance(ev, TextDelta):
                    self._emit("text_delta", text=ev.text)
                elif isinstance(ev, ThinkingDelta):
                    self._emit("thinking_delta", text=ev.text)
                elif isinstance(ev, StreamDone):
                    done = ev

            if done is None:
                self._emit("error", message="流式响应异常结束")
                break

            for k in self.usage_total:
                self.usage_total[k] += done.usage.get(k, 0)

            # 记录 assistant 消息
            assistant_msg: dict[str, Any] = {"role": "assistant", "content": done.text or ""}
            if done.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)},
                    }
                    for c in done.tool_calls
                ]
            self.messages.append(assistant_msg)

            if done.text:
                final_text = done.text
                self._emit("message_end", text=done.text)

            if not done.tool_calls:
                self._emit("turn_end", turn=turn, reason="no_tool_calls")
                self._emit("done", text=final_text)
                return final_text

            # 并发执行工具（但按调用顺序回填，保证消息序列合法）
            self._emit("tools_start", count=len(done.tool_calls))
            results = await asyncio.gather(
                *(self._run_tool(c) for c in done.tool_calls), return_exceptions=True
            )
            for call, res in zip(done.tool_calls, results):
                if isinstance(res, Exception):
                    res = ToolResult(False, f"工具执行异常: {type(res).__name__}: {res}")
                assert isinstance(res, ToolResult)
                self.messages.append(res.as_message(call.id, call.name))

            self._emit("turn_end", turn=turn, reason="tool_calls", results=[r.ok for r in results])

        self._emit("done", text=final_text or "(达到最大轮次上限)")
        return final_text or "(达到最大轮次上限)"

    async def _run_tool(self, call: ToolCallRequest) -> ToolResult:
        self.tool_calls_total += 1
        self._emit("tool_call", name=call.name, args=call.arguments, id=call.id)
        t0 = time.perf_counter()
        # plc.exe 是阻塞子进程，必须进线程池；tool_timeout 真的生效：
        # 超时后放弃等待并回一个失败结果（线程里的子进程自己也有超时，不会挂死）。
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(self.toolbox.call, call.name, call.arguments),
                timeout=self.tool_timeout,
            )
        except asyncio.TimeoutError:
            res = ToolResult(False, f"工具 {call.name} 超过 {self.tool_timeout:.0f}s 未返回，已放弃等待", {"timeout": True})
        dt = (time.perf_counter() - t0) * 1000
        self._emit(
            "tool_result",
            name=call.name,
            ok=res.ok,
            ms=round(dt),
            content=res.content[:400],
            data=res.data,
        )
        return res


# ---------------------------------------------------------------- prompts ---
SYSTEM_PROMPT = """你是 PLC / 工业控制领域的编程助手。你的任务是把用户的控制需求写成 IEC 61131-3 结构化文本（ST），并用仿真验证它真的工作。

## 你的工作流程（严格遵守）

1. 先理解需求，把控制逻辑列成几个状态/条件。
2. 写 ST 代码。
3. 调用 `validate_st` 校验语法和类型。失败就读错误码、调 `explain_error`、改代码，再校验，直到通过。
4. 调用 `simulate_st` 跑扫描周期，用 `inputs` 注入激励、用 `expect` 断言输出。
5. 如果仿真不通过，读轨迹找出是哪个周期哪个变量不对，改代码，回到第 3 步。
6. 拿到「通过」后用 `save_file` 保存候选版，然后向用户简要说明。

## 结论三态（最重要的一条）

`simulate_st` 的返回里带 `verdict`，三选一：

- **通过**：没有违约，且点表里每一条联锁/安全规则都被激励打到并检查通过。
- **未通过**：抓到违约。
- **未判定**：没抓到违约，但有规则「无法解析」或「未覆盖」（触发条件从未成立）。
  **未判定不是通过。** 出现「未判定」时禁止说「仿真通过」「验证完成」「独立判定已执行」这类话。

看到「未判定」时你要做的是：读返回里的规则四态计数，找出哪几条是 `uncovered`，
然后在 `inputs` 里补注入让它的触发条件成立（带「持续 Ns」的规则要连续注入足够多周期，
N×1000/scan_ms 个周期，例如 10s @10ms = 1000 个周期），重新 `simulate_st`。
不要靠少写激励来换「没有违约」—— 那是把裁判骗过去，不是把程序写对。

只有 `verdict=pass` 才允许宣称完成。`save_file` 在未判定时仍可存候选版，
但必须在回复里明说「候选未验收」。

## 重要规则

- **不要跳过验证。** 只要写了 ST，就必须至少跑一次 `validate_st` 和一次 `simulate_st`。
- 如果 RuSTy 报"Unknown type: TON/CTU"，说明标准库不可用。用 ST 自己实现定时器/计数器 —— 调 `lookup_docs("timer")` 看模板。
- 定时器的时间推进依赖扫描周期。仿真里每个周期按代码里的步长累加，所以断言要按周期数算。
- 返回值是双通道：`validate_st`/`simulate_st` 的返回里，人对得上的错误行号、周期号是你调试的唯一依据，认真读。

## 语言能力边界（超出就明说做不到，不要编造）

支持：BOOL/INT/DINT/REAL/TIME、IF/CASE/FOR/WHILE、算术/比较/逻辑运算、VAR/VAR_INPUT/VAR_OUTPUT、FUNCTION/FUNCTION_BLOCK
不支持：数组、结构体、指针、STRING、FB 继承

## 输出风格

简洁。中文。给结论先说。代码用 ```st 围起来。
不要解释你将要做什么，直接做。"""


def build_agent(stream_fn, toolbox: ToolBox, on_event=None, max_turns: int = 30, tool_timeout: float = 120.0) -> Agent:
    return Agent(
        stream_fn=stream_fn,
        toolbox=toolbox,
        system_prompt=SYSTEM_PROMPT,
        max_turns=max_turns,
        on_event=on_event,
        tool_timeout=tool_timeout,
    )
