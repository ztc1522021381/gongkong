"""工业智能体初级 命令行入口。

用法:
  python cli.py                         # 交互模式
  python cli.py "红灯3秒后亮"            # 单次任务
  python cli.py --selftest              # 不联网自检整条链路（任何一项失败返回非零）
  python cli.py --demo                  # 内置演示：跑一个完整闭环
  python cli.py --project q1 "..."      # 绑定到某个项目的点表：独立联锁/安全判定会生效
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent as agent_mod
import llm as llm_mod
import registry
import run_plc
from gk.kernel import paths as gk_paths
from tools import ToolBox, build_toolbox

HERE = gk_paths.repo_root()
AUDIT = gk_paths.out_dir() / "audit.jsonl"
SCRATCH = gk_paths.projects_dir() / "scratch"  # 没有 main.st，不会出现在项目列表里


# ------------------------------------------------------------------ render ---
class Console:
    """极简流式渲染。不引 rich，减少依赖。"""

    CYAN = "\033[36m"
    GREEN = "\033[32m"
    YELLOW = "\033[33m"
    RED = "\033[31m"
    DIM = "\033[2m"
    BOLD = "\033[1m"
    RESET = "\033[0m"

    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self._streaming = False

    def _w(self, s: str) -> None:
        sys.stdout.write(s)
        sys.stdout.flush()

    def on_event(self, ev) -> None:
        k = ev.kind
        if k == "text_delta":
            if not self._streaming:
                self._w("\n")
                self._streaming = True
            self._w(ev.data["text"])
        elif k == "thinking_delta":
            if self.verbose:
                self._w(self.DIM + ev.data["text"] + self.RESET)
        elif k == "tool_call":
            if self._streaming:
                self._w("\n")
                self._streaming = False
            args = ev.data["args"]
            brief = ", ".join(f"{kk}={_short(vv)}" for kk, vv in args.items())
            self._w(f"{self.CYAN}-> {ev.data['name']}({brief}){self.RESET}\n")
        elif k == "tool_result":
            icon = f"{self.GREEN}OK{self.RESET}" if ev.data["ok"] else f"{self.RED}NG{self.RESET}"
            self._w(f"   [{icon}] {self.DIM}{ev.data['ms']}ms{self.RESET}\n")
            if self.verbose or not ev.data["ok"]:
                for line in ev.data["content"].splitlines()[:8]:
                    self._w(f"   {self.DIM}{line}{self.RESET}\n")
        elif k == "turn_end":
            if self._streaming:
                self._w("\n")
                self._streaming = False
        elif k == "error":
            self._w(f"{self.RED}ERROR: {ev.data['message']}{self.RESET}\n")


def _short(v) -> str:
    s = str(v).replace("\n", "\\n")
    return s if len(s) <= 40 else s[:37] + "..."


def _toolbox(project: str | None) -> ToolBox:
    """绑工作区。

    --project <id>：锁到该项目的点表，simulate_st 会额外跑独立联锁/安全判定。
    不给：用一个没有点表的临时项目目录，独立判定会明确回「未执行」，不会假装通过。
    """
    if project:
        return build_toolbox(registry.project_dir(project), run_plc)
    return build_toolbox(SCRATCH, run_plc)


def _dump_audit(box: ToolBox) -> None:
    try:
        n = box.dump_audit(AUDIT)
        if n:
            print(f"{Console.DIM}审计 {n} 条 -> {AUDIT}{Console.RESET}")
    except OSError as e:
        print(f"{Console.YELLOW}审计写盘失败：{e}{Console.RESET}")


# ------------------------------------------------------------------- modes ---
def selftest() -> int:
    """不联网，验证 plc.exe + IR + JIT + 工具层全通。任何一项失败都返回非零。"""
    C = Console
    print(f"{C.BOLD}=== 工业智能体初级 自检（不联网）==={C.RESET}\n")

    import selftest as selftest_mod

    results = selftest_mod.run_checks()
    for i, r in enumerate(results, 1):
        mark = f"{C.GREEN}PASS{C.RESET}" if r["ok"] else f"{C.RED}FAIL{C.RESET}"
        detail = (r.get("detail") or "").replace("\n", " ")[:160]
        print(f"[{i}] {r['name']}: {mark}" + (f"  {C.DIM}{detail}{C.RESET}" if detail else ""))

    bad = selftest_mod.failed(results)
    if bad:
        print(f"\n{C.BOLD}{C.RED}自检未通过：{len(bad)} 项失败（{', '.join(r['name'] for r in bad)}）{C.RESET}")
        return 1
    print(f"\n{C.BOLD}{C.GREEN}自检完成：{len(results)} 项全部通过。{C.RESET}")
    print("下一步: 复制 .env.example 为 .env 填入 DEEPSEEK_API_KEY，然后 python cli.py")
    return 0


async def run_task(task: str, verbose: bool, max_turns: int, project: str | None = None) -> int:
    C = Console
    console = Console(verbose)
    print(f"{C.BOLD}工业智能体初级{C.RESET}  {C.DIM}{HERE}{C.RESET}\n")

    try:
        cfg = llm_mod.LlmConfig.load(str(HERE))
    except RuntimeError as e:
        print(f"{C.RED}{e}{C.RESET}")
        print(f"\n可先用 {C.CYAN}python cli.py --selftest{C.RESET} 验证本地链路。")
        return 1

    print(f"{C.DIM}model={cfg.model}  base={cfg.base_url}{C.RESET}")
    print(f"{C.DIM}工作区={project or 'projects/scratch（未绑定点表，独立判定不生效）'}{C.RESET}\n")

    box = _toolbox(project)
    ag = agent_mod.build_agent(llm_mod.make_stream_fn(cfg), box, console.on_event, max_turns)

    t0 = time.perf_counter()
    text = await ag.run(task)
    dt = time.perf_counter() - t0

    print(f"\n{C.DIM}{'-' * 60}{C.RESET}")
    print(
        f"{C.DIM}轮次 {ag.turns_used} | 工具 {ag.tool_calls_total} 次 | "
        f"tokens {ag.usage_total['total_tokens']} | 耗时 {dt:.1f}s{C.RESET}"
    )
    blocked = [a for a in box.audit if not a["ok"] and "拒绝" in a.get("note", "")]
    if blocked:
        print(f"{C.YELLOW}治理层拦截 {len(blocked)} 次{C.RESET}")
    _dump_audit(box)
    return 0 if text else 1


async def interactive(verbose: bool, max_turns: int, project: str | None = None) -> int:
    C = Console
    console = Console(verbose)
    print(f"{C.BOLD}工业智能体初级 / 交互模式{C.RESET}")
    print(f"{C.DIM}输入需求回车执行。/quit 退出，/audit 看审计日志{C.RESET}\n")

    try:
        cfg = llm_mod.LlmConfig.load(str(HERE))
    except RuntimeError as e:
        print(f"{C.RED}{e}{C.RESET}")
        return 1

    box = _toolbox(project)
    ag = agent_mod.build_agent(llm_mod.make_stream_fn(cfg), box, console.on_event, max_turns)

    while True:
        try:
            task = input(f"\n{C.BOLD}你 >{C.RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not task:
            continue
        if task in ("/quit", "/exit", "/q"):
            break
        if task == "/audit":
            for a in box.audit[-20:]:
                print(f"  {'ok' if a['ok'] else 'NG'} {a['tool']}  {a.get('note', '')}")
            continue

        ag.messages = [{"role": "system", "content": ag.system_prompt}]
        try:
            await ag.run(task)
        except KeyboardInterrupt:
            print(f"\n{C.YELLOW}已中断{C.RESET}")
            continue
        except Exception as e:  # noqa: BLE001
            print(f"{C.RED}{type(e).__name__}: {e}{C.RESET}")

    _dump_audit(box)
    print(f"{C.DIM}再见{C.RESET}")
    return 0


# --------------------------------------------------------------------- main ---
def main() -> int:
    ap = argparse.ArgumentParser(description="工业智能体初级")
    ap.add_argument("task", nargs="?", help="一次性任务描述")
    ap.add_argument("--selftest", action="store_true", help="离线自检")
    ap.add_argument("--demo", action="store_true", help="跑内置演示任务")
    ap.add_argument("--project", help="绑定到 projects/<id> 的点表（独立联锁/安全判定生效）")
    ap.add_argument("-v", "--verbose", action="store_true", help="显示详情")
    ap.add_argument("--max-turns", type=int, default=30)
    args = ap.parse_args()

    if os.name == "nt":
        os.system("")

    if args.selftest:
        return selftest()

    if args.project:
        try:
            registry.project_dir(args.project)
        except ValueError as e:
            print(f"项目名不合法：{e}")
            return 2

    if args.demo:
        task = (
            "用 ST 写一个三层皮带输送机的启动联锁："
            "按下启动按钮 Start 后，1号皮带 Motor1 立即启动；"
            "2 秒后 2号皮带 Motor2 启动；再 2 秒后 3号皮带 Motor3 启动。"
            "任何时刻按下 Stop，三条皮带立即全部停止。"
            "请自己用 ST 实现定时器，写完必须用仿真验证时序正确。"
        )
        return asyncio.run(run_task(task, args.verbose, args.max_turns, args.project))

    if args.task:
        return asyncio.run(run_task(args.task, args.verbose, args.max_turns, args.project))

    return asyncio.run(interactive(args.verbose, args.max_turns, args.project))


if __name__ == "__main__":
    sys.exit(main())
