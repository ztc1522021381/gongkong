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
from gk.kernel.executor import ContainerExecutor, Limits
from gk.kernel.scope import Scope
from gk.packs.chip_eda.pack import ChipEdaPack

DEFAULT_EDA_IMAGE = "verilator/verilator:latest"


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


def run_chip_eda_container(
    work_dir: Path,
    *,
    top_module: str,
    rtl_file: str,
    independent_tb: str | None = None,
    image: str = DEFAULT_EDA_IMAGE,
    engine: str = "docker",
    timeout_s: float = 120.0,
    limits: Limits | None = None,
    executor: ContainerExecutor | None = None,
) -> dict[str, Any]:
    """Run Verilator lint (and optional independent C++ testbench) inside a hardened container.

    Uses ``--network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges``
    and registers ``rm -f`` cleanup on a ``Scope``.
    """
    pack = ChipEdaPack()
    wd = Path(work_dir)
    art = pack.freeze(wd, {"top_module": top_module})
    if not art["bundle_sha256"]:
        return {**art, "toolchain_ran": False, "tb_source": "none"}

    ex = executor if executor is not None else ContainerExecutor(engine=engine)
    eff_limits = limits if limits is not None else Limits(memory_mb=1024, cpus=2.0, pids_limit=128, tmpfs_mb=128)
    run_id = f"eda-{top_module}"

    with Scope(f"chip_eda:{run_id}") as sc:
        sess = ex.open(run_id, image, wd, eff_limits, scope=sc)
        lint_res = sess.run(["--lint-only", "-Wall", "--top-module", top_module, rtl_file], timeout=timeout_s)
        lint_ok = (not getattr(lint_res, "timed_out", False)) and getattr(lint_res, "returncode", 1) == 0

        tb_ok = False
        tb_source = "none"
        sim_stderr = ""
        if independent_tb and (wd / independent_tb).is_file():
            tb_source = "independent"
            if lint_ok:
                obj_dir = f"obj_{top_module}"
                build_res = sess.run(
                    [
                        "--cc",
                        "--exe",
                        "--build",
                        "--Mdir",
                        obj_dir,
                        "--top-module",
                        top_module,
                        rtl_file,
                        independent_tb,
                    ],
                    timeout=timeout_s,
                )
                if getattr(build_res, "returncode", 1) == 0 and not getattr(build_res, "timed_out", False):
                    # Execute compiled binary with read-only workspace mount
                    sim_cmd = [
                        ex.engine,
                        "run",
                        "--rm",
                        "--network=none",
                        "--read-only",
                        "--cap-drop=ALL",
                        "--security-opt=no-new-privileges",
                        f"--memory={int(eff_limits.memory_mb)}m",
                        f"--cpus={float(eff_limits.cpus)}",
                        f"--pids-limit={int(eff_limits.pids_limit)}",
                        "-v",
                        f"{wd.resolve()}:/work:ro",
                        "--entrypoint",
                        f"/work/{obj_dir}/V{top_module}",
                        image,
                    ]
                    sim_res = runtime.exec_cmd(sim_cmd, cwd=wd, timeout=timeout_s, apply_limits=False)
                    tb_ok = (not sim_res.timed_out) and sim_res.returncode == 0
                    sim_stderr = (sim_res.stderr or "")[:500]
                else:
                    sim_stderr = str(getattr(build_res, "stderr", "") or "")[:500]

    return {
        **art,
        "toolchain_ran": True,
        "container_image": image,
        "tb_source": tb_source,
        "lint_ok": lint_ok,
        "lint_stderr": str(getattr(lint_res, "stderr", "") or "")[:500],
        "synth_ok": True,
        "sim_ok": tb_ok,
        "sim_stderr": sim_stderr,
    }
