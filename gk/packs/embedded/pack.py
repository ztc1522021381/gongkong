"""Embedded DirectionPack adapter (Layer 4: pack='embedded', F3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gk.bus.packs import JudgeResult
from gk.governance import evidence


class EmbeddedPack:
    """Adapter exposing the Embedded direction via ``gk.bus.packs.DirectionPack``."""

    id = "embedded"

    def prepare(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        wd = Path(work_dir)
        wd.mkdir(parents=True, exist_ok=True)
        return {"direction": self.id, "work_dir": str(wd), "target": str(spec.get("target") or "")}

    def tools(self, ctx: Any) -> list[Any]:
        return []

    def freeze(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        files, bundle_sha = evidence.bundle(Path(work_dir))
        return {
            "bundle_files": files,
            "bundle_sha256": bundle_sha,
        }

    def judge(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> JudgeResult:
        if not artifacts.get("bundle_sha256"):
            return JudgeResult(verdict="undetermined", reasons=("no_bundle_hash",))
        raw_v = str(artifacts.get("verdict") or "undetermined").strip().lower()
        reasons = tuple(str(r) for r in (artifacts.get("reasons") or ()))
        if raw_v not in ("pass", "fail", "undetermined"):
            raw_v = "undetermined"
            reasons = (*reasons, "invalid_verdict")
        return JudgeResult(verdict=raw_v, reasons=reasons, details={"bundle_sha256": artifacts["bundle_sha256"]})

    def view(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "direction": self.id,
            "renderers": ["code", "log", "file", "verdict", "acceptance"],
            "bundle_file_count": len(artifacts.get("bundle_files") or ()),
        }
