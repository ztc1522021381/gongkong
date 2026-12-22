"""End-to-end: RuSTy ST -> LLVM IR -> JIT -> 扫描周期仿真.

No C compiler, no linker, no interpreter. Pure Python + llvmlite.

Usage:
    python run_plc.py samples/ok.st --cycles 5
"""
from __future__ import annotations

import argparse
import ctypes
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import llvmlite.binding as llvm

import compiler_probe
import layout

HERE = Path(__file__).resolve().parent
# 编译器路径按平台选（Windows: bin/plc.exe，Linux: bin/plc），也可用环境变量 PLC_EXE 覆盖
PLC_EXE = compiler_probe.find_compiler(HERE)

# 子进程超时（秒）。plc.exe 正常 1–3 秒返回；给足余量，但绝不能无限等：
# 超时会杀掉子进程并抛 PlcTimeout，由工具层转成「工具失败」回给模型/界面。
CHECK_TIMEOUT = 60.0
COMPILE_TIMEOUT = 60.0
SIM_TIMEOUT = 180.0


class PlcTimeout(RuntimeError):
    """plc.exe 或仿真子进程超时（子进程已被杀掉）。"""


class UnsafeStError(ValueError):
    """ST 源码含危险低层/外部调用语法，拒绝编入本地 MCJIT。"""


_ST_COMMENT_RE = re.compile(r"\(\*.*?\*\)|//[^\n]*", re.S)
_ST_STRING_RE = re.compile(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"")
_ST_FORBIDDEN_RE = re.compile(
    r"\b(VAR_EXTERNAL|EXTERNAL|C_EXTERN|REF_TO|REFERENCE\s+TO|POINTER\s+TO|"
    r"__SYSTEM|__NEW|__DELETE|__TRY|__VARINFO|__CURRENTTASK|__POUNAME)\b|"
    r"\b(ADR|REF)\s*\(",
    re.I,
)
_IR_DECLARE_RE = re.compile(r"^\s*declare\b.*?@\"?([A-Za-z0-9_.$]+)\"?\s*\(", re.M)
_IR_ASM_RE = re.compile(r"\bcall\b[^\n]*\basm\b", re.I)
_ALLOWED_IR_INTRINSIC_PREFIXES = (
    "llvm.memcpy.",
    "llvm.memset.",
    "llvm.memmove.",
    "llvm.lifetime.",
    "llvm.dbg.",
    "llvm.assume",
    "llvm.fabs.",
    "llvm.sqrt.",
    "llvm.floor.",
    "llvm.ceil.",
    "llvm.trunc.",
    "llvm.round.",
    "llvm.abs.",
    "llvm.smin.",
    "llvm.smax.",
    "llvm.umin.",
    "llvm.umax.",
    "llvm.minnum.",
    "llvm.maxnum.",
    "llvm.bswap.",
    "llvm.ctlz.",
    "llvm.cttz.",
    "llvm.ctpop.",
    "llvm.fshl.",
    "llvm.fshr.",
    "llvm.sadd.with.overflow.",
    "llvm.ssub.with.overflow.",
    "llvm.smul.with.overflow.",
    "llvm.uadd.with.overflow.",
    "llvm.usub.with.overflow.",
    "llvm.umul.with.overflow.",
)


def strip_st_comments_and_strings(st_text: str) -> str:
    """单遍状态机 ST 词法剥离器（支持嵌套 (* (* *) *)、//、'...' 与 "..." 转义）。

    替代易被 `'(*'` / `'//'` 绕过的正则剥离方案（N7）。
    """
    src = st_text or ""
    n = len(src)
    i = 0
    out: list[str] = []
    block_depth = 0
    state = "CODE"  # CODE | SQ | DQ | LINE | BLOCK
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if state == "CODE":
            if ch == "(" and nxt == "*":
                state = "BLOCK"
                block_depth = 1
                out.append(" ")
                i += 2
            elif ch == "/" and nxt == "/":
                state = "LINE"
                out.append(" ")
                i += 2
            elif ch == "'":
                state = "SQ"
                out.append("''")
                i += 1
            elif ch == '"':
                state = "DQ"
                out.append('""')
                i += 1
            else:
                out.append(ch)
                i += 1
        elif state == "BLOCK":
            if ch == "(" and nxt == "*":
                block_depth += 1
                i += 2
            elif ch == "*" and nxt == ")":
                block_depth -= 1
                if block_depth == 0:
                    state = "CODE"
                    out.append(" ")
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
        elif state == "LINE":
            if ch == "\n":
                state = "CODE"
                out.append("\n")
            i += 1
        elif state == "SQ":
            if ch == "'" and nxt == "'":
                i += 2
            elif ch == "'":
                state = "CODE"
                i += 1
            else:
                i += 1
        elif state == "DQ":
            if ch == '"' and nxt == '"':
                i += 2
            elif ch == '"':
                state = "CODE"
                i += 1
            else:
                i += 1
    return "".join(out)


def check_st_safety(st_text: str) -> None:
    """编译/JIT 前拒绝外部符号、指针与系统调用原语（单遍状态机剥离注释与字符串）。"""
    stripped = strip_st_comments_and_strings(st_text)
    m = _ST_FORBIDDEN_RE.search(stripped)
    if m:
        raise UnsafeStError(
            f"ST 源码含禁止的底层/外部语法 {m.group(0)!r}，出于安全限制拒绝本地 MCJIT 执行"
        )


def check_ir_safety(ir_text: str) -> None:
    """编译后 LLVM IR 外部符号白名单审计（防语法绕过直达 MCJIT）。"""
    text = ir_text or ""
    if _IR_ASM_RE.search(text):
        raise UnsafeStError("LLVM IR 含内联汇编调用（asm），拒绝加载至 MCJIT")
    for m in _IR_DECLARE_RE.finditer(text):
        sym = m.group(1)
        if not sym.startswith(_ALLOWED_IR_INTRINSIC_PREFIXES):
            raise UnsafeStError(
                f"LLVM IR 含未授权的外部声明 @{sym}，拒绝加载至 MCJIT"
            )


def _minimal_env() -> dict[str, str]:
    import runtime as _rt

    return _rt.minimal_env()


def _run(cmd: list[str], timeout: float, what: str, *, apply_limits: bool = False) -> subprocess.CompletedProcess:
    import runtime as _rt

    res = _rt.exec_cmd(cmd, timeout=timeout, env=_minimal_env(), apply_limits=apply_limits)
    if res.timed_out:
        raise PlcTimeout(f"{what} 超过 {timeout:.0f}s 未返回，已终止子进程")
    return subprocess.CompletedProcess(cmd, res.returncode, res.stdout, res.stderr)


# ---------------------------------------------------------------- compile ---
@dataclass
class Diagnostics:
    ok: bool
    syntax_errors: list[str]
    messages: list[str]
    raw: str


def check_st(src: Path, plc_exe: Path = PLC_EXE, timeout: float = CHECK_TIMEOUT) -> Diagnostics:
    """Run `plc --check`. Needs no linker and no LLVM toolchain."""
    proc = _run([str(plc_exe), str(src), "--check", "--error-format=clang"], timeout, f"plc.exe --check（{src.name}）")
    out = (proc.stdout or "") + (proc.stderr or "")
    errors = [ln for ln in out.splitlines() if "error" in ln.lower()]
    return Diagnostics(ok=proc.returncode == 0, syntax_errors=errors, messages=out.splitlines(), raw=out)


def compile_to_ir(src: Path, out: Path, plc_exe: Path = PLC_EXE, timeout: float = COMPILE_TIMEOUT) -> Path:
    """Emit a single-module LLVM IR file. No linker required."""
    check_st_safety(Path(src).read_text(encoding="utf-8-sig", errors="replace"))
    proc = _run(
        [str(plc_exe), str(src), "--ir", "--single-module", "-O", "none", "--fno-ident", "-o", str(out)],
        timeout,
        f"plc.exe --ir（{src.name}）",
    )
    if proc.returncode != 0 or not out.exists():
        raise RuntimeError(f"IR generation failed:\n{proc.stdout}\n{proc.stderr}")
    check_ir_safety(out.read_text(encoding="utf-8", errors="replace"))
    return out


# -------------------------------------------------------------------- JIT ---
class JitRuntime:
    """Load RuSTy IR in-process and expose each PROGRAM as a callable cycle.

    重要：MCJIT 的 engine 一旦被回收，它分配的可执行内存就失效了。如果进程里
    连续创建多个 engine，旧 engine 的代码段可能被新 engine 复用/覆写，表现为
    「变量读到垃圾值」。所以这里用类级单例池：同一个 engine 只保留一个，
    新程序加载时先彻底 release 旧的。
    """

    _live: list["JitRuntime"] = []

    def __init__(self) -> None:
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        self.target = llvm.Target.from_default_triple()
        self.tm = self.target.create_target_machine()
        self.td = llvm.create_target_data(str(self.tm.target_data))
        self.engine: llvm.ExecutionEngine | None = None
        self.module: llvm.ModuleRef | None = None
        self.backing: llvm.ModuleRef | None = None
        self.layouts: dict[str, layout.PouLayout] = {}
        self._buffers: dict[str, ctypes.Array] = {}
        self._fns: dict[str, object] = {}

    def close(self) -> None:
        self._fns.clear()
        self._buffers.clear()
        self.layouts = {}
        if self.engine is not None:
            try:
                self.engine.remove_module(self.module)  # type: ignore[arg-type]
            except Exception:
                pass
        # 显式切断所有引用，让 MCJIT 的可执行内存真正归还。
        self.engine = None
        self.module = None
        self.backing = None
        self.tm = None
        self.td = None

    def __enter__(self) -> "JitRuntime":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def load(self, ir_path: Path, st_path: Path) -> None:
        # 先关掉进程里其它还活着的 runtime，避免可执行内存互相踩。
        for other in list(JitRuntime._live):
            other.close()
        JitRuntime._live.clear()

        ir_text = ir_path.read_text(encoding="utf-8")
        check_ir_safety(ir_text)
        mod = llvm.parse_assembly(ir_text)
        # RuSTy's datalayout/triple must be reconciled with the JIT target,
        # otherwise MCJIT asserts on a mismatch.
        mod.triple = self.tm.triple
        mod.data_layout = str(self.tm.target_data)
        mod.verify()

        backing = llvm.parse_assembly("")
        backing.triple = self.tm.triple
        backing.data_layout = str(self.tm.target_data)
        engine = llvm.create_mcjit_compiler(backing, self.tm)
        engine.add_module(mod)
        engine.finalize_object()
        engine.run_static_constructors()

        self.engine = engine
        self.module = mod
        self.backing = backing
        JitRuntime._live.append(self)

        layouts = layout.parse_layouts(ir_text, mod, self.td)
        st_text = st_path.read_text(encoding="utf-8-sig")
        for pou, lay in layouts.items():
            try:
                layout.bind_tree(lay, st_text)
            except ValueError:
                continue  # POU not declared in this file

            # Instance buffer, generously padded so any padding/alignment is safe.
            self._buffers[pou] = ctypes.create_string_buffer(lay.total_size + 64)
            addr = engine.get_function_address(pou)
            if addr == 0:
                raise RuntimeError(f"symbol {pou!r} missing from JIT")
            self._fns[pou] = ctypes.CFUNCTYPE(None, ctypes.c_void_p)(addr)
        self.layouts = layouts

    @property
    def pous(self) -> list[str]:
        return [p for p in self._fns]

    def step(self, pou: str, inputs: dict | None = None) -> dict:
        """Run exactly one scan of `pou`: set inputs -> call -> read all vars."""
        lay = self.layouts[pou]
        buf = self._buffers[pou]
        if inputs:
            lay.write(buf, inputs)
        self._fns[pou](buf)
        return lay.read(buf)

    def read(self, pou: str) -> dict:
        return self.layouts[pou].read(self._buffers[pou])

    def snapshot(self, pou: str) -> dict:
        return lay_read(self.layouts[pou], self._buffers[pou])


def lay_read(lay: layout.PouLayout, buf) -> dict:
    return lay.read(buf)


def simulate_in_subprocess(
    st_path: Path, cycles: int, inputs: dict | None, plc_exe: Path | None = None, timeout: float = SIM_TIMEOUT
) -> dict:
    """在独立子进程里跑仿真，把 trace 以 JSON 返回。

    为什么必须隔进程：MCJIT 的可执行内存一旦释放，同一进程内再 create_mcjit_compiler
    拿到的页可能与上一个 engine 重叠，表现为「嵌套 FB 读到垃圾值」。隔进程是唯一
    可靠的隔离方式，代价约 200~400ms。

    编译和仿真都有超时：超时杀掉子进程并抛 PlcTimeout，不会让调用方无限等。
    """
    ir_path = st_path.with_suffix(".ll")
    compile_to_ir(st_path, ir_path, plc_exe or PLC_EXE)

    payload = {"ir": str(ir_path), "st": str(st_path), "cycles": cycles, "inputs": inputs or {}}
    tmp = Path(tempfile.mkdtemp(prefix="plc-job-"))
    try:
        job = tmp / "job.json"
        job.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        proc = _run(
            [sys.executable, str(Path(__file__).resolve()), "--simulate-job", str(job)],
            timeout,
            f"仿真子进程（{cycles} 周期）",
            apply_limits=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"仿真子进程失败:\n{proc.stdout}\n{proc.stderr}")
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"仿真子进程返回非 JSON:\n{proc.stdout[:1000]}") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _simulate_job(job_path: str) -> int:
    """子进程入口：读 job.json，跑仿真，打印 JSON。"""
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    rt = JitRuntime()
    try:
        rt.load(Path(job["ir"]), Path(job["st"]))
        if not rt.pous:
            print(json.dumps({"error": "no POU found"}))
            return 1
        pou = rt.pous[0]
        lay = rt.layouts[pou]
        drive = job.get("inputs") or {}
        trace = []
        for c in range(1, max(1, int(job["cycles"])) + 1):
            inj = drive.get(str(c)) or drive.get(c) or {}
            state = rt.step(pou, inj)
            clean = {}
            for k, v in state.items():
                if isinstance(v, dict):
                    clean[k] = {kk: vv for kk, vv in v.items() if not kk.startswith("__")}
                else:
                    clean[k] = v
            trace.append({"cycle": c, "state": clean})
        print(
            json.dumps(
                {
                    "pou": pou,
                    "fields": [{"name": f.name, "type": f.llvm_type, "offset": f.offset} for f in lay.fields],
                    "trace": trace,
                },
                ensure_ascii=False,
                default=str,
            )
        )
        return 0
    finally:
        rt.close()


# ------------------------------------------------------------------- main ---
def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--simulate-job":
        return _simulate_job(sys.argv[2])
    return _main_cli()


def _main_cli() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("st", help="path to a .st file")
    ap.add_argument("--cycles", type=int, default=5)
    ap.add_argument("--pou", help="which PROGRAM to run (default: first)")
    ap.add_argument("--json", action="store_true", help="emit a JSON trace")
    ap.add_argument("--keep-ir", action="store_true")
    args = ap.parse_args()

    src = Path(args.st)
    if not src.exists():
        print(f"no such file: {src}", file=sys.stderr)
        return 2

    print(f"=== 1. validate {src.name} ===")
    diag = check_st(src)
    if not diag.ok:
        print("FAILED")
        for e in diag.syntax_errors[:10]:
            print("   ", e)
        return 1
    print("OK (no linker needed)")

    tmpdir = Path(tempfile.mkdtemp(prefix="plc-")) if not args.keep_ir else HERE / "out"
    tmpdir.mkdir(parents=True, exist_ok=True)
    ir_path = tmpdir / (src.stem + ".ll")

    print(f"=== 2. emit IR -> {ir_path} ===")
    try:
        compile_to_ir(src, ir_path)
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"OK ({ir_path.stat().st_size} bytes)")

    print("=== 3. JIT load ===")
    rt = JitRuntime()
    rt.load(ir_path, src)
    print(f"OK, POUs: {rt.pous}")
    pou = args.pou or rt.pous[0]
    lay = rt.layouts[pou]
    print(f"using {pou}: " + ", ".join(f"{f.name}@{f.offset}({f.llvm_type})" for f in lay.fields))

    print(f"=== 4. run {args.cycles} scan cycles ===")

    # Drive the POU using whatever BOOL inputs it actually declares, instead of
    # assuming a fixed variable set.
    bool_inputs = [f.name for f in lay.fields if f.llvm_type == "i8" and f.nested is None]
    drive = bool_inputs[0] if bool_inputs else None
    bench = bool_inputs[1] if len(bool_inputs) > 1 else None
    print(f"drive: {drive!r} on at c2; {bench!r} on at c{max(3, args.cycles // 2)}")

    trace = []
    stop_cycle = max(3, args.cycles // 2)
    for c in range(1, args.cycles + 1):
        inputs = {}
        if drive and c == 2:
            inputs[drive] = 1
        if bench and c == stop_cycle:
            inputs[bench] = 1
        state = rt.step(pou, inputs)
        trace.append({"cycle": c, "state": state})
        keys = [f.name for f in lay.fields]
        parts = []
        for k in keys:
            v = state[k]
            parts.append(f"{k}={{...}}" if isinstance(v, dict) else f"{k}={v}")
        print(f"  c{c}: " + "  ".join(parts))

    # --- assertions, derived from the ST symbols that actually exist ---
    print("=== 5. assert ===")
    by_cycle = {t["cycle"]: t["state"] for t in trace}
    checks: list[tuple[str, bool]] = []

    if drive and "Alarm" in by_cycle[1]:
        checks.append(("c1 Alarm off (input low)", by_cycle[1]["Alarm"] == 0))
        checks.append((f"Alarm asserts by c{args.cycles}", any(by_cycle[c]["Alarm"] == 1 for c in by_cycle)))
    elif drive and "Motor" in by_cycle[1]:
        checks.append(("c1 Motor off (Start=0)", by_cycle[1]["Motor"] == 0))
        checks.append(("c3 Motor on (Start=1, Stop=0)", by_cycle[3]["Motor"] == 1))
        if bench and stop_cycle in by_cycle:
            checks.append((f"c{stop_cycle} Motor off after {bench}", by_cycle[stop_cycle]["Motor"] == 0))

    # Any timer-ish nested FB: report its ET progression as evidence.
    for f in lay.fields:
        if f.nested is not None:
            q = [t["state"][f.name].get("ET") for t in trace if isinstance(t["state"].get(f.name), dict)]
            print(f"  info {f.name}.ET per cycle: {q}")
            checks.append((f"{f.name} instance rendered", all(x is not None for x in q)))

    ok = all(passed for _, passed in checks) if checks else False
    for label, passed in checks:
        print(f"  {'PASS' if passed else 'FAIL'}  {label}")

    if args.json:
        print(json.dumps({"pou": pou, "trace": trace, "passed": ok}, indent=2, default=str))

    if not args.keep_ir:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print("\nRESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
