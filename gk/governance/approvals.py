"""Pure approval binding & view-hash verification (Layer 1: governance).

Ensures "what you see is what you approve" (D2): an approver submits the
SHA-256 of the displayed content/parameters, and execution verifies the exact
same hash before proceeding.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def approval_view_hash(record: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 over the immutable approval fields shown to the approver."""
    view = {
        "id": str(record.get("id") or ""),
        "tenant_id": str(record.get("tenant_id") or ""),
        "action": str(record.get("action") or ""),
        "file_sha256": str(record.get("file_sha256") or ""),
        "probe_serial": str(record.get("probe_serial") or ""),
        "load_addr": str(record.get("load_addr") or ""),
        "expected_chip": str(record.get("expected_chip") or ""),
        "payload_redacted": str(record.get("payload_redacted") or ""),
    }
    canon = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def verify_approval_binding(
    record: dict[str, Any],
    *,
    expected_sha256: str | None = None,
    expected_view_sha256: str | None = None,
) -> None:
    """Raise PermissionError when the approver's hash does not match the ticket."""
    if expected_sha256 is not None:
        want = str(expected_sha256).strip().lower()
        actual = str(record.get("file_sha256") or "").strip().lower()
        if not want or want != actual:
            raise PermissionError(
                f"审批参数哈希不匹配（页面显示={want[:16]}…，实际单据={actual[:16]}…），已拒绝批准。"
            )
    if expected_view_sha256 is not None:
        want_v = str(expected_view_sha256).strip().lower()
        actual_v = approval_view_hash(record).lower()
        if not want_v or want_v != actual_v:
            raise PermissionError(
                f"审批视图哈希不匹配（页面显示={want_v[:16]}…，实际单据={actual_v[:16]}…），已拒绝批准。"
            )
