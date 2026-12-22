"""现场演练：两道题，10 分钟做完。

用法：
    run.bat --drill
    # 或
    .venv\\Scripts\\python.exe drill.py

每题有独立时限（默认 330s），超时立刻打印降级提示并进入下一题，
不会把整场演示拖死。结果写 out/drill.json。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import eval as eval_mod  # 复用 run_one / LlmConfig
import llm
import web as web_mod  # 题目正文只维护一份

HERE = Path(__file__).resolve().parent

DRILL = [
    {"id": "q1", "title": "第 1 题：滚筒洗衣机", "limit": 420},
    {"id": "q2", "title": "第 2 题：流水线分拣", "limit": 420},
]
for _t in DRILL:
    _t["prompt"] = web_mod.TASKS[_t["id"]]["prompt"]


async def main() -> int:
    cfg = llm.LlmConfig.from_env(str(HERE / ".env"))
    started = time.perf_counter()
    rows = []

    print("=" * 64)
    print("工业智能体初级 现场演练 — 2 题 / 10 分钟")
    print("=" * 64, flush=True)

    for _i, task in enumerate(DRILL, start=1):
        left = 600 - (time.perf_counter() - started)
        print(f"\n{task['title']}")
        print(f"预算 {task['limit']}s ｜ 全程剩余 {int(left)}s", flush=True)
        t0 = time.perf_counter()
        try:
            row = await asyncio.wait_for(eval_mod.run_one(task, cfg), timeout=task["limit"])
        except asyncio.TimeoutError:
            row = {
                "id": task["id"],
                "pass": False,
                "turns": 0,
                "tool_calls": 0,
                "sim_runs": 0,
                "sim_ok": 0,
                "seconds": round(time.perf_counter() - t0, 1),
                "tokens": 0,
                "error": f"本轮超过 {task['limit']}s，已中断",
                "answer_tail": "",
            }
        rows.append(row)
        mark = "PASS" if row["pass"] else "FAIL"
        print(
            f"\n>>> {mark}  轮次 {row['turns']} ｜ 工具 {row['tool_calls']} 次 ｜ "
            f"仿真 {row['sim_ok']}/{row['sim_runs']} ｜ {row['seconds']}s",
            flush=True,
        )
        if row["error"]:
            print(f"    原因: {row['error'][:180]}", flush=True)
        print(f"    累计 {int(time.perf_counter() - started)}s", flush=True)

    total = round(time.perf_counter() - started, 1)
    ok = sum(1 for r in rows if r["pass"])
    print("\n" + "=" * 64)
    print(f"总计 {ok}/{len(rows)} 通过 ｜ 全程 {total}s")
    print("=" * 64)

    out = HERE / "out" / "drill.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(
        json.dumps({"rows": rows, "total_seconds": total, "pass": f"{ok}/{len(rows)}"}, ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
    print(f"明细: {out}")
    return 0 if ok == len(rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
