"""PLC DirectionPack adapter (Layer 4: pack='plc', F2)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gk.bus.packs import JudgeResult
from gk.governance import evidence


class PlcPack:
    """Adapter exposing the PLC direction via ``gk.bus.packs.DirectionPack``."""

    id = "plc"

    def prepare(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        wd = Path(work_dir)
        wd.mkdir(parents=True, exist_ok=True)
        return {"direction": self.id, "work_dir": str(wd), "points_count": len(spec.get("points") or ())}

    def tools(self, ctx: Any) -> list[Any]:
        import run_plc
        from tools import build_toolbox

        work_dir = getattr(ctx, "work_dir", None)
        if work_dir is None:
            return []
        box = build_toolbox(Path(work_dir), run_plc, plc_exe=run_plc.PLC_EXE)
        return list(box.tools.values())

    def freeze(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]:
        import verdict

        wd = Path(work_dir)
        st = wd / "agent.st"
        source = st.read_text(encoding="utf-8") if st.is_file() else ""
        spec_text = evidence.canonical_spec_text(spec)
        return {
            "source": source,
            "source_sha256": verdict.sha256_text(source) if source else "",
            "spec_sha256": verdict.sha256_text(spec_text),
        }

    def judge(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> JudgeResult:
        if not artifacts.get("source_sha256"):
            return JudgeResult(verdict="undetermined", reasons=("no_candidate_source",))
        raw_v = str(artifacts.get("verdict") or "undetermined").strip().lower()
        reasons = tuple(str(r) for r in (artifacts.get("reasons") or ()))
        if raw_v not in ("pass", "fail", "undetermined"):
            raw_v = "undetermined"
            reasons = (*reasons, "invalid_verdict")
        return JudgeResult(verdict=raw_v, reasons=reasons, details={"source_sha256": artifacts["source_sha256"]})

    def view(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "direction": self.id,
            "renderers": ["code", "table", "timeseries", "verdict", "acceptance", "diff"],
            "spec_digest": json.dumps(spec.get("points") or [], ensure_ascii=False)[:120],
        }
