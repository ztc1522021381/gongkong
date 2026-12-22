"""JSON bridge between the DSH plugin and the PLC engine.

Protocol: one JSON object on stdin, one JSON object on stdout.

    {"source": "..."}                -> {"ok": true, "result": {...}}
    {"code": "E007"}                 -> {"ok": true, "result": {...}}

Command names arrive as argv[1]. Failures set ok=false with a short message;
the caller surfaces that message to the model unchanged.

Everything here is pure Python plus the optional llvmlite dependency. The
compiler (`plc.exe`) is the only external binary. No C toolchain, no linker,
and no network access are required.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 仓库根目录：规则四态与三态结论在根目录的 points.py / verdict.py 里，插件不能自己另算一套
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))


def _resolve_plc() -> Path:
    """Resolve PLC compiler: env PLC_EXE -> repo bin/ -> standalone engine/."""
    try:
        import compiler_probe

        env = (os.environ.get("PLC_EXE") or "").strip()
        cands: list[Path] = []
        if env:
            cands.append(Path(env))
        cands.append(compiler_probe.find_compiler(ROOT))
        for name in compiler_probe.compiler_name():
            cands.append(HERE / name)
        for c in cands:
            if compiler_probe.compiler_status(c).get("ok"):
                return c.resolve()
        for c in cands:
            if c.exists():
                return c.resolve()
        return cands[0]
    except ImportError:
        for name in ("plc.exe", "plc", "plc-linux-x86_64"):
            for base in (ROOT / "bin", HERE):
                p = base / name
                if p.exists():
                    return p
        return ROOT / "bin" / ("plc.exe" if sys.platform == "win32" else "plc")


PLC_EXE = _resolve_plc()


# --------------------------------------------------------------------- util ---
def _clean(source: str) -> str:
    return str(source or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def _tmp_st(source: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix="plc-"))
    f = d / "unit.st"
    f.write_text(source, encoding="utf-8")
    return f


def _need_plc() -> Path:
    plc = _resolve_plc()
    try:
        import compiler_probe

        st = compiler_probe.compiler_status(plc)
        if not st.get("ok"):
            raise RuntimeError(
                f"plc compiler unavailable at {plc} ({st.get('reason')}). "
                "Place RuSTy v1.0.8 in bin/ or dsh-plugin/engine/, or set PLC_EXE."
            )
    except ImportError as e:
        if not plc.exists():
            raise RuntimeError(
                f"plc compiler not found at {plc}. Download RuSTy v1.0.8 "
                "into bin/ or dsh-plugin/engine/."
            ) from e
    return plc


# ----------------------------------------------------------------- commands ---
def cmd_check(payload: dict) -> dict:
    """Compile-check only. No linker, no codegen."""
    plc = _need_plc()
    source = _clean(payload.get("source", ""))
    f = _tmp_st(source)
    import runtime as _rt

    res = _rt.exec_cmd(
        [str(plc), str(f), "--check", "--error-format=clang"],
        timeout=60.0,
        env=_rt.minimal_env(),
    )
    if res.timed_out:
        raise RuntimeError("plc --check 超过 60s 未返回，已终止")
    raw = (res.stdout or "") + (res.stderr or "")
    errors = _parse_diagnostics(raw)
    ok = res.returncode == 0
    return {
        "ok": ok,
        "passed": ok,
        "errors": errors,
        "count": len(errors),
        "summary": _summary(errors),
    }


def _parse_diagnostics(raw: str) -> list[dict]:
    """Extract `code + line + column + message` from RuSTy output.

    Lines look like:
        \\\\?\\C:\\...\\unit.st:5:11:{5:11-5:15}: error[E007]: expected expression
    The Windows path contains colons, so the `{line:col-...}` group is the only
    reliable coordinate anchor.
    """
    import re

    out: list[dict] = []
    for line in raw.splitlines():
        line = line.strip()
        if "error[" not in line:
            continue
        prefix, _, tail = line.partition("error[")
        code, _, after = tail.partition("]")
        message = after.lstrip(": ").strip()
        entry: dict = {"code": code.strip(), "message": message}
        m = re.search(r"\{(\d+):(\d+)-", prefix)
        if m:
            entry["line"] = int(m.group(1))
            entry["column"] = int(m.group(2))
        out.append(entry)
    # Deduplicate: RuSTy repeats the code in the trailing hint lines.
    seen: set[tuple] = set()
    unique: list[dict] = []
    for e in out:
        key = (e["code"], e.get("line"), e["message"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(e)
    return unique


def _summary(errors: list[dict]) -> str:
    if not errors:
        return "OK: syntax and type checks passed."
    lines = [
        f"- line {e.get('line', '?')}:{e.get('column', '?')} [{e['code']}] {e['message']}"
        for e in errors[:15]
    ]
    more = "" if len(errors) <= 15 else f"\n- ... and {len(errors) - 15} more"
    return "check failed:\n" + "\n".join(lines) + more


def cmd_simulate(payload: dict) -> dict:
    """Compile to IR, JIT it, then step the scan cycle.

    结论口径与仓库主链路统一：返回 verdict 三态（pass / fail / undetermined）。
    以前这里只看模型自己写的 expect 有没有违约（passed 等于违约数为零），
    绕过了规则四态 / 场景用例 / 变异自检 —— 同一个程序在插件里「通过」、
    在控制台里「未判定」。现在保留 passed 字段兼容老客户端，但结论以 verdict 为准。
    """
    plc = _need_plc()
    try:
        import simulator
    except ImportError as e:  # pragma: no cover
        raise RuntimeError(f"simulator module unavailable: {e}") from e

    source = _clean(payload.get("source", ""))
    try:
        cycles = int(payload.get("cycles") or 20)
    except (TypeError, ValueError) as e:
        raise RuntimeError(f"cycles must be an integer, got {payload.get('cycles')!r}") from e
    if not 1 <= cycles <= 5000:
        raise RuntimeError(f"cycles must be between 1 and 5000, got {cycles}")
    inputs = payload.get("inputs") or {}
    expect = payload.get("expect") or {}

    check = cmd_check({"source": source})
    if not check["passed"]:
        return {
            "passed": False,
            "verdict": "fail",
            "verdict_reason": ["validate_failed"],
            "stage": "check",
            "errors": check["errors"],
            "summary": check["summary"],
            "trace": [],
            "violations": [],
        }

    f = _tmp_st(source)
    result = simulator.simulate(f, cycles, inputs, plc_exe=plc)
    trace = result["trace"]
    violations = _evaluate(trace, expect)

    # 规则四态：绑定项目时按 spec.json 的联锁/安全规则求值；没绑定就是「无法判定规则」
    rules: list[dict] = []
    spec_note = "no spec bound: rule states unavailable"
    expected_rule_count: int | None = None
    try:
        import points as _points
        import registry

        pid = (payload.get("project") or os.environ.get("PLC_LAB_PROJECT") or "").strip()
        if pid:
            spec = registry.load_spec(pid)
            expected_rule_count = len(spec.get("interlocks") or []) + len(spec.get("safety") or [])
            rules = _points.rule_records(trace, spec)
            spec_note = f"spec.json of {pid}"
    except Exception as e:  # noqa: BLE001 - 规则求值失败必须报未判定，不能当通过
        spec_note = f"rule evaluation failed: {type(e).__name__}: {e}"
        rules = []

    import verdict as _v

    comp = {"ok": True}
    try:
        import compiler_probe as _cp

        comp = _cp.compiler_status(plc)
    except Exception:  # noqa: BLE001
        pass
    dec = _v.decide_verdict(
        rules=rules,
        scenes={"ran": False, "reason": "插件通道不跑场景用例与变异自检"},
        validate_ok=True,
        consistency_ok=None if not rules else True,
        compiler=comp,
        agent_ok=True,
        expected_rule_count=expected_rule_count,
    )
    if violations and dec["verdict"] != "fail":
        dec = {"verdict": "fail", "reasons": ["expect_violation:模型自己写的 expect 有违约"] + dec["reasons"]}
    return {
        # passed 只在 verdict == pass 时为真：老客户端读它不会拿到「未判定当通过」
        "passed": dec["verdict"] == "pass",
        "verdict": dec["verdict"],
        "verdict_reason": dec["reasons"],
        "stage": "simulate",
        "pou": result.get("pou"),
        "fields": result.get("fields", []),
        "trace": _compress(trace),
        "violations": violations,
        "rules": rules,
        "rules_summary": _v.rule_counts(rules),
        "rules_line": _v.rules_line(rules),
        "spec_note": spec_note,
        "summary": _sim_summary(result.get("pou"), cycles, violations, trace),
    }


def _evaluate(trace: list[dict], expect: dict) -> list[dict]:
    by_cycle = {int(t["cycle"]): t["state"] for t in trace}
    violations: list[dict] = []
    for cycle_key, wanted in (expect or {}).items():
        try:
            cycle = int(cycle_key)
        except (TypeError, ValueError):
            violations.append({"cycle": cycle_key, "error": "cycle key is not a number"})
            continue
        state = by_cycle.get(cycle)
        if state is None:
            violations.append({"cycle": cycle, "error": "cycle out of range"})
            continue
        for name, want in (wanted or {}).items():
            got = _lookup(state, name)
            if got != want:
                violations.append(
                    {"cycle": cycle, "variable": name, "expected": want, "actual": got}
                )
    return violations


def _lookup(state: dict, dotted: str):
    cur = state
    for part in str(dotted).split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _compress(trace: list[dict], cap: int = 40) -> list[dict]:
    """Keep only cycles where state changed, plus the final cycle.

    A 500-cycle run over 20 variables is far more than a model can use; the
    transitions are what carry the information.
    """
    if not trace:
        return []
    kept = [trace[0]]
    for item in trace[1:]:
        if item["state"] != kept[-1]["state"]:
            kept.append(item)
    if kept[-1]["cycle"] != trace[-1]["cycle"]:
        kept.append(trace[-1])
    if len(kept) > cap:
        step = max(1, len(kept) // cap)
        trimmed = kept[::step]
        if trimmed[-1] is not kept[-1]:
            trimmed.append(kept[-1])
        return trimmed
    return kept


def _sim_summary(pou, cycles, violations: list[dict], trace: list[dict]) -> str:
    if violations:
        head = f"simulation failed: {len(violations)} violation(s) in {cycles} cycles of {pou}"
        body = "\n".join(
            f"- cycle {v.get('cycle')}: {v.get('variable')} expected {v.get('expected')!r} got {v.get('actual')!r}"
            if "variable" in v
            else f"- cycle {v.get('cycle')}: {v.get('error')}"
            for v in violations[:10]
        )
        return f"{head}\n{body}"
    changes = sum(1 for a, b in zip(trace, trace[1:], strict=False) if a["state"] != b["state"])
    return f"simulation passed: {cycles} cycles of {pou}, {changes} state change(s), no violations."


def cmd_explain(payload: dict) -> dict:
    plc = _need_plc()
    code = str(payload.get("code", "")).strip()
    import runtime as _rt

    res = _rt.exec_cmd([str(plc), "explain", code], timeout=30.0, env=_rt.minimal_env())
    if res.timed_out:
        return {"code": code, "explanation": f"plc explain {code} timed out"}
    text = ((res.stdout or "") + (res.stderr or "")).strip()
    return {"code": code, "explanation": text or f"no explanation for {code}"}


_DOCS = {
    "syntax": """IEC 61131-3 ST essentials.

PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
    n     : INT;
END_VAR
    Motor := Start AND NOT Stop;
    IF Start THEN
        n := n + 1;
    ELSIF n > 10 THEN
        n := 0;
    END_IF;
END_PROGRAM

- Assignment is `:=`; comparison is `=`.
- Every statement ends with `;`, including `END_IF;` and `END_FOR;`.
- Boolean operators: AND OR NOT XOR.
- Literals: T#3s, T#500ms, 16#FF, 1.5.
""",
    "timer": """TON (on-delay) written in ST, because the engine ships no standard library.

FUNCTION_BLOCK TON
VAR_INPUT
    IN : BOOL;
    PT : TIME;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    ET : TIME;
END_VAR
VAR
    running : BOOL;
END_VAR
    IF NOT IN THEN
        running := FALSE;
        Q := FALSE;
        ET := T#0s;
    ELSE
        running := TRUE;
        IF ET < PT THEN
            ET := ET + T#10ms;
        ELSE
            Q := TRUE;
        END_IF;
    END_IF;
END_FUNCTION_BLOCK

Call it as `T1(IN := Start, PT := T#3s);` then read `T1.Q` / `T1.ET`.
Elapsed time advances by the increment written in the block, once per scan.
""",
    "counter": """CTU (count up) written in ST.

FUNCTION_BLOCK CTU
VAR_INPUT
    CU : BOOL;
    RESET : BOOL;
    PV : INT;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    CV : INT;
END_VAR
VAR
    last : BOOL;
END_VAR
    IF RESET THEN
        CV := 0;
        Q := FALSE;
    ELSIF CU AND NOT last THEN
        CV := CV + 1;
        IF CV >= PV THEN
            Q := TRUE;
        END_IF;
    END_IF;
    last := CU;
END_FUNCTION_BLOCK

Edge detection uses `last`, so a held input counts once.
""",
    "grammar": """Supported constructs.

- Assignment: `x := expr;`
- IF / ELSIF / ELSE / END_IF
- CASE ... OF ... END_CASE
- FOR i := 1 TO 10 BY 1 DO ... END_FOR
- WHILE cond DO ... END_WHILE
- REPEAT ... UNTIL cond END_REPEAT

Types: BOOL INT DINT REAL TIME
Not supported: arrays, structs, pointers, STRING, FB inheritance.
""",
}


def cmd_docs(payload: dict) -> dict:
    topic = str(payload.get("topic", "")).strip().lower()
    if topic in _DOCS:
        return {"topic": topic, "text": _DOCS[topic]}
    for key, text in _DOCS.items():
        if topic and (topic in key or key in topic):
            return {"topic": key, "text": text}
    return {
        "topic": "syntax",
        "topics": list(_DOCS),
        "text": "available topics: " + ", ".join(_DOCS) + "\n\n" + _DOCS["syntax"],
    }


def cmd_save(payload: dict) -> dict:
    raw_path = str(payload.get("path", "")).strip()
    if not raw_path:
        raise ValueError("path 不能为空")
    # 默认仅允许写到项目工作区（或显式 PLC_LAB_SAVE_ROOT）内的 .st 文件
    root_env = (os.environ.get("PLC_LAB_SAVE_ROOT") or "").strip()
    base_root = Path(root_env).expanduser().resolve() if root_env else (ROOT / "out" / "plugin_saves").resolve()
    raw_p = Path(raw_path).expanduser()
    path = (raw_p if raw_p.is_absolute() else (base_root / raw_p)).resolve()
    if path != base_root and not path.is_relative_to(base_root):
        raise PermissionError(f"bridge save 路径越界：{path}（仅允许写入 {base_root}）")
    if path.suffix.lower() != ".st":
        raise PermissionError(f"bridge save 仅允许写入 .st 文件，拒绝：{path.suffix!r}")
    source = _clean(payload.get("source", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return {"path": str(path), "bytes": len(source.encode("utf-8")), "lines": source.count("\n") + 1}


COMMANDS = {
    "check": cmd_check,
    "simulate": cmd_simulate,
    "explain": cmd_explain,
    "docs": cmd_docs,
    "save": cmd_save,
}


# --------------------------------------------------------------------- main ---
def main() -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(json.dumps({"ok": False, "error": f"usage: bridge.py {{{'|'.join(COMMANDS)}}}"}))
        return 2

    command = sys.argv[1]
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        result = COMMANDS[command](payload)
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False, default=str))
        return 0
    except Exception as e:  # noqa: BLE001
        detail = f"{type(e).__name__}: {e}"
        if "--trace" in sys.argv:
            detail += "\n" + traceback.format_exc()
        print(json.dumps({"ok": False, "error": detail}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())