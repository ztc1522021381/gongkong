"""Tests for F2/F3: PLC & Embedded DirectionPack adapters and pack isolation."""

from __future__ import annotations

from gk.bus.packs import DirectionPack, PackRegistry
from gk.packs.embedded.pack import EmbeddedPack
from gk.packs.plc.pack import PlcPack


def test_plc_pack_contract_and_freeze(tmp_path):
    pack = PlcPack()
    assert isinstance(pack, DirectionPack)
    prep = pack.prepare(tmp_path, {"points": [{"name": "Start"}]})
    assert prep["points_count"] == 1

    # No agent.st -> undetermined
    art_empty = pack.freeze(tmp_path, {"points": []})
    assert art_empty["source_sha256"] == ""
    assert pack.judge(art_empty, {}).verdict == "undetermined"

    (tmp_path / "agent.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    art = pack.freeze(tmp_path, {"points": []})
    assert art["source_sha256"]
    assert pack.judge({**art, "verdict": "pass", "reasons": ["ok"]}, {}).verdict == "pass"


def test_embedded_pack_contract_and_freeze(tmp_path):
    pack = EmbeddedPack()
    assert isinstance(pack, DirectionPack)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")

    art = pack.freeze(tmp_path, {})
    assert art["bundle_sha256"]
    assert len(art["bundle_files"]) == 1
    assert pack.judge({**art, "verdict": "fail", "reasons": ["test_failed"]}, {}).verdict == "fail"


def test_packs_can_be_disabled_independently():
    reg = PackRegistry()
    reg.register(PlcPack())
    reg.register(EmbeddedPack())
    assert reg.available_ids() == ["embedded", "plc"]

    reg.disable("embedded", "disabled_for_test")
    assert reg.available_ids() == ["plc"]
    assert reg.judge("embedded", {}, {}).verdict == "undetermined"
