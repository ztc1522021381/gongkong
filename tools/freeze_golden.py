#!/usr/bin/env python
"""冻结判定链金样例快照。

只在**故意**改判定口径时重跑，且必须在提交信息里写明原因。
「测试红了就重跑这个」等于把护栏拆掉。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import registry  # noqa: E402
import verdict as V  # noqa: E402

GOLDEN = ROOT / "tests" / "golden" / "verdict_chain.json"
PIDS = ["q1", "q2", "q3", "水罐液位控制"]


def main() -> int:
    counts: dict[str, int] = {}
    rules: dict[str, list[dict]] = {}
    for pid in PIDS:
        spec = registry.load_spec(pid)
        il = spec.get("interlocks") or []
        sf = spec.get("safety") or []
        counts[pid] = len(il) + len(sf)
        rules[pid] = [
            {
                "name": r.get("name"),
                "kind": "interlock",
                "scope": (r.get("scope") or {}).get("type", "any"),
                "timing": (r.get("expect") or {}).get("timing"),
                "hold_ms": (r.get("trigger") or {}).get("hold_ms", 0),
                "trigger_mode": "any_of" if "any_of" in (r.get("trigger") or {}) else "all_of",
                "structured": bool(r.get("trigger")),
            }
            for r in il
        ] + [{"name": r.get("name"), "kind": "safety", "structured": bool(r.get("trigger"))} for r in sf]

    snap = {
        "frozen_at": "2026-12-05",
        "acceptance_version": V.ACCEPTANCE_VERSION,
        "rule_states": list(V.RULE_STATES),
        "verdicts": list(V.VERDICTS),
        "rule_counts": counts,
        "rules": rules,
        "note": "判定口径故意变更时才重跑 tools/freeze_golden.py，并在提交信息里写明原因。",
    }
    GOLDEN.parent.mkdir(parents=True, exist_ok=True)
    GOLDEN.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写 {GOLDEN}")
    for pid, n in counts.items():
        print(f"  {pid}: {n} 条规则")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
