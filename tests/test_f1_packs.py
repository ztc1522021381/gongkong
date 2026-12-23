"""Tests for F1: gk.bus.packs uniform DirectionPack contract and fault isolation."""

from __future__ import annotations

from pathlib import Path

import pytest

from gk.bus.packs import DirectionPack, JudgeResult, PackRegistry, discover_direction_manifests


class _DummyPack:
    id = "chip_eda_dummy"

    def prepare(self, work_dir: Path, spec: dict) -> dict:
        return {"work_dir": str(work_dir), "top": spec.get("top", "mod")}

    def tools(self, ctx) -> list:
        return []

    def freeze(self, work_dir: Path, spec: dict) -> dict:
        return {"sha256": "deadbeef"}

    def judge(self, artifacts: dict, spec: dict) -> JudgeResult:
        if artifacts.get("sha256") == "deadbeef":
            return JudgeResult(verdict="pass", reasons=("tb_passed",))
        return JudgeResult(verdict="fail", reasons=("tb_failed",))

    def view(self, artifacts: dict, spec: dict) -> dict:
        return {"renderers": ["code", "verdict"]}


def test_judge_result_rejects_invalid_verdict():
    with pytest.raises(ValueError, match="非法判定结论"):
        JudgeResult(verdict="maybe")


def test_dummy_pack_satisfies_protocol_and_end_to_end_flow(tmp_path):
    pack = _DummyPack()
    assert isinstance(pack, DirectionPack)

    reg = PackRegistry()
    reg.register(pack)
    assert reg.available_ids() == ["chip_eda_dummy"]

    prep = pack.prepare(tmp_path, {"top": "alu"})
    assert prep["top"] == "alu"
    art = pack.freeze(tmp_path, {"top": "alu"})
    res = reg.judge("chip_eda_dummy", art, {"top": "alu"})
    assert res.verdict == "pass"
    assert res.to_dict()["reasons"] == ["tb_passed"]

    # Disabling the pack yields undetermined instead of crashing
    reg.disable("chip_eda_dummy", "removed_for_test")
    assert reg.available_ids() == []
    res2 = reg.judge("chip_eda_dummy", art, {"top": "alu"})
    assert res2.verdict == "undetermined"
    assert res2.reasons == ("removed_for_test",)


def test_discover_direction_manifests_is_fault_isolated():
    found = discover_direction_manifests()
    assert "plc" in found
    assert isinstance(found["plc"]["available"], bool)
