#!/usr/bin/env python
"""把某个项目某一轮的 trace 打出来，用来核对用例激励是否真的打到规则。

用法：python tools/trace_case.py <pid> <用例名或id> [cycles]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import points  # noqa: E402
import registry  # noqa: E402
import specgen  # noqa: E402


def main() -> int:
    pid = sys.argv[1]
    want = sys.argv[2]
    spec = registry.load_spec(pid)
    src = registry.load_source(pid)
    t = next((x for x in spec.get("tests") or [] if x.get("id") == want or x.get("name") == want), None)
    if not t:
        print("找不到用例", want)
        return 1
    cycles = int(sys.argv[3]) if len(sys.argv) > 3 else int(t.get("cycles") or 300)
    tr = specgen._run(src, cycles, t.get("injections") or {})
    sv = spec.get("state_var", "state")
    prev = None
    for x in tr:
        st = x["state"]
        key = (st.get(sv), tuple(sorted((k, v) for k, v in st.items() if k != sv)))
        if key != prev:
            vals = "  ".join(
                f"{k}={v}"
                for k, v in st.items()
                if k
                in (
                    "state",
                    "DrumFwd",
                    "Heater",
                    "AlarmLamp",
                    "InletValve",
                    "FillValve",
                    "DrainValve",
                    "Fault",
                    "BeltRun",
                    "LampRed",
                    "FeedValve",
                    "VentValve",
                    "ESD_Trip",
                    "AlarmHorn",
                    "tSpin",
                    "tHigh",
                )
            )
            print(f"c{x['cycle']:>4}  {vals}")
            prev = key
    recs = points.rule_records(tr, spec)
    print()
    for r in recs:
        print(
            f"[{r['state']:14}] {r['name']:20} seen={r['trigger_seen_cycles'][:6]} "
            f"checked={r['expect_checked']} fails={len(r['fails'])} {r.get('parse_error') or r.get('note') or ''}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
