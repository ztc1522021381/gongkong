"""全链路自检：需要 bin/plc.exe（Git LFS）和 llvmlite，没有就跳过。

CI 里跑不到这一项；本地装好引擎后 `python -m pytest tests -q` 会把它跑起来。
"""
from pathlib import Path

import pytest

import selftest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(not (ROOT / "bin" / "plc.exe").exists(), reason="需要 bin/plc.exe（Git LFS）")


def test_selftest_all_green():
    results = selftest.run_checks()
    bad = selftest.failed(results)
    assert not bad, [(r["name"], r["detail"]) for r in bad]


def test_selftest_has_real_boundary_checks():
    names = [r["name"] for r in selftest.run_checks()]
    assert "越界读取被拦" in names
    assert "候选版只落在项目内" in names
    assert "独立判定接线" in names
