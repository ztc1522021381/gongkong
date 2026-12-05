"""全链路自检：需要真实 bin/plc.exe（Git LFS 对象）和 llvmlite。

跳过条件用 compiler_probe.compiler_status() 判定，而不是 `Path.exists()` ——
LFS 指针文件也 exists()，以前因此把指针当成真编译器，测试跑起来 Permission denied，
而 CI 注释还写「plc.exe 相关用例自动跳过」。现在指针、缺失、过小都真的跳过，
并把原因写进 skip reason。
"""
from pathlib import Path

import pytest

import compiler_probe
import selftest

ROOT = Path(__file__).resolve().parent.parent
_status = compiler_probe.compiler_status(ROOT / "bin" / "plc.exe")

pytestmark = pytest.mark.skipif(
    not _status["ok"],
    reason=f"需要真实 bin/plc.exe：{_status['reason']}"
           + (f"（LFS 指针 oid={_status.get('pointer_oid')}）" if _status.get("pointer") else ""),
)


def test_compiler_is_real_file():
    """编译器必须是真实文件，不是 LFS 指针 / 过小文件。"""
    st = compiler_probe.compiler_status(ROOT / "bin" / "plc.exe")
    assert st["ok"], st
    assert st["pointer"] is False
    assert st["sha256"] and len(st["sha256"]) == 64


def test_selftest_all_green():
    results = selftest.run_checks()
    bad = selftest.failed(results)
    assert not bad, [(r["name"], r["detail"]) for r in bad]


def test_selftest_has_real_boundary_checks():
    names = [r["name"] for r in selftest.run_checks()]
    assert "越界读取被拦" in names
    assert "候选版只落在项目内" in names
    assert "独立判定接线" in names
