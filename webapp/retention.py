"""日志、运行产物与固件快照保留期治理（P0-4 / P1-6 / P1-7 / P1-8 修复版）。

数据三级分层（A3）：
  1. 临时层（prune_runs 清理）：out/sandbox、out/runs、out/tenants/*/runs（默认 30 天）
  2. 证据层（永不被 prune_runs 删除）：out/tenants/*/acceptance/
  3. 审计层（archive_audit 按记录所属月份归档 + manifest + 只读 + audit_anchors 锚点延续哈希链）
固件快照（cap_snapshots）：按租户独立配额，跳过所有 pending/approved 在途审批单引用的快照。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
from collections import defaultdict
from pathlib import Path

import policy
import runtime

from . import identity as I

ROOT = Path(__file__).resolve().parent.parent


def _dir_age_days(path: Path, now: float) -> float:
    try:
        return (now - path.stat().st_mtime) / 86400.0
    except OSError:
        return 0.0


def prune_runs(max_days: int = policy.RETENTION_DAYS_RUNS, *, root: Path | None = None) -> dict:
    """仅清理超过 max_days 天的临时运行与沙箱目录（绝不删除 acceptance/ 证据层）。"""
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
            # 保护旧布局下仍含 acceptance.json 的证据目录，绝不静默删掉验收证据（P1-6）
            if (entry / "acceptance.json").is_file():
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


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _make_readonly(path: Path) -> None:
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    except OSError:
        pass


def archive_audit(max_days: int = policy.RETENTION_DAYS_AUDIT, *, root: Path | None = None) -> dict:
    """按记录所属月份归档超期审计行，写只读 JSONL + manifest.json + audit_anchors 链锚点（P0-4/P1-8）。"""
    base = Path(root) if root else ROOT
    cutoff = time.time() - (max_days * 86400.0)
    out: dict = {"archived": 0, "archive_files": [], "manifests": []}
    I.init_db()
    lock_path = I.DB_PATH.parent / "audit.lock"
    with runtime.file_lock(lock_path), I._LOCK, I._db() as c:
        c.execute("BEGIN IMMEDIATE")
        rows = c.execute(
            "SELECT id,tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash"
            " FROM audit WHERE created_at < ? ORDER BY id ASC",
            (cutoff,),
        ).fetchall()
        if not rows:
            return out
        # 仅归档头部连续前缀，避免产生哈希链空洞
        min_keep = c.execute("SELECT MIN(id) FROM audit WHERE created_at >= ?", (cutoff,)).fetchone()[0]
        if min_keep is not None:
            rows = [r for r in rows if r["id"] < min_keep]
        if not rows:
            return out

        by_month: dict[str, list[dict]] = defaultdict(list)
        for r in rows:
            d = dict(r)
            ym = time.strftime("%Y%m", time.gmtime(float(d["created_at"])))
            by_month[ym].append(d)

        arch_dir = base / "out" / "audit_archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        for ym in sorted(by_month):
            batch = by_month[ym]
            seq_tag = f"{batch[0]['id']}-{batch[-1]['id']}"
            arch_file = arch_dir / f"audit-{ym}-{seq_tag}.jsonl"
            content = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in batch)
            expected_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
            # A-5 幂等归档：若上次在“写完文件、DB 未提交”之间崩溃，哈希完全一致则复用；不一致才报错
            if arch_file.exists():
                existing_sha = _sha256_file(arch_file)
                if existing_sha != expected_sha:
                    raise RuntimeError(f"归档文件冲突且内容哈希不匹配（疑似篡改或碰撞）：{arch_file.name}")
                fsha = existing_sha
            else:
                with arch_file.open("x", encoding="utf-8", newline="\n") as fh:
                    fh.write(content)
                    fh.flush()
                    os.fsync(fh.fileno())
                _make_readonly(arch_file)
                fsha = _sha256_file(arch_file)

            manifest = {
                "month": ym,
                "archive_file": arch_file.name,
                "archive_sha256": fsha,
                "row_count": len(batch),
                "start_audit_id": batch[0]["id"],
                "end_audit_id": batch[-1]["id"],
                "start_row_hash": batch[0].get("row_hash") or "",
                "end_row_hash": batch[-1].get("row_hash") or "",
                "archived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            man_file = arch_dir / f"audit-{ym}-{seq_tag}.manifest.json"
            if man_file.exists():
                old_man = json.loads(man_file.read_text(encoding="utf-8"))
                if (
                    old_man.get("archive_sha256") != fsha
                    or old_man.get("end_audit_id") != batch[-1]["id"]
                    or old_man.get("end_row_hash") != (batch[-1].get("row_hash") or "")
                ):
                    raise RuntimeError(f"归档清单冲突且摘要不匹配：{man_file.name}")
            else:
                with man_file.open("x", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                _make_readonly(man_file)

            last_anchor = c.execute("SELECT anchor_hash FROM audit_anchors ORDER BY id DESC LIMIT 1").fetchone()
            prev_anchor = str(last_anchor["anchor_hash"] or "") if last_anchor else ""
            anchor_hash = hashlib.sha256(
                f"{prev_anchor}|{batch[-1]['id']}|{batch[-1].get('row_hash') or ''}|{fsha}|{len(batch)}".encode("utf-8")
            ).hexdigest()
            c.execute(
                "INSERT INTO audit_anchors"
                " (archived_at,end_audit_id,end_row_hash,row_count,archive_file,archive_sha256,prev_anchor_hash,anchor_hash)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    batch[-1]["id"],
                    batch[-1].get("row_hash") or "",
                    len(batch),
                    str(arch_file),
                    fsha,
                    prev_anchor,
                    anchor_hash,
                ),
            )
            out["archive_files"].append(str(arch_file))
            out["manifests"].append(str(man_file))

        ids = [r["id"] for r in rows]
        c.execute(f"DELETE FROM audit WHERE id IN ({','.join('?' for _ in ids)})", ids)
        out["archived"] = len(rows)
    return out


def _active_snapshot_paths() -> set[str]:
    """查询仍被 pending/approved 审批单引用的快照路径，禁止配额清理误删（P1-7）。"""
    protected: set[str] = set()
    try:
        I.init_db()
        with I._LOCK, I._db() as c:
            has_tbl = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='flash_approvals'").fetchone()
            if not has_tbl:
                return protected
            rows = c.execute(
                "SELECT snapshot_path FROM flash_approvals"
                " WHERE status IN ('pending','approved') AND snapshot_path != ''"
            ).fetchall()
            for r in rows:
                try:
                    protected.add(str(Path(r["snapshot_path"]).resolve()))
                except OSError:
                    continue
    except Exception as exc:  # noqa: BLE001
        import sys

        sys.stderr.write(f"[retention] 读取受保护审批快照失败：{type(exc).__name__}: {exc}\n")
    return protected


def cap_snapshots(max_keep: int = policy.MAX_OUT_SNAPSHOTS, *, root: Path | None = None) -> dict:
    """按**租户**独立限制固件烧录快照上限，跳过在途 pending/approved 引用的快照（P1-7）。"""
    base = Path(root) if root else ROOT
    snap_root = base / "out" / "flash_snapshots"
    out = {"scanned": 0, "removed": 0, "skipped_active": 0, "errors": []}
    if not snap_root.is_dir():
        return out
    protected = _active_snapshot_paths()
    for tenant_dir in snap_root.iterdir():
        if not tenant_dir.is_dir():
            continue
        snaps: list[tuple[float, Path]] = []
        for entry in tenant_dir.iterdir():
            if not entry.is_dir():
                continue
            try:
                snaps.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
        out["scanned"] += len(snaps)
        if len(snaps) <= max_keep:
            continue
        snaps.sort(key=lambda pair: pair[0], reverse=True)
        for _, old_dir in snaps[max_keep:]:
            # 若目录下任一文件被在途审批单引用则跳过
            is_active = any(str(f.resolve()) in protected for f in old_dir.rglob("*") if f.is_file())
            if is_active:
                out["skipped_active"] += 1
                continue
            try:
                import sys as _sys

                def _clear_and_retry(func, target, _exc):
                    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
                    func(target)

                if _sys.version_info >= (3, 12):
                    shutil.rmtree(old_dir, onexc=_clear_and_retry)
                else:
                    shutil.rmtree(old_dir, onerror=_clear_and_retry)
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
