"""工业智能体初级 命令行入口。

用法:
  python cli.py                         # 交互模式
  python cli.py "红灯3秒后亮"            # 单次任务
  python cli.py --selftest              # 不联网自检整条链路
  python cli.py --demo                  # 内置演示：跑一个完整闭环
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod
import llm as llm_mod
import run_plc
import samples
from tools import build_toolbox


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


# ------------------------------------------------------------------- modes ---
def selftest() -> int:
    """不联网，验证 plc.exe + IR + JIT + 工具层全通。"""
    C = Console
    print(f"{C.BOLD}=== 工业智能体初级 自检（不联网）==={C.RESET}\n")

    print("[1] 编译器: ", end="")
    plc = HERE / "bin" / "plc.exe"
    if not plc.exists():
        print(f"{C.RED}缺失{C.RESET} -> {plc}")
        print("    下载: https://github.com/PLC-lang/rusty/releases/download/v1.0.8/plc.exe")
        return 1
    import subprocess
    v = subprocess.run([str(plc), "--version"], capture_output=True, text=True, encoding="utf-8")
    print(f"{C.GREEN}{(v.stdout or v.stderr).strip()}{C.RESET}")

    print("[2] llvmlite: ", end="")
    try:
        import llvmlite
        print(f"{C.GREEN}{llvmlite.__version__}{C.RESET}")
    except ImportError:
        print(f"{C.RED}未安装{C.RESET} -> uv pip install llvmlite")
        return 1

    print("[3] 工具集: ", end="")
    box = build_toolbox(HERE / "projects", run_plc)
    names = list(box.tools)
    print(f"{C.GREEN}{len(names)}{C.RESET} 个 -> {', '.join(names)}")

    print("[4] validate_st (正确代码): ", end="")
    r = box.call("validate_st", {"source": samples.load("ok.st")})
    print(f"{C.GREEN}PASS{C.RESET}" if r.ok else f"{C.RED}FAIL: {r.content[:200]}{C.RESET}")

    print("[5] validate_st (错误代码，应失败): ", end="")
    r = box.call("validate_st", {"source": samples.load("bad.st")})
    if not r.ok and r.data.get("errors"):
        first = r.data["errors"][0]
        print(f"{C.GREEN}正确捕获 {first.get('code')} @ 行{first.get('line')}{C.RESET}")
    else:
        print(f"{C.RED}未捕获错误{C.RESET}")

    print("[6] simulate_st (布尔联锁): ", end="")
    r = box.call(
        "simulate_st",
        {
            "source": samples.load("ok.st"),
            "cycles": 6,
            "inputs": {"2": {"Start": 1}, "5": {"Stop": 1}},
            "expect": {"1": {"Motor": 0}, "3": {"Motor": 1}, "6": {"Motor": 0}},
        },
    )
    print(f"{C.GREEN}PASS{C.RESET}" if r.ok else f"{C.RED}FAIL{C.RESET}")
    if not r.ok:
        print(r.content)

    print("[7] simulate_st (定时器时序): ", end="")
    r = box.call("simulate_st", {"source": samples.load("timer.st"), "cycles": 8, "inputs": {"2": {"Start": 1}}})
    trace = r.data.get("trace", [])
    et = [t["state"].get("T1", {}).get("ET") for t in trace if isinstance(t["state"].get("T1"), dict)]
    q = [t["state"].get("Alarm") for t in trace]
    print(f"{C.GREEN}ET: {' -> '.join(str(x) for x in et[:6])}{C.RESET}")
    if any(q):
        print(f"    Alarm 序列: {q}")

    print("[8] 治理层 (路径越界应被拦): ", end="")
    r = box.call("save_file", {"name": "../../evil.st", "source": "x"})
    written = Path(r.data.get("path", "")) if r.ok else None
    inside = written is not None and written.resolve().parent == Path(box.project_dir).resolve()
    print(f"{C.GREEN}已拦截（越界名被夹到项目内 {written.name}）{C.RESET}" if inside
          else f"{C.RED}未拦截（越界名真的写到了项目外）{C.RESET}")

    print(f"\n{C.BOLD}{C.GREEN}自检完成。{C.RESET}")
    print("下一步: 复制 .env.example 为 .env 填入 DEEPSEEK_API_KEY，然后 python cli.py")
    return 0


async def run_task(task: str, verbose: bool, max_turns: int) -> int:
    C = Console
    console = Console(verbose)
    print(f"{C.BOLD}工业智能体初级{C.RESET}  {C.DIM}{HERE}{C.RESET}\n")

    try:
        cfg = llm_mod.LlmConfig.from_env(str(HERE / ".env"))
    except RuntimeError as e:
        print(f"{C.RED}{e}{C.RESET}")
        print(f"\n可先用 {C.CYAN}python cli.py --selftest{C.RESET} 验证本地链路。")
        return 1

    print(f"{C.DIM}model={cfg.model}  base={cfg.base_url}{C.RESET}\n")

    box = build_toolbox(HERE / "projects", run_plc)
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
    return 0 if text else 1


async def interactive(verbose: bool, max_turns: int) -> int:
    C = Console
    console = Console(verbose)
    print(f"{C.BOLD}工业智能体初级 / 交互模式{C.RESET}")
    print(f"{C.DIM}输入需求回车执行。/quit 退出，/audit 看审计日志{C.RESET}\n")

    try:
        cfg = llm_mod.LlmConfig.from_env(str(HERE / ".env"))
    except RuntimeError as e:
        print(f"{C.RED}{e}{C.RESET}")
        return 1

    box = build_toolbox(HERE / "projects", run_plc)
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
                print(f"  {'ok' if a['ok'] else 'NG'} {a['tool']}  {a.get('note','')}")
            continue

        ag.messages = [{"role": "system", "content": ag.system_prompt}]
        try:
            await ag.run(task)
        except KeyboardInterrupt:
            print(f"\n{C.YELLOW}已中断{C.RESET}")
            continue
        except Exception as e:  # noqa: BLE001
            print(f"{C.RED}{type(e).__name__}: {e}{C.RESET}")

    print(f"{C.DIM}再见{C.RESET}")
    return 0


# --------------------------------------------------------------------- main ---
def main() -> int:
    ap = argparse.ArgumentParser(description="工业智能体初级")
    ap.add_argument("task", nargs="?", help="一次性任务描述")
    ap.add_argument("--selftest", action="store_true", help="离线自检")
    ap.add_argument("--demo", action="store_true", help="跑内置演示任务")
    ap.add_argument("-v", "--verbose", action="store_true", help="显示详情")
    ap.add_argument("--max-turns", type=int, default=30)
    args = ap.parse_args()

    if os.name == "nt":
        os.system("")

    if args.selftest:
        return selftest()

    if args.demo:
        task = (
            "用 ST 写一个三层皮带输送机的启动联锁："
            "按下启动按钮 Start 后，1号皮带 Motor1 立即启动；"
            "2 秒后 2号皮带 Motor2 启动；再 2 秒后 3号皮带 Motor3 启动。"
            "任何时刻按下 Stop，三条皮带立即全部停止。"
            "请自己用 ST 实现定时器，写完必须用仿真验证时序正确。"
        )
        return asyncio.run(run_task(task, args.verbose, args.max_turns))

    if args.task:
        return asyncio.run(run_task(args.task, args.verbose, args.max_turns))

    return asyncio.run(interactive(args.verbose, args.max_turns))


if __name__ == "__main__":
    sys.exit(main())
