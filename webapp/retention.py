"""日志、运行产物与固件快照保留期治理（R4，与 policy.py 及合规文档严格一致）。"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import policy

from . import identity as I

ROOT = Path(__file__).resolve().parent.parent


def _dir_age_days(path: Path, now: float) -> float:
    try:
        return (now - path.stat().st_mtime) / 86400.0
    except OSError:
        return 0.0


def prune_runs(max_days: int = policy.RETENTION_DAYS_RUNS, *, root: Path | None = None) -> dict:
    """清理超过 max_days 天的运行归档与沙箱目录。"""
    base = Path(root) if root else ROOT
    now = time.time()
    out = {"scanned": 0, "removed": 0, "errors": []}
    targets: list[Path] = [base / "out" / "runs", base / "out" / "sandbox"]
    tenants_dir = base / "out" / "tenants"
    if tenants_dir.is_dir():
        for td in tenants_dir.iterdir():
            if td.is_dir():
                targets.append(td / "runs")
    for parent in targets:
        if not parent.is_dir():
            continue
        for entry in parent.iterdir():
            if not entry.is_dir():
                continue
            out["scanned"] += 1
            if _dir_age_days(entry, now) <= max_days:
                continue
            try:
                shutil.rmtree(entry, ignore_errors=False)
                out["removed"] += 1
            except OSError as exc:
                out["errors"].append(f"{entry.name}: {exc}")
    return out


def archive_audit(max_days: int = policy.RETENTION_DAYS_AUDIT, *, root: Path | None = None) -> dict:
    """将超过 max_days 天的审计记录导出归档为 JSONL（保留原始哈希链字段），再从热库移除。"""
    base = Path(root) if root else ROOT
    cutoff = time.time() - (max_days * 86400.0)
    out = {"archived": 0, "archive_file": None}
    I.init_db()
    with I._LOCK, I._conn() as c:
        rows = c.execute(
            "SELECT id,tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash"
            " FROM audit WHERE created_at < ? ORDER BY id ASC",
            (cutoff,),
        ).fetchall()
        if not rows:
            return out
        arch_dir = base / "out" / "audit_archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        arch_file = arch_dir / f"audit-{time.strftime('%Y%m')}.jsonl"
        with arch_file.open("a", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(dict(r), ensure_ascii=False) + "\n")
        ids = [r["id"] for r in rows]
        c.execute(
            f"DELETE FROM audit WHERE id IN ({','.join('?' for _ in ids)})",
            ids,
        )
        out["archived"] = len(rows)
        out["archive_file"] = str(arch_file)
    return out


def cap_snapshots(max_keep: int = policy.MAX_OUT_SNAPSHOTS, *, root: Path | None = None) -> dict:
    """限制固件烧录快照总量：按修改时间保留最新 max_keep 份。"""
    base = Path(root) if root else ROOT
    snap_root = base / "out" / "flash_snapshots"
    out = {"scanned": 0, "removed": 0, "errors": []}
    if not snap_root.is_dir():
        return out
    snaps: list[tuple[float, Path]] = []
    for tenant_dir in snap_root.iterdir():
        if not tenant_dir.is_dir():
            continue
        for entry in tenant_dir.iterdir():
            if not entry.is_dir():
                continue
            try:
                snaps.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    out["scanned"] = len(snaps)
    if len(snaps) <= max_keep:
        return out
    snaps.sort(key=lambda pair: pair[0], reverse=True)
    for _, old_dir in snaps[max_keep:]:
        try:
            shutil.rmtree(old_dir, ignore_errors=False)
            out["removed"] += 1
        except OSError as exc:
            out["errors"].append(f"{old_dir.name}: {exc}")
    return out


def run_all(*, root: Path | None = None) -> dict:
    return {
        "runs": prune_runs(policy.RETENTION_DAYS_RUNS, root=root),
        "audit": archive_audit(policy.RETENTION_DAYS_AUDIT, root=root),
        "snapshots": cap_snapshots(policy.MAX_OUT_SNAPSHOTS, root=root),
    }
