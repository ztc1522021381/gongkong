"""带租户上下文的数据访问层（阶段 5-C）。

为什么需要
----------
「任何查询都必须经过带租户上下文的数据访问层」—— 架构方案 3.4 的原话。
以前业务数据散在文件里（history.jsonl / out/runs/ / out/sessions/），
每个读接口各自拼路径，漏一处就是跨租户越权。

这里的做法：
  1. 所有读写入口的第一个参数是 Context，不传就报错（没有「忘记过滤」这回事）
  2. 路径按租户分目录：out/tenants/<tenant>/...
  3. SQLite 里的表查询一律带 WHERE tenant_id=?
  4. 提供越权自检：拿 A 租户的 Context 去读 B 租户的数据必须失败

第一隔离轴是租户，方向只是第二标签（架构方案 3.4：按方向隔离是选错了轴）。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from gk.kernel import paths as gk_paths

from . import identity as I

ROOT = gk_paths.repo_root()
HERE = ROOT / "webapp"

# 租户 id 只允许安全字符（要拼进路径，必须严防穿越）
_TENANT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class TenantError(PermissionError):
    """租户 id 不合法或越权访问。"""


def _check_tenant(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_RE.match(tenant_id):
        raise TenantError(f"租户 id 不合法：{tenant_id!r}")
    return tenant_id


def tenant_root(ctx: I.Context) -> Path:
    """租户根目录。所有租户数据都在它下面，路径穿越一律拒绝。"""
    _check_tenant(ctx.tenant_id)
    if ROOT == gk_paths.repo_root():
        return gk_paths.tenant_dir(ctx.tenant_id)
    return ROOT / "out" / "tenants" / ctx.tenant_id


def tenant_path(ctx: I.Context, *parts: str) -> Path:
    """在租户目录内拼路径。越界（.. / 绝对路径）一律拒绝。"""
    base = tenant_root(ctx).resolve()
    p = base
    for part in parts:
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            raise TenantError(f"路径片段不合法：{part!r}")
        p = p / part
    p = p.resolve()
    if not p.is_relative_to(base):
        raise TenantError(f"路径越出租户目录：{parts}")
    return p


# ------------------------------------------------------------ 运行记录 -----
def record_run(
    ctx: I.Context,
    run_id: str,
    project_id: str,
    direction: str,
    verdict: str,
    reason: str = "",
    started_at: float | None = None,
    finished_at: float | None = None,
    payload: dict | None = None,
) -> None:
    """写一条运行记录（带租户）。"""
    I.init_db()
    with I._LOCK, I._db() as c:
        c.execute(
            "INSERT OR REPLACE INTO runs(run_id,tenant_id,user_id,session_id,project_id,"
            "direction,verdict,reason,started_at,finished_at,payload)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                ctx.tenant_id,
                ctx.user_id,
                ctx.session_id,
                project_id,
                direction,
                verdict,
                reason[:2000],
                started_at or time.time(),
                finished_at,
                json.dumps(payload or {}, ensure_ascii=False, default=str)[:20000],
            ),
        )


def list_runs(ctx: I.Context, limit: int = 50) -> list[dict]:
    """本租户的运行记录。别的租户一条都看不到。"""
    I.init_db()
    with I._db() as c:
        rows = c.execute(
            "SELECT run_id,user_id,session_id,project_id,direction,verdict,reason,"
            "started_at,finished_at FROM runs WHERE tenant_id=?"
            " ORDER BY started_at DESC LIMIT ?",
            (ctx.tenant_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def get_run(ctx: I.Context, run_id: str) -> dict | None:
    """按 run_id 取单条。跨租户返回 None（不是报错 —— 不泄露「这条存在」）。"""
    I.init_db()
    with I._db() as c:
        row = c.execute("SELECT * FROM runs WHERE run_id=? AND tenant_id=?", (run_id, ctx.tenant_id)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["payload"] = json.loads(d.get("payload") or "{}")
    except json.JSONDecodeError:
        d["payload"] = {}
    return d


# ------------------------------------------------------------ 验收包（证据层，独立于 runs 临时目录） -------
def acceptance_dir(ctx: I.Context, run_id: str) -> Path:
    """验收包落盘位置（P1-6/A3：证据层独立于 runs 临时目录，避免被保留期误删）。"""
    p = tenant_path(ctx, "acceptance", run_id)
    p.mkdir(parents=True, exist_ok=True)
    return p


def verify_acceptance_integrity(pkg: dict | None) -> bool:
    """校验验收包整包 content_sha256 完整性。"""
    import verdict as V

    if not isinstance(pkg, dict):
        return False
    want = pkg.get("content_sha256")
    if not isinstance(want, str) or len(want) != 64:
        return False
    body = {k: val for k, val in pkg.items() if k != "content_sha256" and not str(k).startswith("_")}
    calc = V.sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str))
    return want == calc


def write_acceptance(ctx: I.Context, run_id: str, pkg: dict) -> Path:
    import os

    d = acceptance_dir(ctx, run_id)
    p = d / "acceptance.json"
    data = json.dumps(pkg, ensure_ascii=False, indent=2, default=str)
    # 验收包不可变：独占创建（"x"）并 fsync，拒绝静默覆盖已有验收记录
    with p.open("x", encoding="utf-8") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    return p


def read_acceptance(ctx: I.Context, run_id: str, *, verify_hash: bool = False) -> dict | None:
    """读单条验收包：优先读新证据层 acceptance/，兼容读取旧 runs/ 目录。"""
    cands = (
        tenant_path(ctx, "acceptance", run_id, "acceptance.json"),
        tenant_path(ctx, "runs", run_id, "acceptance.json"),
    )
    for p in cands:
        if not p.is_file():
            continue
        try:
            pkg = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        if verify_hash and not verify_acceptance_integrity(pkg):
            return None
        return pkg
    return None


def latest_acceptance(ctx: I.Context, project_id: str | None = None, *, verify_hash: bool = False) -> dict | None:
    """本租户最近一次验收包（扫描新证据层 acceptance/ 与旧 runs/ 兼容目录）。"""
    best: tuple[float, dict] | None = None
    seen_ids: set[str] = set()
    for folder in ("acceptance", "runs"):
        base = tenant_root(ctx) / folder
        if not base.is_dir():
            continue
        for d in base.iterdir():
            if not d.is_dir() or d.name in seen_ids:
                continue
            pkg = read_acceptance(ctx, d.name, verify_hash=verify_hash)
            if not pkg:
                continue
            seen_ids.add(d.name)
            if project_id and pkg.get("project_id") != project_id:
                continue
            ts = _accept_ts(pkg, d.name)
            if best is None or ts > best[0]:
                best = (ts, pkg)
    return best[1] if best else None


def _accept_ts(pkg: dict, dir_name: str) -> float:
    """把验收包的时间解析成 epoch 秒。三种来源取最靠谱的。"""
    for key in ("finished_at", "started_at"):
        v = pkg.get(key)
        if v is None:
            continue
        if isinstance(v, (int, float)):
            return float(v)
        if isinstance(v, str):
            ts = _parse_iso(v)
            if ts:
                return ts
    return _ts_from_name(dir_name)


def _parse_iso(s: str) -> float:
    """解析 ISO 时间（带 +0800 或 Z 或不带时区）。解析不了返回 0。"""
    from datetime import datetime

    for fmt in (
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
    ):
        try:
            dt = datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
        # naive datetime 当 UTC 算（只用于排序，不影响语义）
        if dt.tzinfo is None:
            from datetime import timezone

            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return 0.0


def _ts_from_name(name: str) -> float:
    """从 run_id（如 20261207T010000Z-q1-abcd）里抠时间戳。"""
    import re

    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})", name)
    if not m:
        return 0.0
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    try:
        import calendar

        return float(calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)))
    except (ValueError, OverflowError):
        return 0.0


# -------------------------------------------------------------- 产物 -------
def artifacts_dir(ctx: I.Context, run_id: str) -> Path:
    p = tenant_path(ctx, "runs", run_id, "artifacts")
    p.mkdir(parents=True, exist_ok=True)
    return p


def write_artifact(ctx: I.Context, run_id: str, result: dict) -> dict:
    """产物落盘（按租户 + run 分目录）。返回元信息。"""
    from io_util import atomic_write_text

    d = artifacts_dir(ctx, run_id)
    n = len(list(d.glob("*.json"))) + 1
    name = f"{n:03d}-{result.get('type', 'unknown')}.json"
    p = d / name
    atomic_write_text(p, json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return {
        "type": result.get("type", ""),
        "title": result.get("title", ""),
        "object_key": f"{run_id}/artifacts/{name}",
        "bytes": p.stat().st_size,
    }


def list_artifacts(ctx: I.Context, run_id: str) -> list[dict]:
    d = tenant_path(ctx, "runs", run_id, "artifacts")
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append(
            {
                "type": r.get("type", ""),
                "title": r.get("title", ""),
                "object_key": f"{run_id}/artifacts/{p.name}",
                "bytes": p.stat().st_size,
                "created_at": r.get("created_at", ""),
            }
        )
    return out


def read_artifact(ctx: I.Context, object_key: str) -> dict:
    """按 object_key 读产物。越界或跨租户一律拒绝。"""
    parts = [x for x in object_key.split("/") if x]
    if len(parts) < 2:
        raise FileNotFoundError(f"object_key 格式不对：{object_key}")
    run_id, rest = parts[0], parts[1:]
    p = tenant_path(ctx, "runs", run_id, *rest)
    if not p.is_file() or p.suffix != ".json":
        raise FileNotFoundError(f"产物不存在：{object_key}")
    return json.loads(p.read_text(encoding="utf-8"))


# -------------------------------------------------------------- 历史 -------
def append_history(ctx: I.Context, row: dict) -> None:
    """追加一条历史（按租户分文件）。"""
    p = tenant_path(ctx, "history.jsonl")
    p.parent.mkdir(parents=True, exist_ok=True)
    row = dict(row)
    row["tenant_id"] = ctx.tenant_id
    row["user_id"] = ctx.user_id
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def read_history(ctx: I.Context, limit: int = 200) -> list[dict]:
    p = tenant_path(ctx, "history.jsonl")
    if not p.is_file():
        return []
    rows: list[dict] = []
    try:
        with p.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


# ------------------------------------------------------------ 越权自检 -----
def isolation_self_check() -> dict:
    """越权测试：A 租户必须拿不到 B 租户的任何数据。

    这条必须全过 —— 架构方案 6.5 的硬要求。
    """
    out: dict = {}
    try:
        I.init_db()
        import secrets

        ta = f"iso-a-{secrets.token_hex(4)}"
        tb = f"iso-b-{secrets.token_hex(4)}"
        ua = I.create_user(ta, "a", "pw")
        ub = I.create_user(tb, "b", "pw")
        ca = I.Context(ta, ua, "sa")
        cb = I.Context(tb, ub, "sb")

        # 1. 目录隔离
        out["dir_isolated"] = tenant_root(ca) != tenant_root(cb)
        out["dir_under_own"] = str(tenant_root(ca)).endswith(ta)

        # 2. 路径穿越被拒
        bad_parts = ("..", "../..", "/etc/passwd", "a/b", "a\\b", "", ".", "..\\x")
        blocked = 0
        for bad in bad_parts:
            try:
                tenant_path(ca, "runs", bad)
            except TenantError:
                blocked += 1
        out["traversal_blocked"] = blocked == len(bad_parts)

        # 3. 非法租户 id 被拒
        bad_tenant_ids = ("../etc", "A" * 100, "UPPER", "", "a/b", "-lead", "_lead", "a b")
        bad_ids = 0
        for bad in bad_tenant_ids:
            try:
                _check_tenant(bad)
            except TenantError:
                bad_ids += 1
        out["bad_tenant_blocked"] = bad_ids == len(bad_tenant_ids)

        # 4. 运行记录隔离
        record_run(ca, "run-a", "q1", "plc", "pass")
        record_run(cb, "run-b", "q2", "plc", "fail")
        ra = list_runs(ca)
        rb = list_runs(cb)
        out["runs_isolated"] = (
            len(ra) == 1 and ra[0]["run_id"] == "run-a" and len(rb) == 1 and rb[0]["run_id"] == "run-b"
        )
        # A 读 B 的 run_id 必须拿不到
        out["cross_tenant_run_blocked"] = get_run(ca, "run-b") is None
        out["cross_tenant_run_blocked_rev"] = get_run(cb, "run-a") is None

        # 5. 验收包隔离
        write_acceptance(ca, "run-a", {"verdict": "pass", "secret": "A 的数据"})
        write_acceptance(cb, "run-b", {"verdict": "fail", "secret": "B 的数据"})
        pa = read_acceptance(ca, "run-a")
        out["acceptance_own"] = pa is not None and pa["secret"] == "A 的数据"
        out["cross_tenant_acceptance_blocked"] = read_acceptance(ca, "run-b") is None

        # 6. 产物隔离
        write_artifact(ca, "run-a", {"type": "code", "title": "A", "data": {"content": "A"}})
        write_artifact(cb, "run-b", {"type": "code", "title": "B", "data": {"content": "B"}})
        la = list_artifacts(ca, "run-a")
        out["artifacts_own"] = len(la) == 1
        out["cross_tenant_artifacts_empty"] = list_artifacts(ca, "run-b") == []
        # 拿 B 的 object_key 用 A 的上下文读 → 必须失败
        try:
            read_artifact(ca, "run-b/artifacts/001-code.json")
            out["cross_tenant_artifact_blocked"] = False
        except (FileNotFoundError, TenantError):
            out["cross_tenant_artifact_blocked"] = True

        # 7. 历史隔离
        append_history(ca, {"task": "q1", "verdict": "pass"})
        append_history(cb, {"task": "q2", "verdict": "fail"})
        ha = read_history(ca)
        out["history_isolated"] = len(ha) == 1 and ha[0]["task"] == "q1" and all(r.get("tenant_id") == ta for r in ha)

        # 8. 审计隔离
        I.audit(ca, "accept", "q1")
        I.audit(cb, "accept", "q2")
        aa = I.audit_rows(ca)
        out["audit_isolated"] = len(aa) == 1 and aa[0]["target"] == "q1"

        # 清理
        with I._LOCK, I._db() as c:
            for t in (ta, tb):
                c.execute("DELETE FROM runs WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM audit WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM sessions WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM users WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM tenants WHERE tenant_id=?", (t,))
        for t in (ta, tb):
            d = ROOT / "out" / "tenants" / t
            if d.is_dir():
                import shutil

                shutil.rmtree(d, ignore_errors=True)
        out["cleaned"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    out["ok"] = all(v for k, v in out.items() if isinstance(v, bool))
    return out


# ------------------------------------------------------------ 候选版与归属 ---
def _safe_seg(raw: str, label: str) -> str:
    s = (raw or "").strip()
    if not s or "/" in s or "\\" in s or ".." in s:
        raise TenantError(f"非法 {label}：{raw!r}")
    return s


def save_candidate(
    ctx: I.Context,
    run_id: str,
    project_id: str,
    *,
    content: str,
    base_sha256: str = "",
    bundle_sha256: str = "",
    spec_sha256: str = "",
    filename: str = "agent.st",
) -> Path:
    """按运行保存候选版至 `out/tenants/<tenant>/candidates/<project>/<run_id>/` 并登记 candidates 表（阶段 2.1）。"""
    import time as _time
    import verdict as _V

    I.init_db()
    safe_proj = _safe_seg(project_id, "project_id")
    safe_run = _safe_seg(run_id, "run_id")
    cand_dir = tenant_path(ctx, "candidates", safe_proj, safe_run)
    cand_dir.mkdir(parents=True, exist_ok=True)
    target = cand_dir / Path(filename).name
    target.write_text(content, encoding="utf-8")
    b_sha = bundle_sha256 or _V.sha256_text(content)
    with I._LOCK, I._db() as c:
        c.execute(
            "INSERT OR REPLACE INTO candidates("
            "run_id,project_id,tenant_id,created_by,base_sha256,bundle_sha256,spec_sha256,status,created_at"
            ") VALUES(?,?,?,?,?,?,?,'open',?)",
            (
                run_id,
                project_id,
                ctx.tenant_id,
                ctx.user_id,
                base_sha256,
                b_sha,
                spec_sha256,
                _time.time(),
            ),
        )
    return target


def list_candidates(ctx: I.Context, project_id: str, limit: int = 50) -> list[dict]:
    """按租户与工程列出候选版记录（阶段 2.1，严格隔离跨租户）。"""
    I.init_db()
    with I._db() as c:
        rows = c.execute(
            "SELECT run_id,project_id,tenant_id,created_by,base_sha256,bundle_sha256,spec_sha256,status,created_at"
            " FROM candidates WHERE tenant_id=? AND project_id=?"
            " ORDER BY created_at DESC LIMIT ?",
            (ctx.tenant_id, project_id, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]
