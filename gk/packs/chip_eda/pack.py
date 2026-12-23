"""Open-source Chip EDA DirectionPack skeleton (I1: Verilator / Yosys).

Scope:
  - Open-source RTL lint / simulation / synthesis only (no commercial EDA, no tape-out).
  - Verdicts MUST come from an independent testbench (``tb_source == "independent"``);
    model-written testbenches are never trusted as acceptance evidence.
  - Missing toolchain (Verilator / Yosys) always yields ``undetermined``, never ``pass``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from gk.bus.packs import JudgeResult

RTL_EXTS = (".v", ".sv", ".vh", ".svh")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class ChipEdaPack:
    """Third direction pack proving zero-core-change extensibility (I1)."""

    id = "chip_eda"

    def prepare(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        wd = Path(work_dir)
        wd.mkdir(parents=True, exist_ok=True)
        return {
            "direction": self.id,
            "work_dir": str(wd),
            "top_module": str(spec.get("top_module") or ""),
            "tools": ("verilator", "yosys"),
        }

    def tools(self, ctx: Any) -> list[Any]:
        # Real Verilator/Yosys tool wrappers attach here once container image (E1) is enabled.
        return []

    def freeze(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        wd = Path(work_dir)
        files: list[dict[str, str]] = []
        if wd.is_dir():
            for p in sorted(wd.rglob("*")):
                if p.is_file() and not p.is_symlink() and p.suffix.lower() in RTL_EXTS:
                    files.append({"path": p.relative_to(wd).as_posix(), "sha256": _sha256_file(p)})
        digest = hashlib.sha256(json.dumps(files, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        return {
            "rtl_files": files,
            "bundle_sha256": digest if files else "",
            "top_module": str(spec.get("top_module") or ""),
        }

    def judge(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> JudgeResult:
        bundle_sha = str(artifacts.get("bundle_sha256") or "")
        if not bundle_sha:
            return JudgeResult(verdict="undetermined", reasons=("no_rtl_files",))
        if not artifacts.get("toolchain_ran"):
            return JudgeResult(verdict="undetermined", reasons=("toolchain_missing_or_not_run",))
        if str(artifacts.get("tb_source") or "") != "independent":
            return JudgeResult(verdict="undetermined", reasons=("untrusted_testbench_source",))
        lint_ok = bool(artifacts.get("lint_ok"))
        sim_ok = bool(artifacts.get("sim_ok"))
        synth_ok = bool(artifacts.get("synth_ok", True))
        reasons: list[str] = []
        if not lint_ok:
            reasons.append("verilator_lint_failed")
        if not sim_ok:
            reasons.append("independent_sim_failed")
        if not synth_ok:
            reasons.append("yosys_synth_failed")
        if reasons:
            return JudgeResult(verdict="fail", reasons=tuple(reasons), details={"bundle_sha256": bundle_sha})
        return JudgeResult(
            verdict="pass",
            reasons=("lint_ok", "independent_sim_pass", "synth_ok"),
            details={"bundle_sha256": bundle_sha},
        )

    def view(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "direction": self.id,
            "renderers": ["code", "log", "verdict", "acceptance"],
            "rtl_file_count": len(artifacts.get("rtl_files") or ()),
        }
