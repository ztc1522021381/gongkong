#!/usr/bin/env python
"""实跑四个项目的场景用例 + 变异自检，把结果按项目打印出来。

用法：python tools/check_cases.py [pid ...]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import points  # noqa: E402
import registry  # noqa: E402
import specgen  # noqa: E402

PIDS = ["q1", "q2", "q3", "水罐液位控制"]


def main() -> int:
    pids = sys.argv[1:] or PIDS
    bad_total = 0
    for pid in pids:
        spec = registry.load_spec(pid)
        src = registry.load_source(pid)
        chk = points.check_consistency(spec, src)
        print(f"\n=== {pid} === 点表一致 {chk['ok']}（缺 {chk['missing']} 类型不符 {chk['type_mismatch']}）")
        if not chk["ok"]:
            bad_total += 1
        tests = spec.get("tests") or []
        print(f"用例 {len(tests)} 条：")
        res = specgen.run_tests(src, tests, spec)
        for _t, r in zip(tests, res, strict=False):
            flag = "OK " if r.get("verdict") == "pass" else "!! "
            print(
                f"  {flag}[{r.get('verdict'):8}] {r.get('name')!r:24} "
                f"killed={r.get('killed', '-')}/{r.get('mutants', '-')}  {str(r.get('detail'))[:110]}"
            )
        cov = specgen.coverage(res, spec)
        print(
            f"  变异 {cov['killed']}/{cov['mutants']} · pass={cov['pass']} fail={cov['fail']} "
            f"weak={cov['weak']} noscn={cov['noscn']} invalid={cov['invalid']}"
        )
        bad = [r for r in res if r.get("verdict") != "pass"]
        if bad:
            bad_total += len(bad)
    print(f"\n不合格项合计 {bad_total}")
    return 1 if bad_total else 0


if __name__ == "__main__":
    raise SystemExit(main())
