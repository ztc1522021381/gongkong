"""Scan-cycle simulation: compile ST to LLVM IR, JIT it, step the program.

Why a subprocess: MCJIT hands out executable pages per engine. Creating a
second engine in the same process can reuse pages the first one still owns,
which shows up as nested function blocks reading garbage. Isolating each
simulation in its own interpreter costs a few hundred milliseconds and removes
the entire class of bug.

Why JIT at all: RuSTy can emit a shared library, but that needs a linker
(cc / clang / ld.lld / ld) which a bare Windows box does not have. `--ir` plus
llvmlite needs neither.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import llvmlite.binding as llvm

import layout as layout_mod

HERE = Path(__file__).resolve().parent
PLC_EXE = HERE / "plc.exe"

_INITIALISED = False


def _init_llvm() -> None:
    global _INITIALISED
    if _INITIALISED:
        return
    llvm.initialize_native_target()
    llvm.initialize_native_asmprinter()
    _INITIALISED = True


class JitProgram:
    """One loaded program: its layouts, instance buffers, and entry pointers."""

    def __init__(self) -> None:
        _init_llvm()
        self.target = llvm.Target.from_default_triple()
        self.tm = self.target.create_target_machine()
        self.td = llvm.create_target_data(str(self.tm.target_data))
        self.engine = None
        self.module = None
        self.backing = None
        self.layouts: dict[str, layout_mod.PouLayout] = {}
        self._buffers: dict[str, ctypes.Array] = {}
        self._fns: dict[str, object] = {}

    def close(self) -> None:
        self._fns.clear()
        self._buffers.clear()
        self.layouts = {}
        if self.engine is not None and self.module is not None:
            try:
                self.engine.remove_module(self.module)
            except Exception:
                pass
        self.engine = None
        self.module = None
        self.backing = None

    def load(self, ir_path: Path, st_path: Path) -> None:
        _init_llvm()
        ir_text = ir_path.read_text(encoding="utf-8")
        mod = llvm.parse_assembly(ir_text)
        # RuSTy targets windows-msvc; MCJIT in llvmlite asserts on a datalayout
        # mismatch, so adopt the JIT's own triple and layout.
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

        layouts = layout_mod.parse_layouts(ir_text, mod, self.td)
        st_text = st_path.read_text(encoding="utf-8-sig")
        for pou, lay in layouts.items():
            try:
                layout_mod.bind_tree(lay, st_text)
            except ValueError:
                continue
            self._buffers[pou] = ctypes.create_string_buffer(lay.total_size + 128)
            addr = engine.get_function_address(pou)
            if addr == 0:
                continue
            self._fns[pou] = ctypes.CFUNCTYPE(None, ctypes.c_void_p)(addr)
        self.layouts = {k: v for k, v in layouts.items() if k in self._fns}

    @property
    def pous(self) -> list[str]:
        return list(self._fns)

    def step(self, pou: str, inputs: dict | None = None) -> dict:
        lay = self.layouts[pou]
        buf = self._buffers[pou]
        if inputs:
            lay.write(buf, inputs)
        self._fns[pou](buf)
        return _strip_private(lay.read(buf))


def _strip_private(state: dict) -> dict:
    out: dict = {}
    for key, value in state.items():
        if key.startswith("__"):
            continue
        out[key] = _strip_private(value) if isinstance(value, dict) else value
    return out


def compile_to_ir(st_path: Path, ir_path: Path, plc_exe: Path | None = None) -> Path:
    exe = plc_exe or PLC_EXE
    try:
        proc = subprocess.run(
            [str(exe), str(st_path), "--ir", "--single-module", "-O", "none", "--fno-ident",
             "-o", str(ir_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("plc.exe --ir 超过 60s 未返回，已终止子进程") from e
    if proc.returncode != 0 or not ir_path.exists():
        raise RuntimeError(f"IR generation failed:\n{(proc.stdout or '') + (proc.stderr or '')}")
    return ir_path


def simulate(st_path: Path, cycles: int, inputs: dict) -> dict:
    """Run `cycles` scans of the first program and return the trace."""
    cycles = max(1, min(int(cycles), 5000))   # 与主工程同一个上限，防止一句 cycles=10**9 跑死机器
    tmp = Path(tempfile.mkdtemp(prefix="plc-sim-"))
    ir_path = tmp / "unit.ll"
    compile_to_ir(st_path, ir_path)

    prog = JitProgram()
    try:
        prog.load(ir_path, st_path)
        if not prog.pous:
            raise RuntimeError("no executable PROGRAM found in the source")
        pou = prog.pous[0]
        lay = prog.layouts[pou]

        trace: list[dict] = []
        for cycle in range(1, max(1, int(cycles)) + 1):
            injection = inputs.get(str(cycle)) or inputs.get(cycle) or {}
            try:
                state = prog.step(pou, injection)
            except KeyError as e:
                raise RuntimeError(f"cycle {cycle}: {e}") from e
            trace.append({"cycle": cycle, "state": state})

        return {
            "pou": pou,
            "fields": [
                {"name": f.name, "type": f.llvm_type, "offset": f.offset}
                for f in lay.fields
                if not f.name.startswith("__")
            ],
            "trace": trace,
        }
    finally:
        prog.close()


# ------------------------------------------------------------- entry point ---
def main() -> int:
    """Internal entry: `python simulator.py unit.st cycles inputs.json`."""
    if len(sys.argv) < 4:
        print(json.dumps({"ok": False, "error": "usage: simulator.py <st> <cycles> <inputs.json>"}))
        return 2
    st_path = Path(sys.argv[1])
    cycles = int(sys.argv[2])
    inputs = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
    try:
        print(json.dumps({"ok": True, "result": simulate(st_path, cycles, inputs)}, default=str))
        return 0
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())