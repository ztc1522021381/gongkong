"""真机烧录服务端一次性审批单与探针并发锁。

设计原则：
  - 模型不得通过任何工具参数自行完成「二次确认」（旧 confirm_flash 布尔参数已移除）。
  - 每次烧录请求必须绑定：(tenant_id, action, resolved_path, file_sha256, probe_serial, load_addr)。
  - 审批单默认 pending，只能由管理员在服务端界面/接口明确批准（一次性、限时、绑定固件哈希）。
  - 执行前原子消费审批单、复核文件 SHA-256 未变更，并持有探针互斥锁防止并发烧录。
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from pathlib import Path
from typing import Any

APPROVAL_TTL_S = 300.0  # 审批单 5 分钟有效

_LOCK = threading.Lock()
_APPROVALS: dict[str, dict[str, Any]] = {}
_PROBE_LOCKS: dict[str, threading.Lock] = {}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_lock(probe_serial: str | None) -> threading.Lock:
    key = (probe_serial or "default-swd").strip().lower() or "default-swd"
    with _LOCK:
        lk = _PROBE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _PROBE_LOCKS[key] = lk
        return lk


def _gc_locked(now: float) -> None:
    stale = [tid for tid, rec in _APPROVALS.items() if rec["expires_at"] <= now and rec["status"] == "pending"]
    for tid in stale:
        rec = _APPROVALS[tid]
        rec["status"] = "expired"


def _match_approved_locked(
    *,
    tenant_id: str,
    action: str,
    resolved_path: str,
    digest: str,
    probe_serial: str,
    load_addr: str,
    now: float,
) -> dict[str, Any] | None:
    for rec in _APPROVALS.values():
        if rec["status"] != "approved":
            continue
        if rec["expires_at"] <= now:
            rec["status"] = "expired"
            continue
        if (
            rec["tenant_id"] == tenant_id
            and rec["action"] == action
            and rec["path"] == resolved_path
            and rec["file_sha256"] == digest
            and rec["probe_serial"] == probe_serial
            and rec["load_addr"] == load_addr
        ):
            rec["status"] = "consumed"
            rec["consumed_at"] = now
            return dict(rec)
    return None


def consume_or_request(
    *,
    tenant_id: str,
    action: str,
    target_path: Path,
    probe_serial: str = "",
    load_addr: str = "",
) -> tuple[bool, dict[str, Any]]:
    """检查是否已有匹配的人工审批单；有则原子消费并返回 (True, rec)，否则创建 pending 审批单。"""
    resolved = str(Path(target_path).resolve())
    digest = file_sha256(target_path)
    ps = (probe_serial or "").strip()
    la = (load_addr or "").strip()
    now = time.time()

    with _LOCK:
        _gc_locked(now)
        hit = _match_approved_locked(
            tenant_id=tenant_id,
            action=action,
            resolved_path=resolved,
            digest=digest,
            probe_serial=ps,
            load_addr=la,
            now=now,
        )
        if hit is not None:
            return True, hit

        # 避免同一请求重复堆叠 pending 单
        for rec in _APPROVALS.values():
            if (
                rec["status"] == "pending"
                and rec["expires_at"] > now
                and rec["tenant_id"] == tenant_id
                and rec["action"] == action
                and rec["path"] == resolved
                and rec["file_sha256"] == digest
                and rec["probe_serial"] == ps
                and rec["load_addr"] == la
            ):
                return False, dict(rec)

        tid = f"flash-{secrets.token_hex(6)}"
        rec = {
            "id": tid,
            "tenant_id": tenant_id,
            "action": action,
            "path": resolved,
            "file_sha256": digest,
            "probe_serial": ps,
            "load_addr": la,
            "status": "pending",
            "created_at": now,
            "expires_at": now + APPROVAL_TTL_S,
            "decided_by": None,
            "decided_at": None,
            "consumed_at": None,
        }
        _APPROVALS[tid] = rec
        return False, dict(rec)


def list_approvals(tenant_id: str, *, include_closed: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    with _LOCK:
        _gc_locked(now)
        rows = [
            dict(r)
            for r in _APPROVALS.values()
            if r["tenant_id"] == tenant_id and (include_closed or r["status"] in ("pending", "approved"))
        ]
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows


def approve(approval_id: str, *, tenant_id: str, user_id: str) -> dict[str, Any]:
    now = time.time()
    with _LOCK:
        _gc_locked(now)
        rec = _APPROVALS.get(approval_id)
        if rec is None or rec["tenant_id"] != tenant_id:
            raise FileNotFoundError(f"审批单不存在：{approval_id}")
        if rec["status"] != "pending":
            raise ValueError(f"审批单状态不可批准：{rec['status']}")
        if rec["expires_at"] <= now:
            rec["status"] = "expired"
            raise ValueError("审批单已过期，请重新发起烧录请求")
        # 批准前复核固件哈希是否被篡改
        p = Path(rec["path"])
        if not p.is_file():
            rec["status"] = "denied"
            raise FileNotFoundError(f"待烧录文件不存在：{p}")
        cur_sha = file_sha256(p)
        if cur_sha != rec["file_sha256"]:
            rec["status"] = "denied"
            raise PermissionError("固件文件在申请后发生变更（SHA-256 不匹配），已拒绝该审批单")
        rec["status"] = "approved"
        rec["decided_by"] = user_id
        rec["decided_at"] = now
        return dict(rec)


def deny(approval_id: str, *, tenant_id: str, user_id: str) -> dict[str, Any]:
    now = time.time()
    with _LOCK:
        rec = _APPROVALS.get(approval_id)
        if rec is None or rec["tenant_id"] != tenant_id:
            raise FileNotFoundError(f"审批单不存在：{approval_id}")
        if rec["status"] not in ("pending", "approved"):
            raise ValueError(f"审批单状态不可拒绝：{rec['status']}")
        rec["status"] = "denied"
        rec["decided_by"] = user_id
        rec["decided_at"] = now
        return dict(rec)


def clear_all() -> None:
    """仅供单元测试清理状态。"""
    with _LOCK:
        _APPROVALS.clear()
        _PROBE_LOCKS.clear()
