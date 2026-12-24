"""Tests for gk.kernel.runtime shim and compatibility."""

from __future__ import annotations


def test_runtime_shim_identity():
    import gk.kernel.runtime as kr
    import runtime

    assert runtime is kr
    env = kr.minimal_env({"API_KEY": "secret", "LANG": "C.UTF-8"})
    assert "API_KEY" not in env
    assert env.get("LANG") == "C.UTF-8"
