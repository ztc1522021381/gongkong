"""评测集：跑 N 道 ST 题，记录三态结论 / 轮次 / 工具次数 / 耗时。

判定（自动化、可复现）—— 全仓只有一处「通过」的定义：
    verdict = simulate_st 返回的三态（pass / fail / undetermined），由 verdict.py 给出。
    PASS   = 最后一次 simulate_st 的 verdict == pass 且没有报错。
    UNDETERMINED = 最后一次 verdict == undetermined（规则没被完整执行），不算通过。
    FAIL   = 其余情况。
以前这里自己算「最后一次 ok 且没报错」，绕过了规则四态、场景用例与变异自检，
所以评测口径比控制台宽 —— 平台化方案 1.3 要求全仓只剩一处通过定义。

独立判定：默认这些题没有点表，simulate_st 会明确回「独立判定未执行」，verdict=undetermined；
要让它生效，用 --project <id> 绑定一个真实项目的点表。

用法：
  .venv\\Scripts\\python.exe eval.py                 # 跑全部
  .venv\\Scripts\\python.exe eval.py start_stop      # 只跑一题
  .venv\\Scripts\\python.exe eval.py --project q1    # 绑定项目点表
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent as agent_mod  # noqa: E402
import llm  # noqa: E402
import registry  # noqa: E402
import run_plc  # noqa: E402
import verdict as V  # noqa: E402
from gk.kernel import paths as gk_paths  # noqa: E402

HERE = gk_paths.repo_root()
from tools import ToolBox, build_toolbox  # noqa: E402

AUDIT = HERE / "out" / "audit.jsonl"
SCRATCH = HERE / "projects" / "scratch"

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


def _toolbox(project: str | None) -> ToolBox:
    if project:
        return build_toolbox(registry.project_dir(project), run_plc)
    return build_toolbox(SCRATCH, run_plc)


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
                data = ev.data.get("data") or {}
                self.sim_results.append(
                    {
                        "ok": bool(ev.data.get("ok")),
                        "verdict": data.get("verdict"),
                        "content": ev.data.get("content", ""),
                        "independent": data.get("independent") or {},
                        "rules_summary": data.get("rules_summary"),
                    }
                )
        elif ev.kind == "error":
            self.errors.append(ev.data.get("message", ""))


async def run_one(task: dict, cfg: llm.LlmConfig, project: str | None = None) -> dict:
    box = _toolbox(project)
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
    try:
        box.dump_audit(AUDIT)
    except OSError as exc:
        sys.stderr.write(f"[eval] 写入审计日志失败 ({AUDIT}): {exc}\n")

    sims = col.sim_results
    last = sims[-1] if sims else {}
    # 三态结论只读 simulate_st 返回的 verdict —— 不在这里自己算「通过」
    raw = last.get("verdict")
    if error or not sims:
        verdict = V.UNDETERMINED
    elif raw in V.VERDICTS:
        verdict = raw
    else:
        # 老工具返回没有 verdict 字段：按未判定算，不给通过
        verdict = V.UNDETERMINED
    passed = verdict == V.PASS
    independent = last.get("independent") or {}
    return {
        "id": task["id"],
        "pass": passed,
        "verdict": verdict,
        "verdict_cn": V.VERDICT_CN.get(verdict, verdict),
        "turns": ag.turns_used,
        "tool_calls": col.tool_calls,
        "sim_runs": len(sims),
        "sim_ok": sum(1 for s in sims if s["ok"]),
        "independent": independent,
        "independent_ran": bool(independent.get("ran")),
        "rules_summary": last.get("rules_summary"),
        "seconds": round(dt, 1),
        "tokens": ag.usage_total.get("total_tokens", 0),
        "error": error,
        "answer_tail": (text or "")[-400:].replace("\n", " "),
    }


async def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    project = None
    for i, a in enumerate(sys.argv[1:]):
        if a == "--project" and i + 2 <= len(sys.argv):
            project = sys.argv[i + 2]
            args = [x for x in args if x != project]
    cfg = llm.LlmConfig.load(str(HERE))
    only = args[0] if args else None
    todo = [t for t in TASKS if only in (None, t["id"])]
    rows = []
    for task in todo:
        print(f"\n=== {task['id']} ===", flush=True)
        row = await run_one(task, cfg, project)
        rows.append(row)
        print(
            f"  {row['verdict_cn']}  turns={row['turns']} tools={row['tool_calls']} "
            f"sim={row['sim_ok']}/{row['sim_runs']} {row['seconds']}s "
            f"独立判定={'已执行' if row['independent_ran'] else '未执行'}",
            flush=True,
        )
        if row["error"]:
            print(f"  error: {row['error'][:200]}", flush=True)

    n = len(rows)
    ok = sum(1 for r in rows if r["pass"])
    und = sum(1 for r in rows if r["verdict"] == V.UNDETERMINED)
    fail = sum(1 for r in rows if r["verdict"] == V.FAIL)
    avg_turns = round(sum(r["turns"] for r in rows) / n, 1) if n else 0
    avg_sec = round(sum(r["seconds"] for r in rows) / n, 1) if n else 0
    ind = sum(1 for r in rows if r["independent_ran"])
    print(f"\n=== 汇总：通过 {ok}/{n}  未判定 {und}  未通过 {fail}  平均轮次 {avg_turns}  平均 {avg_sec}s ===")
    print("（未判定不得计入通过；没有点表的题只能得到未判定）")
    print(f"独立判定已执行 {ind}/{n} 次")
    out = HERE / "out" / "eval.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "rows": rows,
                "pass_rate": f"{ok}/{n}",
                "undetermined": und,
                "failed": fail,
                "independent_ran": f"{ind}/{n}",
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"明细: {out}")
    return 0 if ok == n else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
