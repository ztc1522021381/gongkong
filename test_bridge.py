"""跨平台 smoke test：直接按真实协议调用 bridge.py。"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINE = HERE / "dsh-plugin" / "engine"
PY = HERE / ".venv" / "Scripts" / "python.exe"


def call(command: str, payload: dict) -> dict:
    proc = subprocess.run(
        [str(PY), str(ENGINE / "bridge.py"), command],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError(f"no output. stderr={proc.stderr[-800:]}")
    return json.loads(out.splitlines()[-1])


def main() -> int:
    print("=" * 68)
    print("[1] check: valid program")
    r = call("check", {"source": (HERE / "samples" / "ok.st").read_text(encoding="utf-8-sig")})
    print("   ok:", r["ok"], "passed:", r["result"]["passed"], "count:", r["result"]["count"])

    print("[2] check: broken program")
    r = call("check", {"source": (HERE / "samples" / "bad.st").read_text(encoding="utf-8-sig")})
    e = r["result"]["errors"][0]
    print("   ok:", r["ok"], "passed:", r["result"]["passed"], f"| {e['code']} @ line {e.get('line')}")

    print("[3] explain E007")
    r = call("explain", {"code": "E007"})
    print("   ", r["result"]["explanation"].splitlines()[0][:100])

    print("[4] docs timer")
    r = call("docs", {"topic": "timer"})
    print("   topic:", r["result"]["topic"], "| len:", len(r["result"]["text"]))

    print("[5] simulate: boolean interlock + assertions")
    r = call("simulate", {
        "source": (HERE / "samples" / "ok.st").read_text(encoding="utf-8-sig"),
        "cycles": 6,
        "inputs": {"2": {"Start": 1}, "5": {"Stop": 1}},
        "expect": {"1": {"Motor": 0}, "3": {"Motor": 1}, "6": {"Motor": 0}},
    })
    print("   passed:", r["result"]["passed"], "|", r["result"]["summary"])

    print("[6] simulate: timer timing")
    r = call("simulate", {
        "source": (HERE / "samples" / "timer.st").read_text(encoding="utf-8-sig"),
        "cycles": 10,
        "inputs": {"2": {"Start": 1}},
        "expect": {"1": {"Alarm": 0}, "7": {"Alarm": 1}},
    })
    et = [t["state"]["T1"]["ET"] for t in r["result"]["trace"] if isinstance(t["state"].get("T1"), dict)]
    print("   passed:", r["result"]["passed"])
    print("   ET trace:", et)

    print("[7] simulate: intentional failure (wrong expectation)")
    r = call("simulate", {
        "source": (HERE / "samples" / "timer.st").read_text(encoding="utf-8-sig"),
        "cycles": 5,
        "inputs": {"2": {"Start": 1}},
        "expect": {"3": {"Alarm": 1}},
    })
    print("   passed:", r["result"]["passed"], "| violations:", r["result"]["violations"])

    print("=" * 68)
    print("ALL BRIDGE CALLS OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())