"""真机烧录 / 高危设备操作服务端审批单（SQLite 持久化 + 私有只读快照 + 职责分离 + 探针锁）。

设计不变量：
  1. 模型无权通过任何工具参数自确认（confirm_flash 已彻底移除）。
  2. 每次烧录请求必须先将确切固件（.elf/.hex/.bin/.axf，拒绝 .uvprojx）复制到服务端私有只读快照目录，
     对**快照文件**计算 SHA-256，审批与 CLI 执行**只读快照**，彻底根除 N2（绑错对象）与 N4（TOCTOU 竞态）。
  3. 探针序列号强制通过 policy.PROBE_SERIAL_RE，拒绝任何空白与命令行选项注入（N1）。
  4. 审批单持久化在 platform.db（重启不丢），绑定 tenant_id / requested_by / run_id / action /
     snapshot_path / file_sha256 / probe_serial / load_addr / expected_chip_id（N10）。
  5. DSH_AUTH=required 模式下强制职责分离（approved_by != requested_by）。
  6. 全流程 5 个节点写入审计表：flash_request / flash_approve / flash_deny / flash_consume / flash_result。
"""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import stat
import threading
import time
from pathlib import Path
from typing import Any

import policy

from . import identity as I

APPROVAL_TTL_S = 300.0
CLOSED_SNAPSHOT_TTL_S = 3600.0
SNAPSHOT_ROOT = Path(__file__).resolve().parent.parent / "out" / "flash_snapshots"

_MEM_LOCK = threading.Lock()
_PROBE_LOCKS: dict[str, threading.Lock] = {}


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_probe_serial(probe_serial: str | None) -> str:
    ps = (probe_serial or "").strip()
    if not ps:
        return ""
    if not policy.PROBE_SERIAL_RE.fullmatch(ps):
        raise PermissionError(f"非法的探针序列号：{ps!r}（仅允许字母/数字/下划线/短横线，禁止空格与选项前缀 '-'）")
    return ps


class _CrossProcessProbeLock:
    """结合进程内线程锁与跨进程文件锁的探针互斥锁（A-6）。"""

    def __init__(self, key: str, lock_path: Path):
        self._key = key
        self._lock_path = lock_path
        with _MEM_LOCK:
            tlk = _PROBE_LOCKS.get(key)
            if tlk is None:
                tlk = threading.Lock()
                _PROBE_LOCKS[key] = tlk
        self._tlock = tlk
        self._fh = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        got_t = self._tlock.acquire(blocking=blocking, timeout=timeout if blocking else -1)
        if not got_t:
            return False
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = self._lock_path.open("a+b")
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                if blocking:
                    deadline = time.monotonic() + (timeout if timeout and timeout > 0 else 30.0)
                    while True:
                        try:
                            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                            break
                        except OSError:
                            if time.monotonic() >= deadline:
                                fh.close()
                                self._tlock.release()
                                return False
                            time.sleep(0.02)
                else:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError:
                        fh.close()
                        self._tlock.release()
                        return False
            else:
                import fcntl

                flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    fcntl.flock(fh.fileno(), flags)
                except BlockingIOError:
                    fh.close()
                    self._tlock.release()
                    return False
            self._fh = fh
            return True
        except Exception:
            self._tlock.release()
            raise

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                fh.close()
        if self._tlock.locked():
            self._tlock.release()

    def __enter__(self):
        if not self.acquire(blocking=True):
            raise TimeoutError(f"无法获取探针跨进程锁：{self._key}")
        return self

    def __exit__(self, *exc):
        self.release()


def probe_lock(probe_serial: str | None, tenant_id: str = "default") -> _CrossProcessProbeLock:
    """统一探针跨进程互斥锁（A-6 + 阶段 4.3）：探针是全机共享物理设备，锁文件只按序列号命名（不再按租户拆分）。"""
    ps = (probe_serial or "").strip().lower()
    key = ps if ps else "__global_swd__"
    safe_key = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in key)
    lock_path = SNAPSHOT_ROOT / f".probe-{safe_key}.lock"
    return _CrossProcessProbeLock(f"__global__:{key}", lock_path)


def _ensure_table() -> None:
    I.init_db()
    with I._LOCK, I._db() as c:
        c.execute("""
        CREATE TABLE IF NOT EXISTS flash_approvals (
            id              TEXT PRIMARY KEY,
            tenant_id       TEXT NOT NULL,
            action          TEXT NOT NULL,
            source_path     TEXT NOT NULL,
            snapshot_path   TEXT NOT NULL,
            file_sha256     TEXT NOT NULL,
            probe_serial    TEXT NOT NULL DEFAULT '',
            load_addr       TEXT NOT NULL DEFAULT '',
            expected_chip   TEXT NOT NULL DEFAULT '',
            requested_by    TEXT NOT NULL DEFAULT '',
            run_id          TEXT NOT NULL DEFAULT '',
            status          TEXT NOT NULL,
            created_at      REAL NOT NULL,
            expires_at      REAL NOT NULL,
            decided_by      TEXT,
            decided_at      REAL,
            consumed_at     REAL,
            result_note     TEXT,
            payload_redacted TEXT NOT NULL DEFAULT ''
        )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_flash_appr_tenant ON flash_approvals(tenant_id, created_at DESC)")


def _remove_readonly_tree(path: Path) -> None:
    """删除包含只读快照文件的目录（Windows 上先清除只读位；兼容 Python 3.11/3.12+）。"""
    import sys

    def _clear_and_retry(func, target, _exc):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_and_retry)
    else:
        shutil.rmtree(path, onerror=_clear_and_retry)


def _expire_stale(c, now: float) -> None:
    c.execute(
        "UPDATE flash_approvals SET status='expired' WHERE status='pending' AND expires_at<=?",
        (now,),
    )
    # B-6：清理已过期/已消费/已拒绝超过 1h 的固件快照，防止磁盘被反复请求撑爆
    cutoff = now - CLOSED_SNAPSHOT_TTL_S
    stale_rows = c.execute(
        "SELECT id, snapshot_path FROM flash_approvals"
        " WHERE status IN ('expired','consumed','denied') AND snapshot_path != ''"
        "   AND COALESCE(consumed_at, decided_at, expires_at) <= ?",
        (cutoff,),
    ).fetchall()
    root_res = SNAPSHOT_ROOT.resolve()
    for sr in stale_rows:
        sp = Path(str(sr["snapshot_path"]))
        try:
            snap_dir = sp.parent.resolve()
            if snap_dir.is_relative_to(root_res) and snap_dir != root_res and snap_dir.is_dir():
                _remove_readonly_tree(snap_dir)
        except OSError:
            continue


def _create_readonly_snapshot(approval_id: str, tenant_id: str, target_path: Path) -> tuple[Path, str]:
    src = Path(target_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"待烧录文件不存在：{src}")
    snap_dir = (SNAPSHOT_ROOT / tenant_id / approval_id).resolve()
    if not snap_dir.is_relative_to(SNAPSHOT_ROOT.resolve()):
        raise PermissionError(f"快照目录越界：{snap_dir}")
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_file = snap_dir / src.name
    shutil.copyfile(src, snap_file)
    try:
        os.chmod(snap_file, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    except OSError:
        pass
    return snap_file, file_sha256(snap_file)


def _row_to_dict(row) -> dict[str, Any]:
    return dict(row) if row is not None else {}


def _audit_in_tx(c, tenant_id: str, user_id: str, action: str, target: str, detail: str) -> None:
    """在业务事务内同步追加防篡改审计行（A-4：事务提交即审计落库，消除崩溃窗口与吞异常）。"""
    I.audit_in_tx(c, I.Context(tenant_id, user_id or "system", "flash", role=I.ROLE_USER), action, target, detail)


def _audit_lock_path() -> Path:
    return I.DB_PATH.parent / "audit.lock"


def consume_or_request(
    *,
    tenant_id: str,
    action: str,
    target_path: Path,
    probe_serial: str = "",
    load_addr: str = "",
    expected_chip_id: str = "",
    requested_by: str = "agent",
    run_id: str = "",
) -> tuple[bool, dict[str, Any]]:
    """有匹配且未过期的人工审批单则原子消费并返回快照路径；否则创建快照并生成 pending 审批单。"""
    import runtime as _rt

    ps = validate_probe_serial(probe_serial)
    la = (load_addr or "").strip()
    if la and not policy.HEX_ADDR_RE.fullmatch(la):
        raise ValueError(f"非法的烧录地址：{la!r}")
    src = Path(target_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"待烧录文件不存在：{src}")
    if src.suffix.lower() not in policy.FIRMWARE_EXTS:
        raise PermissionError(f"仅允许对确切固件文件 {sorted(policy.FIRMWARE_EXTS)} 创建烧录审批，拒绝：{src.name}")

    cur_digest = file_sha256(src)
    now = time.time()
    _ensure_table()

    raise_err: Exception | None = None
    ret_tuple: tuple[bool, dict[str, Any]] | None = None

    # A-4：统一锁序 (audit.lock -> I._LOCK -> _db) 并使用 BEGIN IMMEDIATE，业务状态与审计同事务提交
    with _rt.file_lock(_audit_lock_path()), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        _expire_stale(c, now)
        # 1. 查找精确匹配的已批准单（绑定租户、动作、源路径、哈希、探针、地址、芯片 ID）
        row = c.execute(
            "SELECT * FROM flash_approvals"
            " WHERE tenant_id=? AND action=? AND source_path=? AND file_sha256=?"
            "   AND probe_serial=? AND load_addr=? AND expected_chip=? AND status='approved' AND expires_at>?"
            " ORDER BY decided_at DESC LIMIT 1",
            (tenant_id, action, str(src), cur_digest, ps, la, (expected_chip_id or "").strip(), now),
        ).fetchone()
        if row is not None:
            rec = _row_to_dict(row)
            snap_p = Path(rec["snapshot_path"])
            if not snap_p.is_file() or file_sha256(snap_p) != rec["file_sha256"]:
                c.execute(
                    "UPDATE flash_approvals SET status='denied', result_note='快照缺失或哈希不符' WHERE id=?",
                    (rec["id"],),
                )
                _audit_in_tx(c, tenant_id, requested_by, "flash_deny", rec["id"], "snapshot_corrupted")
                raise_err = PermissionError("审批快照缺失或 SHA-256 校验失败，拒绝烧录")
            else:
                cur = c.execute(
                    "UPDATE flash_approvals SET status='consumed', consumed_at=? WHERE id=? AND status='approved'",
                    (now, rec["id"]),
                )
                if cur.rowcount == 1:
                    rec["status"] = "consumed"
                    rec["consumed_at"] = now
                    _audit_in_tx(
                        c,
                        tenant_id,
                        requested_by,
                        "flash_consume",
                        rec["id"],
                        f"{action} snap={snap_p.name} sha={cur_digest[:16]}",
                    )
                    ret_tuple = (True, rec)

        if ret_tuple is None and raise_err is None:
            # 2. 复用未过期的同内容 pending 审批单
            pend = c.execute(
                "SELECT * FROM flash_approvals"
                " WHERE tenant_id=? AND action=? AND source_path=? AND file_sha256=?"
                "   AND probe_serial=? AND load_addr=? AND expected_chip=? AND status='pending' AND expires_at>?"
                " ORDER BY created_at DESC LIMIT 1",
                (tenant_id, action, str(src), cur_digest, ps, la, (expected_chip_id or "").strip(), now),
            ).fetchone()
            if pend is not None:
                ret_tuple = (False, _row_to_dict(pend))
            else:
                # 3. 创建私有只读快照并落库 pending 审批单
                aid = f"flash-{secrets.token_hex(6)}"
                snap_file, snap_sha = _create_readonly_snapshot(aid, tenant_id, src)
                c.execute(
                    "INSERT INTO flash_approvals"
                    " (id,tenant_id,action,source_path,snapshot_path,file_sha256,probe_serial,load_addr,"
                    "  expected_chip,requested_by,run_id,status,created_at,expires_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        aid,
                        tenant_id,
                        action,
                        str(src),
                        str(snap_file),
                        snap_sha,
                        ps,
                        la,
                        (expected_chip_id or "").strip(),
                        requested_by or "agent",
                        run_id or "",
                        "pending",
                        now,
                        now + APPROVAL_TTL_S,
                    ),
                )
                created = _row_to_dict(c.execute("SELECT * FROM flash_approvals WHERE id=?", (aid,)).fetchone())
                _audit_in_tx(
                    c,
                    tenant_id,
                    requested_by,
                    "flash_request",
                    aid,
                    f"{action} {src.name} sha={snap_sha[:16]} probe={ps or 'auto'}",
                )
                ret_tuple = (False, created)

    if raise_err is not None:
        raise raise_err
    assert ret_tuple is not None
    return ret_tuple


def consume_or_request_action(
    *,
    tenant_id: str,
    action: str,
    payload_desc: str,
    payload_obj: dict[str, Any] | None = None,
    requested_by: str = "agent",
    run_id: str = "",
) -> tuple[bool, dict[str, Any]]:
    """泛化高危操作审批（R3/S3/A-4）：用于 write_device / exec_host / desktop_control MCP 工具调用。"""
    import json as _json

    import runtime as _rt

    canon = _json.dumps(payload_obj or {}, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(canon.encode("utf-8")).hexdigest()
    now = time.time()
    _ensure_table()
    ret_tuple: tuple[bool, dict[str, Any]] | None = None

    with _rt.file_lock(_audit_lock_path()), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        _expire_stale(c, now)
        row = c.execute(
            "SELECT * FROM flash_approvals"
            " WHERE tenant_id=? AND action=? AND source_path=? AND file_sha256=?"
            "   AND status='approved' AND expires_at>? ORDER BY decided_at DESC LIMIT 1",
            (tenant_id, action, payload_desc[:200], digest, now),
        ).fetchone()
        if row is not None:
            rec = _row_to_dict(row)
            cur = c.execute(
                "UPDATE flash_approvals SET status='consumed', consumed_at=? WHERE id=? AND status='approved'",
                (now, rec["id"]),
            )
            if cur.rowcount == 1:
                rec["status"] = "consumed"
                rec["consumed_at"] = now
                _audit_in_tx(c, tenant_id, requested_by, "action_consume", rec["id"], f"{action} sha={digest[:16]}")
                ret_tuple = (True, rec)
        if ret_tuple is None:
            pend = c.execute(
                "SELECT * FROM flash_approvals"
                " WHERE tenant_id=? AND action=? AND source_path=? AND file_sha256=?"
                "   AND status='pending' AND expires_at>? ORDER BY created_at DESC LIMIT 1",
                (tenant_id, action, payload_desc[:200], digest, now),
            ).fetchone()
            if pend is not None:
                ret_tuple = (False, _row_to_dict(pend))
            else:
                aid = f"act-{secrets.token_hex(6)}"
                from . import log as _wlog

                redacted_json = _json.dumps(
                    _wlog.redact_fields(payload_obj or {}),
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                )
                c.execute(
                    "INSERT INTO flash_approvals"
                    " (id,tenant_id,action,source_path,snapshot_path,file_sha256,probe_serial,load_addr,"
                    "  expected_chip,requested_by,run_id,status,created_at,expires_at,payload_redacted)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        aid,
                        tenant_id,
                        action,
                        payload_desc[:200],
                        "",
                        digest,
                        "",
                        "",
                        "",
                        requested_by or "agent",
                        run_id or "",
                        "pending",
                        now,
                        now + APPROVAL_TTL_S,
                        redacted_json,
                    ),
                )
                created = _row_to_dict(c.execute("SELECT * FROM flash_approvals WHERE id=?", (aid,)).fetchone())
                _audit_in_tx(c, tenant_id, requested_by, "action_request", aid, f"{action} sha={digest[:16]}")
                ret_tuple = (False, created)

    assert ret_tuple is not None
    return ret_tuple


def record_result(approval_id: str, tenant_id: str, user_id: str, ok: bool, note: str = "") -> None:
    import runtime as _rt

    _ensure_table()
    with _rt.file_lock(_audit_lock_path()), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            "UPDATE flash_approvals SET result_note=? WHERE id=? AND tenant_id=?",
            ((note or "")[:500], approval_id, tenant_id),
        )
        _audit_in_tx(c, tenant_id, user_id, "flash_result", approval_id, f"ok={ok} {(note or '')[:200]}")


def list_approvals(tenant_id: str, *, include_closed: bool = False) -> list[dict[str, Any]]:
    now = time.time()
    _ensure_table()
    with I._LOCK, I._db() as c:
        _expire_stale(c, now)
        if include_closed:
            rows = c.execute(
                "SELECT * FROM flash_approvals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 100",
                (tenant_id,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM flash_approvals WHERE tenant_id=? AND status IN ('pending','approved')"
                " ORDER BY created_at DESC LIMIT 100",
                (tenant_id,),
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def approve(
    approval_id: str,
    *,
    tenant_id: str,
    user_id: str,
    expected_sha256: str | None = None,
    expected_view_sha256: str | None = None,
) -> dict[str, Any]:
    import runtime as _rt
    from gk.governance import approvals as _appr

    now = time.time()
    _ensure_table()
    with _rt.file_lock(_audit_lock_path()), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        _expire_stale(c, now)
        row = c.execute("SELECT * FROM flash_approvals WHERE id=? AND tenant_id=?", (approval_id, tenant_id)).fetchone()
        if row is None:
            raise FileNotFoundError(f"审批单不存在：{approval_id}")
        rec = _row_to_dict(row)
        if rec["status"] != "pending":
            raise ValueError(f"审批单状态不可批准：{rec['status']}")
        if rec["expires_at"] <= now:
            c.execute("UPDATE flash_approvals SET status='expired' WHERE id=?", (approval_id,))
            raise ValueError("审批单已过期，请重新发起烧录请求")
        _appr.verify_approval_binding(
            rec,
            expected_sha256=expected_sha256,
            expected_view_sha256=expected_view_sha256,
        )
        # 强制认证模式下禁止申请人自批（职责分离）
        if I.is_required() and rec.get("requested_by") and rec["requested_by"] == user_id:
            raise PermissionError("职责分离：禁止申请人批准自己发起的烧录审批单")
        snap_raw = str(rec.get("snapshot_path") or "").strip()
        is_mcp_action = str(rec.get("action") or "").startswith("mcp:")
        if not is_mcp_action or snap_raw:
            snap_p = Path(snap_raw)
            if not snap_raw or not snap_p.is_file():
                c.execute("UPDATE flash_approvals SET status='denied' WHERE id=?", (approval_id,))
                raise FileNotFoundError(f"审批快照文件缺失：{snap_raw or '(empty)'}")
            if file_sha256(snap_p) != rec["file_sha256"]:
                c.execute(
                    "UPDATE flash_approvals SET status='denied', result_note='快照哈希不匹配' WHERE id=?",
                    (approval_id,),
                )
                raise PermissionError("固件快照 SHA-256 校验失败，已拒绝该审批单")
        c.execute(
            "UPDATE flash_approvals SET status='approved', decided_by=?, decided_at=? WHERE id=?",
            (user_id, now, approval_id),
        )
        updated = _row_to_dict(c.execute("SELECT * FROM flash_approvals WHERE id=?", (approval_id,)).fetchone())
        _audit_in_tx(
            c,
            tenant_id,
            user_id,
            "flash_approve",
            approval_id,
            f"{updated['action']} snap={Path(updated['snapshot_path']).name} sha={updated['file_sha256'][:16]}",
        )
    return updated


def deny(approval_id: str, *, tenant_id: str, user_id: str) -> dict[str, Any]:
    import runtime as _rt

    now = time.time()
    _ensure_table()
    with _rt.file_lock(_audit_lock_path()), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("SELECT * FROM flash_approvals WHERE id=? AND tenant_id=?", (approval_id, tenant_id)).fetchone()
        if row is None:
            raise FileNotFoundError(f"审批单不存在：{approval_id}")
        rec = _row_to_dict(row)
        if rec["status"] not in ("pending", "approved"):
            raise ValueError(f"审批单状态不可拒绝：{rec['status']}")
        c.execute(
            "UPDATE flash_approvals SET status='denied', decided_by=?, decided_at=? WHERE id=?",
            (user_id, now, approval_id),
        )
        updated = _row_to_dict(c.execute("SELECT * FROM flash_approvals WHERE id=?", (approval_id,)).fetchone())
        _audit_in_tx(c, tenant_id, user_id, "flash_deny", approval_id, f"{updated['action']} {updated['source_path']}")
    return updated


def clear_all() -> None:
    """仅供单元测试清理状态。"""
    _ensure_table()
    with I._LOCK, I._db() as c:
        c.execute("DELETE FROM flash_approvals")
    with _MEM_LOCK:
        _PROBE_LOCKS.clear()
