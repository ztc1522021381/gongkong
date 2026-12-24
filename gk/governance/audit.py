"""Tamper-evident SHA-256 audit hash-chain primitives (Layer 1: governance).

Pure governance helpers with zero dependency on ``webapp/``. Callers own the
SQLite connection, cross-process file lock, and transaction boundaries.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any


def audit_hash(
    prev_hash: str,
    tenant_id: str,
    user_id: str,
    direction: str,
    action: str,
    target: str,
    detail: str,
    created_at: float,
) -> str:
    payload = f"{prev_hash}|{tenant_id}|{user_id}|{direction}|{action}|{target}|{detail}|{created_at:.6f}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def append_audit_in_tx(
    c: sqlite3.Connection,
    *,
    tenant_id: str,
    user_id: str,
    action: str,
    target: str = "",
    detail: str = "",
    direction: str = "",
    now: float | None = None,
) -> str:
    """Append a hash-chained audit row inside the caller's active SQLite transaction."""
    ts = time.time() if now is None else float(now)
    det = (detail or "")[:2000]
    tgt = (target or "")[:200]
    last = c.execute("SELECT row_hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    if last is not None and last["row_hash"]:
        prev_hash = str(last["row_hash"])
    else:
        last_anchor = c.execute("SELECT end_row_hash FROM audit_anchors ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = str(last_anchor["end_row_hash"] or "") if last_anchor else ""
    row_hash = audit_hash(prev_hash, tenant_id, user_id, direction, action, tgt, det, ts)
    c.execute(
        "INSERT INTO audit(tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (tenant_id, user_id, direction, action, tgt, det, ts, prev_hash, row_hash),
    )
    return row_hash


def verify_chain_rows(
    anchors: Iterable[Mapping[str, Any]],
    rows: Iterable[Mapping[str, Any]],
) -> tuple[bool, int, str]:
    """Verify ``audit_anchors`` and ``audit`` rows without mutating the database."""
    prev_anchor = ""
    chain_start = ""
    for a in anchors:
        if str(a["prev_anchor_hash"] or "") != prev_anchor:
            return False, 0, f"audit_anchor id={a['id']} prev_anchor_hash mismatch"
        expect_ah = hashlib.sha256(
            f"{prev_anchor}|{a['end_audit_id']}|{a['end_row_hash']}|{a['archive_sha256']}|{a['row_count']}".encode()
        ).hexdigest()
        if str(a["anchor_hash"] or "") != expect_ah:
            return False, 0, f"audit_anchor id={a['id']} anchor_hash mismatch"
        arch_p = Path(str(a["archive_file"]))
        if arch_p.is_file():
            h = hashlib.sha256()
            with arch_p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != str(a["archive_sha256"]):
                return False, 0, f"audit_archive file tampered: {arch_p.name}"
        prev_anchor = str(a["anchor_hash"])
        chain_start = str(a["end_row_hash"] or "")

    prev = chain_start
    checked = 0
    for r in rows:
        rh = str(r["row_hash"] or "")
        if not rh:
            # Skip pre-migration legacy rows that predate hash chaining.
            continue
        if str(r["prev_hash"] or "") != prev:
            return False, checked, f"audit id={r['id']} prev_hash mismatch"
        expect = audit_hash(
            prev,
            str(r["tenant_id"]),
            str(r["user_id"]),
            str(r["direction"] or ""),
            str(r["action"]),
            str(r["target"] or ""),
            str(r["detail"] or ""),
            float(r["created_at"]),
        )
        if rh != expect:
            return False, checked, f"audit id={r['id']} row_hash mismatch"
        prev = rh
        checked += 1
    return True, checked, ""
