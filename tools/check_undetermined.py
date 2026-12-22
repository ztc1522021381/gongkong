#!/usr/bin/env python
"""验收清单 15.3 最后一格：一次故意不注入联锁激励的运行，整次结论必须是「未判定」，不是通过。

对四个项目各跑一次「只做功能演示、不打任何联锁」的仿真，直接调 verdict.decide_verdict。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import compiler_probe  # noqa: E402
import registry  # noqa: E402
import run_plc  # noqa: E402
import verdict as V  # noqa: E402
from tools import build_toolbox  # noqa: E402

# 只启动、不打联锁：q1/q2/q3/water 的「一键演示」在 replay.DEMO / spec.demo 里，
# 这里刻意只用最少激励（启动按钮 + 正常工艺信号），一条联锁触发条件都不注入。
BARE = {
    "q1": {"cycles": 60, "inputs": {"1": {"DoorLocked": 1, "LevelLow": 1}, "3": {"StartBtn": 1}, "6": {"StartBtn": 0}}},
    "q2": {
        "cycles": 60,
        "inputs": {
            "1": {"SafetyDoor": 1, "EStop": 1, "CylDown": 1, "VfdReady": 1},
            "3": {"StartBtn": 1},
            "6": {"StartBtn": 0},
        },
    },
    "q3": {
        "cycles": 60,
        "inputs": {
            "1": {"CompressorRun": 1, "H2N2": 2.8, "BedTemp": 380.0, "SysPress": 0.0},
            "3": {"StartBtn": 1},
            "6": {"StartBtn": 0},
            "10": {"PurgeDone": 1},
            "20": {"SysPress": 8.0},
            "30": {"BedTemp": 420.0},
        },
    },
    "水罐液位控制": {"cycles": 60, "inputs": {"1": {"FillBtn": 1}, "2": {"FillBtn": 0}, "30": {"LevelHigh": 1}}},
}


def main() -> int:
    bad = 0
    comp = compiler_probe.compiler_status(run_plc.PLC_EXE)
    for pid, cfg in BARE.items():
        box = build_toolbox(registry.project_dir(pid), run_plc)
        r = box.call(
            "simulate_st", {"source": registry.load_source(pid), "cycles": cfg["cycles"], "inputs": cfg["inputs"]}
        )
        rules = (r.data or {}).get("rules") or []
        registry.load_spec(pid)
        dec = V.decide_verdict(
            rules=rules,
            scenes={"ran": False, "reason": "本脚本只验证规则口径"},
            validate_ok=True,
            consistency_ok=True,
            compiler=comp,
            agent_ok=True,
        )
        c = V.rule_counts(rules)
        print(
            f"[{pid}] verdict={dec['verdict']:13} 规则 {c['rules_total']} 条："
            f"pass={c['rules_passed']} fail={c['rules_failed']} "
            f"unparseable={c['rules_unparseable']} uncovered={c['rules_uncovered']}"
        )
        print(f"      reasons={dec['reasons'][:4]}")
        print(f"      工具文案首行：{(r.content or '').splitlines()[0][:80]}")
        if dec["verdict"] == V.PASS:
            print("      !! 违反底线：不注入激励却得到 pass")
            bad += 1
        if "仿真通过" in (r.content or ""):
            print("      !! 违反底线：工具文案出现了「仿真通过」")
            bad += 1
    print(f"\n违规 {bad} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
