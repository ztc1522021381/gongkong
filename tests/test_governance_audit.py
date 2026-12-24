"""Tests for gk.governance.audit hash-chain append and tamper detection."""

from __future__ import annotations

import sqlite3

from gk.governance import audit


def test_audit_chain_append_and_detect_tampering():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute(
        "CREATE TABLE audit (id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT, user_id TEXT,"
        " direction TEXT, action TEXT, target TEXT, detail TEXT, created_at REAL, prev_hash TEXT, row_hash TEXT)"
    )
    c.execute(
        "CREATE TABLE audit_anchors (id INTEGER PRIMARY KEY, end_audit_id INTEGER, end_row_hash TEXT,"
        " row_count INTEGER, archive_file TEXT, archive_sha256 TEXT, prev_anchor_hash TEXT, anchor_hash TEXT)"
    )
    h1 = audit.append_audit_in_tx(c, tenant_id="t1", user_id="alice", action="login", now=100.0)
    h2 = audit.append_audit_in_tx(c, tenant_id="t1", user_id="alice", action="run", target="q1", now=101.0)
    assert h1 != h2

    rows = c.execute("SELECT * FROM audit ORDER BY id ASC").fetchall()
    ok, n, err = audit.verify_chain_rows([], rows)
    assert (ok, n, err) == (True, 2, "")

    # Tamper with detail on row 1 -> must fail verification
    c.execute("UPDATE audit SET detail='tampered' WHERE id=1")
    bad_rows = c.execute("SELECT * FROM audit ORDER BY id ASC").fetchall()
    ok2, _n2, err2 = audit.verify_chain_rows([], bad_rows)
    assert ok2 is False
    assert "mismatch" in err2
