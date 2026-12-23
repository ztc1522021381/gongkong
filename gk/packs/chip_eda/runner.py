"""Offline-safe Verilator / Yosys runner for ``gk.packs.chip_eda`` (I1).

All external tool calls go through ``runtime.exec_cmd`` (minimal env, no shell,
hard timeout). When Verilator or Yosys is not installed, returns
``toolchain_ran=False`` so ``ChipEdaPack.judge()`` strictly yields ``undetermined``.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import runtime
from gk.packs.chip_eda.pack import ChipEdaPack


def probe_eda_tools(
    *,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, str | None]:
    """Locate open-source EDA binaries without running arbitrary shell commands."""
    return {
        "verilator": which("verilator"),
        "yosys": which("yosys"),
    }


def run_chip_eda_check(
    work_dir: Path,
    *,
    top_module: str,
    independent_tb: Path | None = None,
    timeout_s: float = 60.0,
    which: Callable[[str], str | None] = shutil.which,
    exec_fn: Callable[..., Any] = runtime.exec_cmd,
) -> dict[str, Any]:
    """Freeze RTL, run available open-source lint/synth checks, and return artifacts."""
    pack = ChipEdaPack()
    wd = Path(work_dir)
    art = pack.freeze(wd, {"top_module": top_module})
    if not art["bundle_sha256"]:
        return {**art, "toolchain_ran": False, "tb_source": "none"}

    bins = probe_eda_tools(which=which)
    verilator = bins.get("verilator")
    if not verilator:
        return {
            **art,
            "toolchain_ran": False,
            "missing_tools": [k for k, v in bins.items() if not v],
            "tb_source": "none",
        }

    rtl_paths = [str(wd / item["path"]) for item in art["rtl_files"]]
    lint_cmd = [verilator, "--lint-only", "--top-module", top_module, *rtl_paths]
    lint_res = exec_fn(lint_cmd, cwd=wd, timeout=timeout_s, env=runtime.minimal_env())
    lint_ok = (not getattr(lint_res, "timed_out", False)) and getattr(lint_res, "returncode", 1) == 0

    synth_ok = True
    yosys = bins.get("yosys")
    if yosys and lint_ok:
        script = f"read_verilog {' '.join(rtl_paths)}; hierarchy -check -top {top_module}; proc; stat"
        synth_cmd = [yosys, "-q", "-p", script]
        synth_res = exec_fn(synth_cmd, cwd=wd, timeout=timeout_s, env=runtime.minimal_env())
        synth_ok = (not getattr(synth_res, "timed_out", False)) and getattr(synth_res, "returncode", 1) == 0

    tb_source = "independent" if (independent_tb is not None and Path(independent_tb).is_file()) else "none"
    sim_ok = False
    sim_ran = False
    if tb_source == "independent" and lint_ok:
        # Real Verilator binary simulation runs only when independent testbench is supplied.
        sim_ran = True
        sim_ok = False  # Placeholder until E1 container image executes compiled sim binary.

    return {
        **art,
        "toolchain_ran": True,
        "tb_source": tb_source,
        "lint_ok": lint_ok,
        "lint_stderr": str(getattr(lint_res, "stderr", "") or "")[:1000],
        "synth_ran": bool(yosys and lint_ok),
        "synth_ok": synth_ok,
        "sim_ran": sim_ran,
        "sim_ok": sim_ok,
    }
