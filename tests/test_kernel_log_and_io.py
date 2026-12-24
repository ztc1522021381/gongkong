"""Tests for gk.kernel.log and gk.kernel.io plus backward-compat shims."""

from __future__ import annotations

import json

import pytest


def test_log_shim_and_redaction():
    import gk.kernel.log as klog
    import webapp.log as wlog

    assert wlog is klog
    line = klog.format_event("login", api_key="sk-secret", prompt="do stuff", user="alice")
    data = json.loads(line)
    assert data["event"] == "login"
    assert data["user"] == "alice"
    assert "sk-secret" not in line
    assert "do stuff" not in line
    assert data["api_key"]["redacted"] is True
    assert data["prompt"]["redacted"] is True


def test_io_shim_atomic_write_and_bool(tmp_path):
    import gk.kernel.io as kio
    import io_util

    assert io_util is kio
    out = kio.atomic_write_json(tmp_path / "a.json", {"ok": True})
    assert json.loads(out.read_text(encoding="utf-8")) == {"ok": True}
    assert kio.as_bool("false") is False
    assert kio.as_bool("true") is True
    with pytest.raises(ValueError, match="布尔值"):
        kio.as_bool("maybe")
