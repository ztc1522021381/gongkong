"""Tests for A3: runtime does not import policy; points does not import registry."""

from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_importing_runtime_does_not_import_policy():
    code = f"import sys; sys.path.insert(0, {str(ROOT)!r}); import runtime; assert 'policy' not in sys.modules"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr


def test_policy_reexports_runtime_env_lists():
    import policy
    import runtime

    assert policy.SAFE_CHILD_ENV_KEYS is runtime.SAFE_CHILD_ENV_KEYS
    assert policy.BLOCKED_CHILD_ENV_KEYS is runtime.BLOCKED_CHILD_ENV_KEYS
    assert policy.ALLOWED_EXTRA_ENV_KEYS is runtime.ALLOWED_EXTRA_ENV_KEYS
    assert policy.ALLOWED_EXTRA_ENV_PREFIXES is runtime.ALLOWED_EXTRA_ENV_PREFIXES


def test_points_has_no_registry_import():
    src = (ROOT / "points.py").read_text(encoding="utf-8")
    assert "import registry" not in src
    assert "from registry" not in src
