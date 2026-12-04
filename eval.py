"""评测集：跑 N 道 ST 题，记录通过率 / 轮次 / 工具次数 / 耗时。

判定（自动化、可复现）：
  PASS = 本次运行中至少一次 simulate_st 返回 ok，且在最后一次 simulate 之后
         agent 没有再产生新的失败 simulate（即它收敛了）。
  额外记录 turns、tool_calls、耗时。token 由上游决定：本地 proxy 走 dsh 时
  上游不回 usage，所以 tokens 记为 0（不编数字）。

用法：
  .venv\\Scripts\\python.exe eval.py            # 跑全部
  .venv\\Scripts\\python.exe eval.py start_stop # 只跑一题
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
import llm  # noqa: E402
import run_plc  # noqa: E402
from tools import build_toolbox  # noqa: E402

TASKS = [
    {
        "id": "start_stop",
        "prompt": (
            "用 ST 写一个启停保电路：Start 按下 Motor 自锁，Stop 断开且优先。"
            "写完必须用 simulate_st 验证：Start=1 后 Motor=1，Stop=1 后 Motor=0。"
        ),
    },
    {
        "id": "timer_delay",
        "prompt": (
            "用 ST 自己实现一个延时启动（不许依赖标准库）：Start=1 后延时约 300ms 电机 Motor 才为 1。"
            "定时器用 ST 写，写完用 simulate_st 跑足够的扫描周期（每周期 10ms）验证时序。"
        ),
    },
    {
        "id": "sequence_3",
        "prompt": (
            "用 ST 写三台电机顺序启动：Start 后 Motor1 立即启动，约 200ms 后 Motor2，再约 200ms 后 Motor3；"
            "按 Stop 立即全部停止。用 simulate_st 验证 Start / Stop 两个场景都要通过。"
        ),
    },
]


class Collector:
    def __init__(self) -> None:
        self.sim_results: list[dict] = []
        self.tool_calls = 0
        self.errors: list[str] = []

    def on_event(self, ev) -> None:
        if ev.kind == "tool_call":
            self.tool_calls += 1
        elif ev.kind == "tool_result":
            if ev.data.get("name") == "simulate_st":
                self.sim_results.append({"ok": bool(ev.data.get("ok")), "content": ev.data.get("content", "")})
        elif ev.kind == "error":
            self.errors.append(ev.data.get("message", ""))


async def run_one(task: dict, cfg: llm.LlmConfig) -> dict:
    box = build_toolbox(HERE / "projects", run_plc)
    col = Collector()
    ag = agent_mod.build_agent(llm.make_stream_fn(cfg), box, col.on_event, max_turns=20)
    t0 = time.perf_counter()
    text = ""
    error = ""
    try:
        text = await ag.run(task["prompt"])
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    dt = time.perf_counter() - t0

    sims = col.sim_results
    last_ok = bool(sims) and sims[-1]["ok"]
    passed = last_ok and not error
    return {
        "id": task["id"],
        "pass": passed,
        "turns": ag.turns_used,
        "tool_calls": col.tool_calls,
        "sim_runs": len(sims),
        "sim_ok": sum(1 for s in sims if s["ok"]),
        "seconds": round(dt, 1),
        "tokens": ag.usage_total.get("total_tokens", 0),
        "error": error,
        "answer_tail": (text or "")[-400:].replace("\n", " "),
    }


async def main() -> int:
    cfg = llm.LlmConfig.from_env(str(HERE / ".env"))
    only = sys.argv[1] if len(sys.argv) > 1 else None
    todo = [t for t in TASKS if only in (None, t["id"])]
    rows = []
    for task in todo:
        print(f"\n=== {task['id']} ===", flush=True)
        row = await run_one(task, cfg)
        rows.append(row)
        print(
            f"  {'PASS' if row['pass'] else 'FAIL'}  turns={row['turns']} tools={row['tool_calls']} "
            f"sim={row['sim_ok']}/{row['sim_runs']} {row['seconds']}s",
            flush=True,
        )
        if row["error"]:
            print(f"  error: {row['error'][:200]}", flush=True)

    n = len(rows)
    ok = sum(1 for r in rows if r["pass"])
    avg_turns = round(sum(r["turns"] for r in rows) / n, 1) if n else 0
    avg_sec = round(sum(r["seconds"] for r in rows) / n, 1) if n else 0
    print(f"\n=== 汇总：通过 {ok}/{n}  ({(ok / n * 100) if n else 0:.0f}%)  平均轮次 {avg_turns}  平均 {avg_sec}s ===")
    out = HERE / "out" / "eval.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"rows": rows, "pass_rate": f"{ok}/{n}"}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"明细: {out}")
    return 0 if ok == n else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))