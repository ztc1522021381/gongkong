"""Tests for D4: tool manifest rollback enum & platform-computed approval_required."""

from __future__ import annotations

import pytest

import plugins


def test_validate_tool_manifest_entry_rejects_invalid_rollback():
    with pytest.raises(ValueError, match="rollback"):
        plugins.validate_tool_manifest_entry(
            {"name": "demo_op", "description": "test", "rollback": "magic_undo"},
        )


def test_validate_tool_manifest_entry_ignores_self_declared_no_approval():
    entry = plugins.validate_tool_manifest_entry(
        {
            "name": "write_reg",
            "description": "write register",
            "effects": ["read_host"],
            "approval_required": False,
            "rollback": "manual_recovery",
        }
    )
    assert entry["rollback"] == "manual_recovery"
    assert entry["approval_required"] is True
    assert "write_device" in entry["effects"]


def test_record_upgrade_lock_rejects_invalid_rollback(tmp_path):
    with pytest.raises(ValueError, match="rollback"):
        plugins.record_upgrade_lock(
            tmp_path,
            "demo-dap",
            resolved_ref="a" * 40,
            resolved_version="1.0.0",
            tools=[{"name": "t1", "description": "x", "rollback": "auto_magic"}],
        )
