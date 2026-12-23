"""SQLite 数据库版本号迁移框架（阶段 2.7）。

设计原则：
  - 使用 SQLite 内建的 `PRAGMA user_version` 作为结构版本号；
  - 每个迁移步骤运行在显式 `BEGIN IMMEDIATE ... COMMIT` 事务中（禁止 executescript）；
  - 遇到比程序更新的数据库版本（`have > len(STEPS)`）拒绝启动；
  - 对非空旧库迁移前先用 SQLite `backup()` 接口生成备份文件，失败时打印备份路径并拒绝启动。
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path

StepFn = Callable[[sqlite3.Connection], None]


def _step_1_baseline(c: sqlite3.Connection) -> None:
    """v1 基线：确保现有核心表及 audit 哈希链列完整存在（幂等，兼容旧库）。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(audit)").fetchall()}
    if cols:
        if "prev_hash" not in cols:
            c.execute("ALTER TABLE audit ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''")
        if "row_hash" not in cols:
            c.execute("ALTER TABLE audit ADD COLUMN row_hash TEXT NOT NULL DEFAULT ''")
    # 确保审批表结构已纳入统一迁移基线（与 webapp/flash_approvals.py 字段完全一致）
    c.execute(
        """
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
            result_note     TEXT
        )
        """
    )
    c.execute("CREATE INDEX IF NOT EXISTS idx_flash_appr_tenant ON flash_approvals(tenant_id, created_at DESC)")


def _step_2_user_disabled(c: sqlite3.Connection) -> None:
    """v2（阶段 2.4）：users 表增加 disabled 列，支持停用用户并吊销全部会话。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(users)").fetchall()}
    if cols and "disabled" not in cols:
        c.execute("ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0")


def _step_3_projects_and_candidates(c: sqlite3.Connection) -> None:
    """v3（阶段 2.1）：新增 projects 与 candidates 表，候选版按 run_id 独立存储。"""
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS projects (
            project_id  TEXT PRIMARY KEY,
            tenant_id   TEXT NOT NULL,
            owner_id    TEXT NOT NULL,
            visibility  TEXT NOT NULL DEFAULT 'private',
            root        TEXT NOT NULL DEFAULT '',
            created_at  REAL NOT NULL
        )
        """
    )
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS candidates (
            run_id        TEXT PRIMARY KEY,
            project_id    TEXT NOT NULL,
            tenant_id     TEXT NOT NULL,
            created_by    TEXT NOT NULL,
            base_sha256   TEXT NOT NULL DEFAULT '',
            bundle_sha256 TEXT NOT NULL DEFAULT '',
            spec_sha256   TEXT NOT NULL DEFAULT '',
            status        TEXT NOT NULL DEFAULT 'open',
            created_at    REAL NOT NULL
        )
        """
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_candidates_tenant_proj ON candidates(tenant_id, project_id, created_at DESC)"
    )


def _step_4_run_jobs_and_events(c: sqlite3.Connection) -> None:
    """v4（阶段 2.6）：新增 run_jobs 与 run_events 表，支持后台运行与断线续传。"""
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS run_jobs (
            run_id       TEXT PRIMARY KEY,
            tenant_id    TEXT NOT NULL,
            user_id      TEXT NOT NULL,
            project_id   TEXT NOT NULL,
            direction    TEXT NOT NULL,
            status       TEXT NOT NULL,
            request_json TEXT NOT NULL,
            created_at   REAL NOT NULL,
            started_at   REAL,
            finished_at  REAL
        )
        """
    )
    c.execute("CREATE INDEX IF NOT EXISTS idx_run_jobs_tenant ON run_jobs(tenant_id, created_at DESC)")
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS run_events (
            run_id      TEXT NOT NULL,
            seq         INTEGER NOT NULL,
            kind        TEXT NOT NULL,
            payload     TEXT NOT NULL,
            created_at  REAL NOT NULL,
            PRIMARY KEY (run_id, seq)
        )
        """
    )


def _step_5_credit_kinds_and_reservations(c: sqlite3.Connection) -> None:
    """v5（阶段 2.8）：credit_ledger 增加 kind 列，新增 reservations 表用于崩溃退回。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(credit_ledger)").fetchall()}
    if cols and "kind" not in cols:
        c.execute("ALTER TABLE credit_ledger ADD COLUMN kind TEXT NOT NULL DEFAULT 'legacy'")
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS reservations (
            run_id      TEXT PRIMARY KEY,
            tenant_id   TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            amount      REAL NOT NULL,
            status      TEXT NOT NULL DEFAULT 'open',
            created_at  REAL NOT NULL,
            settled_at  REAL
        )
        """
    )
    c.execute("CREATE INDEX IF NOT EXISTS idx_reservations_open ON reservations(status, created_at)")


def _step_6_approval_payload_redacted(c: sqlite3.Connection) -> None:
    """v6（阶段 4.1）：flash_approvals 增加 payload_redacted 列，审批人可直接看到脱敏后的完整参数。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(flash_approvals)").fetchall()}
    if cols and "payload_redacted" not in cols:
        c.execute("ALTER TABLE flash_approvals ADD COLUMN payload_redacted TEXT NOT NULL DEFAULT ''")


STEPS: tuple[StepFn, ...] = (
    _step_1_baseline,
    _step_2_user_disabled,
    _step_3_projects_and_candidates,
    _step_4_run_jobs_and_events,
    _step_5_credit_kinds_and_reservations,
    _step_6_approval_payload_redacted,
)


def backup_db(db_path: Path) -> Path | None:
    """使用 SQLite 在线备份接口创建带时间戳的备份文件。"""
    src_path = Path(db_path)
    if not src_path.is_file() or src_path.stat().st_size == 0:
        return None
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    bak_path = src_path.with_name(f"{src_path.name}.bak-{ts}")
    src = sqlite3.connect(str(src_path), timeout=15)
    dst = sqlite3.connect(str(bak_path), timeout=15)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return bak_path


def migrate(db_path: Path, *, steps: tuple[StepFn, ...] | None = None) -> int:
    """将数据库升级到最新 `PRAGMA user_version`，返回升级后的版本号。"""
    eff_steps = STEPS if steps is None else steps
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        have = int(c.execute("PRAGMA user_version").fetchone()[0])
        if have > len(eff_steps):
            raise RuntimeError(f"数据库版本 {have} 比程序新（支持最高 {len(eff_steps)}），拒绝启动")
        if have == len(eff_steps):
            return have
        bak_path = backup_db(path) if have > 0 else None
        for n, step in enumerate(eff_steps[have:], start=have + 1):
            c.execute("BEGIN IMMEDIATE")
            try:
                step(c)
                c.execute(f"PRAGMA user_version={int(n)}")
                c.execute("COMMIT")
            except Exception as exc:
                c.execute("ROLLBACK")
                if bak_path is not None:
                    raise RuntimeError(f"数据库迁移到版本 {n} 失败（备份位于 {bak_path}）：{exc}") from exc
                raise
        return len(eff_steps)
    finally:
        c.close()
