"""Tests for A4: tools/check_layers.py."""

from __future__ import annotations

import importlib.util
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_layers", ROOT / "tools" / "check_layers.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_repo_passes_layer_check():
    cl = _load_checker()
    errs = cl.check(ROOT)
    assert errs == [], f"unexpected layer violations: {errs}"


def test_allowlist_has_no_webapp_or_web_targets():
    cl = _load_checker()
    for (_src, dst), reason in cl.ALLOWLIST.items():
        assert not dst.startswith("webapp/"), f"allowlist forbids webapp target: {dst} ({reason})"
        assert dst != "web.py", f"allowlist forbids web.py target ({reason})"


def test_catches_upward_import_inside_function():
    cl = _load_checker()
    errs = cl.check(ROOT, extra_edges={"runtime.py": {"webapp/identity.py"}})
    assert any("upward import: runtime.py (L0) -> webapp/identity.py (L5)" in e for e in errs), errs


def test_catches_cross_pack_import():
    cl = _load_checker()
    errs = cl.check(ROOT, extra_edges={"points.py": {"directions/embedded/tools.py"}})
    assert any("cross-pack import: points.py (plc) -> directions/embedded/tools.py (embedded)" in e for e in errs), errs
