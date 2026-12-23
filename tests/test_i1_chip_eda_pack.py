"""Tests for I1: gk.packs.chip_eda open-source DirectionPack skeleton."""

from __future__ import annotations

from gk.bus.packs import DirectionPack, PackRegistry
from gk.packs.chip_eda.pack import ChipEdaPack
from gk.packs.embedded.pack import EmbeddedPack
from gk.packs.plc.pack import PlcPack


def test_chip_eda_pack_satisfies_protocol_and_freezes_rtl(tmp_path):
    pack = ChipEdaPack()
    assert isinstance(pack, DirectionPack)
    prep = pack.prepare(tmp_path, {"top_module": "alu"})
    assert prep["top_module"] == "alu"

    # Empty workspace -> undetermined
    empty = pack.freeze(tmp_path, {"top_module": "alu"})
    assert empty["bundle_sha256"] == ""
    assert pack.judge(empty, {}).verdict == "undetermined"

    (tmp_path / "alu.v").write_text("module alu(input a, output y); assign y = a; endmodule\n", encoding="utf-8")
    art = pack.freeze(tmp_path, {"top_module": "alu"})
    assert art["bundle_sha256"]
    assert len(art["rtl_files"]) == 1

    # Missing toolchain -> undetermined
    assert pack.judge(art, {}).verdict == "undetermined"

    # Model-written testbench is never trusted
    res_model = pack.judge({**art, "toolchain_ran": True, "tb_source": "model", "lint_ok": True, "sim_ok": True}, {})
    assert res_model.verdict == "undetermined"
    assert "untrusted_testbench_source" in res_model.reasons

    # Independent testbench pass / fail
    res_pass = pack.judge(
        {**art, "toolchain_ran": True, "tb_source": "independent", "lint_ok": True, "sim_ok": True, "synth_ok": True},
        {},
    )
    assert res_pass.verdict == "pass"

    res_fail = pack.judge(
        {**art, "toolchain_ran": True, "tb_source": "independent", "lint_ok": True, "sim_ok": False},
        {},
    )
    assert res_fail.verdict == "fail"
    assert "independent_sim_failed" in res_fail.reasons


def test_chip_eda_coexists_with_plc_and_embedded_packs():
    reg = PackRegistry()
    reg.register(PlcPack())
    reg.register(EmbeddedPack())
    reg.register(ChipEdaPack())
    assert reg.available_ids() == ["chip_eda", "embedded", "plc"]

    reg.disable("chip_eda", "optional_pack_removed")
    assert reg.available_ids() == ["embedded", "plc"]
