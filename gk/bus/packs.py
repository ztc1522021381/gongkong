"""Uniform direction pack contract & fault-isolated registry (Layer 2: bus, F1).

Every direction (PLC, embedded, future chem / chip_eda) plugs into the host
kernel through the same ``DirectionPack`` Protocol:

  - ``prepare(work_dir, spec)``   prepare workspace / project template
  - ``tools(ctx)``                return list of Tool instances for this run
  - ``freeze(work_dir, spec)``    freeze immutable artifact hash/bundle
  - ``judge(artifacts, spec)``    return a three-state ``JudgeResult``
  - ``view(artifacts, spec)``     return UI-ready declarative view payload
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

VALID_VERDICTS: tuple[str, ...] = ("pass", "fail", "undetermined")


@dataclass(frozen=True)
class JudgeResult:
    """Three-state verdict returned by every direction pack."""

    verdict: str
    reasons: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.verdict not in VALID_VERDICTS:
            raise ValueError(f"非法判定结论 {self.verdict!r}（仅允许 {VALID_VERDICTS}）")

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "reasons": list(self.reasons),
            "details": dict(self.details),
        }


@runtime_checkable
class DirectionPack(Protocol):
    id: str

    def prepare(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]: ...

    def tools(self, ctx: Any) -> list[Any]: ...

    def freeze(self, work_dir: Path, spec: dict[str, Any]) -> dict[str, Any]: ...

    def judge(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> JudgeResult: ...

    def view(self, artifacts: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]: ...


class PackRegistry:
    """In-memory registry of loaded direction packs with fault isolation."""

    def __init__(self) -> None:
        self._packs: dict[str, DirectionPack] = {}
        self._disabled: dict[str, str] = {}

    def register(self, pack: DirectionPack) -> None:
        pid = str(pack.id).strip().lower()
        if not pid:
            raise ValueError("方向包 id 不能为空")
        self._packs[pid] = pack
        self._disabled.pop(pid, None)

    def disable(self, pack_id: str, reason: str) -> None:
        pid = str(pack_id).strip().lower()
        self._packs.pop(pid, None)
        self._disabled[pid] = reason

    def get(self, pack_id: str) -> DirectionPack | None:
        return self._packs.get(str(pack_id).strip().lower())

    def available_ids(self) -> list[str]:
        return sorted(self._packs)

    def disabled_reasons(self) -> dict[str, str]:
        return dict(self._disabled)

    def judge(self, pack_id: str, artifacts: dict[str, Any], spec: dict[str, Any]) -> JudgeResult:
        pack = self.get(pack_id)
        if pack is None:
            reason = self._disabled.get(str(pack_id).strip().lower()) or "pack_not_loaded"
            return JudgeResult(verdict="undetermined", reasons=(reason,))
        res = pack.judge(artifacts, spec)
        if not isinstance(res, JudgeResult):
            raise TypeError(f"方向包 {pack_id!r} 的 judge() 必须返回 JudgeResult，实际为 {type(res).__name__}")
        return res


def discover_direction_manifests(*, refresh: bool = False) -> dict[str, dict[str, Any]]:
    """Fault-isolated discovery delegating to ``directions.load_all(strict=False)``."""
    import directions

    dirs = directions.load_all(refresh=refresh, strict=False)
    return {
        did: {
            "id": d.id,
            "name": d.name,
            "available": bool(d.available),
            "unavailable_reason": d.unavailable_reason,
            "status": d.status,
            "limits": dict(d.limits),
            "renderers": list(d.renderers),
        }
        for did, d in dirs.items()
    }
