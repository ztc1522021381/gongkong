"""Tests for the 5 open-source Verilog sample modules in gk/packs/chip_eda/samples/."""

from __future__ import annotations

import json
from pathlib import Path

from gk.packs.chip_eda.pack import ChipEdaPack

SAMPLES_DIR = Path(__file__).resolve().parent.parent / "gk" / "packs" / "chip_eda" / "samples"


def test_chip_eda_samples_manifest_and_freeze():
    manifest = json.loads((SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
    samples = manifest["samples"]
    assert len(samples) == 5

    pack = ChipEdaPack()
    for item in samples:
        vfile = SAMPLES_DIR / item["file"]
        assert vfile.is_file(), f"missing sample file: {vfile}"
        src = vfile.read_text(encoding="utf-8")
        assert f"module {item['top_module']}" in src
        assert "endmodule" in src
        if "tb" in item:
            tb_file = SAMPLES_DIR / item["tb"]
            assert tb_file.is_file(), f"missing testbench file: {tb_file}"
            assert "assert(" in tb_file.read_text(encoding="utf-8")

    art = pack.freeze(SAMPLES_DIR, {"top_module": "counter"})
    assert art["bundle_sha256"]
    assert len(art["rtl_files"]) == 5
    # Without Verilator/Yosys run, judge strictly returns undetermined
    assert pack.judge(art, {"top_module": "counter"}).verdict == "undetermined"
