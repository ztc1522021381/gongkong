"""Tests for gk.packs.chip_eda.runner using fake toolchains (no shell/hardware required)."""

from __future__ import annotations

from types import SimpleNamespace

from gk.packs.chip_eda.pack import ChipEdaPack
from gk.packs.chip_eda.runner import run_chip_eda_check


def test_missing_verilator_yields_undetermined(tmp_path):
    (tmp_path / "alu.v").write_text("module alu(input a, output y); assign y = a; endmodule\n", encoding="utf-8")
    art = run_chip_eda_check(tmp_path, top_module="alu", which=lambda _name: None)
    assert art["toolchain_ran"] is False
    assert "verilator" in art["missing_tools"]
    res = ChipEdaPack().judge(art, {"top_module": "alu"})
    assert res.verdict == "undetermined"


def test_lint_failure_yields_fail_with_independent_tb(tmp_path):
    (tmp_path / "alu.v").write_text("module alu(input a, output y); bad syntax endmodule\n", encoding="utf-8")
    tb = tmp_path / "tb_alu.cpp"
    tb.write_text("// independent tb\n", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_exec(cmd, **_kwargs):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=1, stdout="", stderr="syntax error", timed_out=False)

    art = run_chip_eda_check(
        tmp_path,
        top_module="alu",
        independent_tb=tb,
        which=lambda name: f"/usr/bin/{name}" if name == "verilator" else None,
        exec_fn=fake_exec,
    )
    assert calls and "--lint-only" in calls[0]
    assert art["toolchain_ran"] is True
    assert art["lint_ok"] is False
    res = ChipEdaPack().judge(art, {"top_module": "alu"})
    assert res.verdict == "fail"
    assert "verilator_lint_failed" in res.reasons


def test_no_independent_tb_never_passes(tmp_path):
    (tmp_path / "alu.v").write_text("module alu(input a, output y); assign y = a; endmodule\n", encoding="utf-8")

    def fake_exec(cmd, **_kwargs):
        return SimpleNamespace(returncode=0, stdout="", stderr="", timed_out=False)

    art = run_chip_eda_check(
        tmp_path,
        top_module="alu",
        which=lambda name: f"/usr/bin/{name}",
        exec_fn=fake_exec,
    )
    assert art["lint_ok"] is True
    assert art["synth_ran"] is True
    assert art["synth_ok"] is True
    res = ChipEdaPack().judge(art, {"top_module": "alu"})
    assert res.verdict == "undetermined"
    assert "untrusted_testbench_source" in res.reasons
