"""跨平台 smoke test：直接按真实协议调用 dsh-plugin/engine/bridge.py。

每一项都断言；任何一项不成立就返回非零（以前是打印完固定返回 0）。
需要 .venv 里的 Python（带 llvmlite）和 bin/plc.exe。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE / "dsh-plugin" / "engine"
PY = HERE / ".venv" / "Scripts" / "python.exe"
if not PY.exists():
    PY = Path(sys.executable)


def call(command: str, payload: dict) -> dict:
    proc = subprocess.run(
        [str(PY), str(ENGINE / "bridge.py"), command],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError(f"no output. stderr={proc.stderr[-800:]}")
    return json.loads(out.splitlines()[-1])


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
        if not ok:
            failures.append(name)

    def _res(r: dict) -> tuple[bool, dict, str]:
        return bool(r.get("ok")), (r.get("result") or {}), (r.get("error") or "")

    print("=" * 68)
    r = call("check", {"source": (HERE / "samples" / "ok.st").read_text(encoding="utf-8-sig")})
    ok, res, err = _res(r)
    check("check: 正确程序", ok and bool(res.get("passed")), f"count={res.get('count')}" if ok else err)

    r = call("check", {"source": (HERE / "samples" / "bad.st").read_text(encoding="utf-8-sig")})
    ok, res, err = _res(r)
    errs = res.get("errors") or []
    check(
        "check: 错误程序应失败",
        ok and (not res.get("passed")) and bool(errs),
        (f"{errs[0].get('code')} @ line {errs[0].get('line')}" if errs else "没有错误项") if ok else err,
    )

    r = call("explain", {"code": "E007"})
    ok, res, err = _res(r)
    check("explain E007", ok and bool(res.get("explanation")), err if not ok else "")

    r = call("docs", {"topic": "timer"})
    ok, res, err = _res(r)
    check("docs timer", ok and res.get("topic") == "timer" and len(res.get("text") or "") > 0, err if not ok else "")

    # 插件通道现在与主链路统一口径：没绑定 spec、没有场景用例与变异自检 → 未判定，
    # 不再伪造 passed=True。轨迹与断言本身仍然要正确。
    r = call(
        "simulate",
        {
            "source": (HERE / "samples" / "ok.st").read_text(encoding="utf-8-sig"),
            "cycles": 6,
            "inputs": {"2": {"Start": 1}, "5": {"Stop": 1}},
            "expect": {"1": {"Motor": 0}, "3": {"Motor": 1}, "6": {"Motor": 0}},
        },
    )
    ok, res, err = _res(r)
    check("simulate: 布尔联锁断言无违约", ok and not res.get("violations"), str(res.get("summary"))[:70] if ok else err)
    check(
        "simulate: 无 spec 时必须是未判定（不得伪造 passed）",
        ok and res.get("verdict") == "undetermined" and res.get("passed") is False,
        f"verdict={res.get('verdict')} passed={res.get('passed')}" if ok else err,
    )

    r = call(
        "simulate",
        {
            "source": (HERE / "samples" / "timer.st").read_text(encoding="utf-8-sig"),
            "cycles": 10,
            "inputs": {"2": {"Start": 1}},
            "expect": {"1": {"Alarm": 0}, "7": {"Alarm": 1}},
        },
    )
    ok, res, err = _res(r)
    et = [t["state"]["T1"]["ET"] for t in (res.get("trace") or []) if isinstance(t["state"].get("T1"), dict)]
    check("simulate: 定时器时序", ok and (not res.get("violations")) and bool(et), f"ET={et[:4]}" if ok else err)

    r = call(
        "simulate",
        {
            "source": (HERE / "samples" / "timer.st").read_text(encoding="utf-8-sig"),
            "cycles": 5,
            "inputs": {"2": {"Start": 1}},
            "expect": {"3": {"Alarm": 1}},
        },
    )
    ok, res, err = _res(r)
    check(
        "simulate: 故意错的断言应报违约且判未通过",
        ok and (res.get("passed") is False) and res.get("verdict") == "fail" and bool(res.get("violations")),
        f"verdict={res.get('verdict')} {str(res.get('violations'))[:60]}" if ok else err,
    )

    print("=" * 68)
    if failures:
        print(f"BRIDGE SMOKE FAILED: {len(failures)} 项不通过 -> {', '.join(failures)}")
        return 1
    print("ALL BRIDGE CALLS OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
