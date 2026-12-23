"""Tests for D2: gk.governance.approvals hash binding & approve() check."""

from __future__ import annotations

import pytest


def test_approval_view_hash_changes_on_any_param_change():
    from gk.governance.approvals import approval_view_hash, verify_approval_binding

    base = {
        "id": "act-1",
        "tenant_id": "t1",
        "action": "mcp:demo:write",
        "file_sha256": "abc123",
        "probe_serial": "",
        "load_addr": "",
        "expected_chip": "",
        "payload_redacted": '{"addr":1}',
    }
    h1 = approval_view_hash(base)
    verify_approval_binding(base, expected_sha256="abc123", expected_view_sha256=h1)

    changed = dict(base, payload_redacted='{"addr":2}')
    assert approval_view_hash(changed) != h1

    with pytest.raises(PermissionError, match="哈希不匹配"):
        verify_approval_binding(changed, expected_view_sha256=h1)

    with pytest.raises(PermissionError, match="哈希不匹配"):
        verify_approval_binding(base, expected_sha256="deadbeef")


def test_flash_approvals_approve_rejects_mismatched_expected_sha(tmp_path, monkeypatch):
    from webapp import flash_approvals, identity

    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    monkeypatch.setattr(identity, "_INIT_DONE_FOR", None)
    identity.init_db()
    flash_approvals.clear_all()

    ok, ticket = flash_approvals.consume_or_request_action(
        tenant_id="default",
        action="mcp:demo:write",
        payload_desc="demo.write",
        payload_obj={"addr": 1, "token": "secret-val"},
        requested_by="alice",
    )
    assert ok is False
    assert "secret-val" not in ticket.get("payload_redacted", "")

    with pytest.raises(PermissionError, match="哈希不匹配"):
        flash_approvals.approve(
            ticket["id"],
            tenant_id="default",
            user_id="admin",
            expected_sha256="0" * 64,
        )

    approved = flash_approvals.approve(
        ticket["id"],
        tenant_id="default",
        user_id="admin",
        expected_sha256=ticket["file_sha256"],
    )
    assert approved["status"] == "approved"
