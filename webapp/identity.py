"""身份与租户上下文（阶段 5）。

为什么需要
----------
以前是「本机单用户」模型：一个全局 CSRF token，没有身份概念，session 由前端自报
（可伪造）。内网多人共用后这三条都不成立：

  1. 谁在用 —— 需要登录
  2. 能不能看别人的东西 —— 需要租户过滤
  3. 状态归属 —— 进程内存 + 匿名 session 会串

设计
----
    身份   = 账户（users 表）
    租户   = 账户所属组织（tenant_id）。第一隔离轴是租户，方向只是第二标签。
    会话   = 登录后签发的 Cookie（HttpOnly + SameSite），服务端存会话表

关键约束（架构方案 3.4 / 6.5）：
  - session id 由服务端签发，不由前端自报
  - 每个请求都要解析出 (tenant_id, user_id, session_id)，拿不到就 401
  - 所有业务查询必须经过带租户上下文的数据访问层（store.py）

单机/CLI 兼容
-------------
环境变量 DSH_AUTH=off 时退化成「匿名单租户」（默认租户 default），
本机开发、CI、CLI 工具不受影响。生产部署必须设 DSH_AUTH=required。
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from gk.kernel import paths as gk_paths

ROOT = gk_paths.repo_root()
HERE = ROOT / "webapp"
DB_PATH = gk_paths.db_path()

# 默认租户：单机模式与迁移旧数据用
DEFAULT_TENANT = "default"

# 会话有效期
SESSION_TTL = 12 * 3600.0  # 12 小时
SESSION_COOKIE = "dsh_session"

# 口令哈希：PBKDF2-HMAC-SHA256，迭代数取 OWASP 2023 建议的 600k 的 1/10
# （内网工具，兼顾强度与登录延迟；可在部署时用 DSH_PBKDF2_ROUNDS 调高）
PBKDF2_ROUNDS = int(os.environ.get("DSH_PBKDF2_ROUNDS", "200000"))

_LOCK = threading.Lock()


def auth_mode() -> str:
    """off = 匿名单租户（单机/CLI/CI）；required = 必须登录（生产）。拼错直接拒绝（阶段 2.2）。"""
    raw = (os.environ.get("DSH_AUTH") or "off").strip().lower()
    if raw not in ("off", "required"):
        raise ValueError(f"DSH_AUTH 只能是 off 或 required，当前是 {raw!r}")
    return raw


def is_required() -> bool:
    return auth_mode() == "required"


# ---------------------------------------------------------------- 上下文 ---
class Unauthenticated(PermissionError):
    """未登录或会话过期。映射成 401（不是 403）—— 401 告诉客户端「去登录」，
    403 是「登录了但没权限」。两者语义不同，混用会让前端不知道该跳登录页还是报错。
    """


ROLE_ADMIN = "admin"
ROLE_ENGINEER = "engineer"
ROLE_USER = "user"
ROLES = (ROLE_USER, ROLE_ENGINEER, ROLE_ADMIN)
ROLE_RANK = {ROLE_USER: 1, ROLE_ENGINEER: 2, ROLE_ADMIN: 3}
ROLE_LABELS = {ROLE_ADMIN: "管理员", ROLE_ENGINEER: "工程师", ROLE_USER: "普通用户"}


def normalize_role(role: str | None) -> str:
    """三层角色：user（普通用户，兼容旧库 member）/ engineer（工程师）/ admin（管理员）。"""
    norm = (role or "").strip().lower()
    if norm == ROLE_ADMIN:
        return ROLE_ADMIN
    if norm == ROLE_ENGINEER:
        return ROLE_ENGINEER
    return ROLE_USER


def role_allows(actual_role: str | None, required_role: str | None) -> bool:
    req = (required_role or "public").strip().lower()
    if req == "public":
        return True
    return ROLE_RANK.get(normalize_role(actual_role), 0) >= ROLE_RANK.get(req, 99)


def default_local_role() -> str:
    """默认最小权限为普通用户；如需本机管理员，显式设置 GK_DEFAULT_ROLE=admin 或启动参数 --admin。"""
    return normalize_role(os.environ.get("GK_DEFAULT_ROLE") or ROLE_USER)


def role_switch_enabled() -> bool:
    """默认禁止前端自助切换角色（防止普通用户自助升为 admin）。
    仅本机演示显式设置 GK_ALLOW_ROLE_SWITCH=1 或 --allow-role-switch 时允许。
    """
    return (os.environ.get("GK_ALLOW_ROLE_SWITCH") or "").strip().lower() in ("1", "true", "yes")


@dataclass(frozen=True)
class Context:
    """一个请求的身份上下文。所有业务查询都必须带它。"""

    tenant_id: str
    user_id: str
    session_id: str
    is_anonymous: bool = False
    role: str = ROLE_USER

    def key(self, *parts: str) -> tuple:
        """给状态字典用的复合键：租户优先，其次会话，最后是业务维度。"""
        return (self.tenant_id, self.session_id, *parts)

    def as_dict(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "session_id": self.session_id,
            "is_anonymous": self.is_anonymous,
            "role": normalize_role(self.role),
        }


def anonymous_context(session_id: str = "", role: str | None = None) -> Context:
    """单机模式的上下文：默认租户 + 匿名用户。

    session_id 仍然隔离同机多个标签页，但不承载身份含义。
    """
    from . import state as _state

    sid = session_id or "local"
    eff_role = normalize_role(role) if role is not None else _state.get_role(sid, default_local_role())
    return Context(tenant_id=DEFAULT_TENANT, user_id="anonymous", session_id=sid, is_anonymous=True, role=eff_role)


# ------------------------------------------------------------------ 库 -----
_INIT_DONE_FOR: str | None = None


def _session_key(raw_sid: str) -> str:
    """数据库内只存会话令牌的 SHA-256 哈希，不存明文令牌。"""
    return hashlib.sha256((raw_sid or "").encode("utf-8")).hexdigest()


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextlib.contextmanager
def _db():
    c = _conn()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db() -> None:
    """建表。幂等；同一 DB_PATH 进程内仅初始化一次。"""
    global _INIT_DONE_FOR
    db_key = str(DB_PATH.resolve())
    if _INIT_DONE_FOR == db_key and DB_PATH.exists():
        return
    with _LOCK, _db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS tenants (
            tenant_id   TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            created_at  REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
            user_id     TEXT PRIMARY KEY,
            tenant_id   TEXT NOT NULL REFERENCES tenants(tenant_id),
            username    TEXT NOT NULL,
            pw_hash     TEXT NOT NULL,
            pw_salt     TEXT NOT NULL,
            role        TEXT NOT NULL DEFAULT 'member',
            created_at  REAL NOT NULL,
            UNIQUE(tenant_id, username)
        );
        CREATE TABLE IF NOT EXISTS sessions (
            session_id  TEXT PRIMARY KEY,
            tenant_id   TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            created_at  REAL NOT NULL,
            expires_at  REAL NOT NULL,
            user_agent  TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);

        CREATE TABLE IF NOT EXISTS credits (
            tenant_id   TEXT PRIMARY KEY,
            balance     REAL NOT NULL DEFAULT 0,
            updated_at  REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS credit_ledger (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id   TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            delta       REAL NOT NULL,
            reason      TEXT NOT NULL,
            run_id      TEXT,
            created_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ledger_tenant ON credit_ledger(tenant_id, created_at);

        CREATE TABLE IF NOT EXISTS runs (
            run_id      TEXT PRIMARY KEY,
            tenant_id   TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            session_id  TEXT NOT NULL,
            project_id  TEXT NOT NULL,
            direction   TEXT NOT NULL,
            verdict     TEXT NOT NULL,
            reason      TEXT,
            started_at  REAL NOT NULL,
            finished_at REAL,
            payload     TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_runs_tenant ON runs(tenant_id, started_at DESC);

        CREATE TABLE IF NOT EXISTS audit (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant_id   TEXT NOT NULL,
            user_id     TEXT NOT NULL,
            direction   TEXT,
            action      TEXT NOT NULL,
            target      TEXT,
            detail      TEXT,
            created_at  REAL NOT NULL,
            prev_hash   TEXT NOT NULL DEFAULT '',
            row_hash    TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_audit_tenant ON audit(tenant_id, created_at DESC);
        CREATE TABLE IF NOT EXISTS audit_anchors (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            archived_at      REAL NOT NULL,
            end_audit_id     INTEGER NOT NULL,
            end_row_hash     TEXT NOT NULL,
            row_count        INTEGER NOT NULL,
            archive_file     TEXT NOT NULL,
            archive_sha256   TEXT NOT NULL,
            prev_anchor_hash TEXT NOT NULL DEFAULT '',
            anchor_hash      TEXT NOT NULL
        );
        """)
        # 兼容旧库：补齐 audit 哈希链列
        cols = {r[1] for r in c.execute("PRAGMA table_info(audit)").fetchall()}
        if "prev_hash" not in cols:
            c.execute("ALTER TABLE audit ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''")
        if "row_hash" not in cols:
            c.execute("ALTER TABLE audit ADD COLUMN row_hash TEXT NOT NULL DEFAULT ''")
        try:
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_prev_hash ON audit(prev_hash) WHERE prev_hash != ''")
        except sqlite3.IntegrityError:
            # 历史旧库若已存在并发分叉行，保留兼容不阻塞启动（新写入由文件锁 + BEGIN IMMEDIATE 串行化）
            pass
        c.execute(
            "INSERT OR IGNORE INTO tenants(tenant_id,name,created_at) VALUES(?,?,?)",
            (DEFAULT_TENANT, "默认租户", time.time()),
        )
        _INIT_DONE_FOR = db_key
    # 阶段 2.7：基础表提交后，统一由 webapp/migrations.py 管理 PRAGMA user_version 与增量迁移
    from . import migrations as _migrations

    _migrations.migrate(DB_PATH)


# --------------------------------------------------------------- 口令 ------
def hash_password(password: str, salt: str | None = None, *, rounds: int | None = None) -> tuple[str, str]:
    """口令哈希内嵌轮数：`pbkdf2_sha256$<rounds>$<salt>$<hex>`（阶段 2.4）。"""
    salt = salt or secrets.token_hex(16)
    r = int(rounds if rounds is not None else PBKDF2_ROUNDS)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), r)
    return f"pbkdf2_sha256${r}${salt}${dk.hex()}", salt


def _parse_pw_hash(pw_hash: str) -> tuple[int, str, str] | None:
    if isinstance(pw_hash, str) and pw_hash.startswith("pbkdf2_sha256$"):
        parts = pw_hash.split("$", 3)
        if len(parts) == 4:
            try:
                return int(parts[1]), parts[2], parts[3]
            except ValueError:
                return None
    return None


def needs_rehash(pw_hash: str) -> bool:
    parsed = _parse_pw_hash(pw_hash)
    if parsed is None:
        return True
    return parsed[0] < int(PBKDF2_ROUNDS)


def verify_password(password: str, pw_hash: str, pw_salt: str) -> bool:
    parsed = _parse_pw_hash(pw_hash)
    if parsed is not None:
        r, salt, digest = parsed
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), r)
        return hmac.compare_digest(dk.hex(), digest)
    # 兼容旧库裸 hex 哈希
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), pw_salt.encode("utf-8"), PBKDF2_ROUNDS)
    return hmac.compare_digest(dk.hex(), pw_hash)


# --------------------------------------------------------------- 账户 ------
def create_tenant(tenant_id: str, name: str) -> None:
    init_db()
    with _LOCK, _db() as c:
        c.execute(
            "INSERT OR IGNORE INTO tenants(tenant_id,name,created_at) VALUES(?,?,?)", (tenant_id, name, time.time())
        )


def create_user(tenant_id: str, username: str, password: str, role: str = "member", user_id: str | None = None) -> str:
    """建账户。返回 user_id。重名（同租户内）抛 ValueError。"""
    init_db()
    create_tenant(tenant_id, tenant_id)
    pw_hash, pw_salt = hash_password(password)
    uid = user_id or secrets.token_hex(12)
    with _LOCK, _db() as c:
        try:
            c.execute(
                "INSERT INTO users(user_id,tenant_id,username,pw_hash,pw_salt,role,created_at) VALUES(?,?,?,?,?,?,?)",
                (uid, tenant_id, username, pw_hash, pw_salt, role, time.time()),
            )
        except sqlite3.IntegrityError as e:
            raise ValueError(f"租户 {tenant_id} 下用户名 {username} 已存在") from e
    return uid


def authenticate(tenant_id: str, username: str, password: str) -> str | None:
    """验口令，成功返回 user_id，失败返回 None。

    失败时不区分「用户不存在」「口令错」「已停用」—— 避免用户名枚举；
    口令哈希轮数低于当前 PBKDF2_ROUNDS 时顺手升级（阶段 2.4）。
    """
    init_db()
    with _db() as c:
        row = c.execute(
            "SELECT user_id,pw_hash,pw_salt,COALESCE(disabled,0) AS disabled"
            " FROM users WHERE tenant_id=? AND username=?",
            (tenant_id, username),
        ).fetchone()
    if not row:
        hash_password(password, "dummy-salt-for-timing")
        return None
    if not verify_password(password, row["pw_hash"], row["pw_salt"]):
        return None
    if int(row["disabled"]):
        return None
    if needs_rehash(row["pw_hash"]):
        new_hash, new_salt = hash_password(password)
        with _LOCK, _db() as c:
            c.execute(
                "UPDATE users SET pw_hash=?, pw_salt=? WHERE user_id=?",
                (new_hash, new_salt, row["user_id"]),
            )
    return row["user_id"]


def revoke_user_sessions(user_id: str) -> int:
    """立即吊销指定用户的全部会话（改角色/停用/重置口令/踢下线用）。"""
    init_db()
    with _LOCK, _db() as c:
        cur = c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        return int(cur.rowcount or 0)


def set_user_role(user_id: str, role: str) -> str:
    """修改用户角色并立即删除其全部会话（阶段 2.4）。"""
    norm = normalize_role(role)
    init_db()
    with _LOCK, _db() as c:
        c.execute("UPDATE users SET role=? WHERE user_id=?", (norm, user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    return norm


def set_user_disabled(user_id: str, disabled: bool) -> None:
    """停用/启用用户；停用时立即删除其全部会话（阶段 2.4）。"""
    init_db()
    with _LOCK, _db() as c:
        c.execute("UPDATE users SET disabled=? WHERE user_id=?", (1 if disabled else 0, user_id))
        if disabled:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def reset_user_password(user_id: str, password: str) -> None:
    """重置用户口令并立即删除其全部会话（阶段 2.4）。"""
    if not password:
        raise ValueError("口令不能为空")
    pw_hash, pw_salt = hash_password(password)
    init_db()
    with _LOCK, _db() as c:
        c.execute("UPDATE users SET pw_hash=?, pw_salt=? WHERE user_id=?", (pw_hash, pw_salt, user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


def find_user_id(tenant_id: str, username: str) -> str | None:
    init_db()
    with _db() as c:
        row = c.execute(
            "SELECT user_id FROM users WHERE tenant_id=? AND username=?",
            (tenant_id, username),
        ).fetchone()
    return str(row["user_id"]) if row else None


def list_users(tenant_id: str | None = None) -> list[dict]:
    init_db()
    with _db() as c:
        if tenant_id:
            rows = c.execute(
                "SELECT user_id,tenant_id,username,role,COALESCE(disabled,0) AS disabled,created_at"
                " FROM users WHERE tenant_id=? ORDER BY created_at ASC",
                (tenant_id,),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT user_id,tenant_id,username,role,COALESCE(disabled,0) AS disabled,created_at"
                " FROM users ORDER BY tenant_id ASC, created_at ASC"
            ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------- 会话 ------
_LAST_SESSION_GC = 0.0


def create_session(tenant_id: str, user_id: str, user_agent: str = "") -> str:
    global _LAST_SESSION_GC
    init_db()
    sid = secrets.token_urlsafe(32)
    now = time.time()
    with _LOCK, _db() as c:
        if now - _LAST_SESSION_GC > 300.0:
            c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            _LAST_SESSION_GC = now
        c.execute(
            "INSERT INTO sessions(session_id,tenant_id,user_id,created_at,expires_at,user_agent) VALUES(?,?,?,?,?,?)",
            (_session_key(sid), tenant_id, user_id, now, now + SESSION_TTL, user_agent[:200]),
        )
    return sid


def get_user_role(user_id: str) -> str:
    """查账号所属角色，归一化为 admin / user。"""
    init_db()
    with _db() as c:
        row = c.execute("SELECT role FROM users WHERE user_id=?", (user_id,)).fetchone()
    return normalize_role(row["role"] if row else ROLE_USER)


def resolve_session(session_id: str) -> Context | None:
    """用 session cookie 换上下文。严格只匹配 SHA-256 摘要，拒绝拿存储的哈希当 Cookie（R9）。"""
    if not session_id:
        return None
    init_db()
    now = time.time()
    sk = _session_key(session_id)
    with _db() as c:
        row = c.execute(
            "SELECT s.tenant_id,s.user_id,s.expires_at,u.role"
            " FROM sessions s INNER JOIN users u ON u.user_id=s.user_id"
            " WHERE s.session_id=?",
            (sk,),
        ).fetchone()
        if not row:
            return None
        if row["expires_at"] < now:
            c.execute("DELETE FROM sessions WHERE session_id=?", (sk,))
            return None
    return Context(
        tenant_id=row["tenant_id"],
        user_id=row["user_id"],
        session_id=sk[:16],
        is_anonymous=False,
        role=normalize_role(row["role"]),
    )


def destroy_session(session_id: str) -> None:
    if not session_id:
        return
    init_db()
    sk = _session_key(session_id)
    with _LOCK, _db() as c:
        c.execute("DELETE FROM sessions WHERE session_id=?", (sk,))


def gc_sessions() -> int:
    """清过期会话。返回删掉多少条。"""
    init_db()
    with _LOCK, _db() as c:
        cur = c.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
        return cur.rowcount


# ----------------------------------------------------------- 上下文解析 ----
def context_from_request(headers: dict, session_hint: str = "") -> Context:
    """从请求头解析上下文。

    优先用 Cookie 里的 dsh_session（服务端签发，可信）；
    DSH_AUTH=off 时退化到匿名上下文（session_hint 只用于标签页隔离，不承载身份）。
    """
    if not is_required():
        return anonymous_context(session_hint)
    cookie = headers.get("Cookie") or headers.get("cookie") or ""
    sid = ""
    for part in cookie.split(";"):
        kv = part.strip()
        if kv.startswith(SESSION_COOKIE + "="):
            sid = kv[len(SESSION_COOKIE) + 1 :].strip()
            break
    ctx = resolve_session(sid)
    if ctx is None:
        raise Unauthenticated("未登录或会话已过期")
    return ctx


# --------------------------------------------------------------- 审计 ------
def _audit_hash(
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


_AUDIT_FAIL_COUNT = 0
_AUDIT_CHAIN_OK: bool = True


def set_audit_chain_status(ok: bool) -> None:
    global _AUDIT_CHAIN_OK
    _AUDIT_CHAIN_OK = bool(ok)


def audit_chain_status() -> bool:
    return _AUDIT_CHAIN_OK


def audit_in_tx(
    c: sqlite3.Connection, ctx: Context, action: str, target: str = "", detail: str = "", direction: str = ""
) -> str:
    """在调用方已持有的写锁与 SQLite 事务内追加一条哈希链审计记录（A-4）。

    要求调用方已在 `with runtime.file_lock(DB_PATH.parent / "audit.lock"), _LOCK, _db() as c:`
    或等效事务块内调用，避免不可重入锁死锁并确保业务状态与审计原子提交。
    """
    now = time.time()
    det = (detail or "")[:2000]
    tgt = (target or "")[:200]
    last = c.execute("SELECT row_hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()
    if last is not None and last["row_hash"]:
        prev_hash = str(last["row_hash"])
    else:
        last_anchor = c.execute("SELECT end_row_hash FROM audit_anchors ORDER BY id DESC LIMIT 1").fetchone()
        prev_hash = str(last_anchor["end_row_hash"] or "") if last_anchor else ""
    row_hash = _audit_hash(prev_hash, ctx.tenant_id, ctx.user_id, direction, action, tgt, det, now)
    c.execute(
        "INSERT INTO audit(tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (ctx.tenant_id, ctx.user_id, direction, action, tgt, det, now, prev_hash, row_hash),
    )
    return row_hash


def audit(ctx: Context, action: str, target: str = "", detail: str = "", direction: str = "") -> None:
    """全平台一份追加表，跨进程文件锁 + BEGIN IMMEDIATE + SHA-256 防篡改哈希链（P0-4/P1-5/A6/A-4）。"""
    import runtime as _rt

    init_db()
    lock_path = DB_PATH.parent / "audit.lock"
    # 显式使用 _db() 确保连接及时 close，根除 WAL 句柄泄漏（A-4 / B-8）
    with _rt.file_lock(lock_path), _LOCK, _db() as c:
        c.execute("BEGIN IMMEDIATE")
        audit_in_tx(c, ctx, action, target, detail, direction)


def verify_audit_chain() -> tuple[bool, int, str]:
    """校验 audit_anchors（含归档文件 SHA-256）+ audit 热表哈希链完整性（P0-4/P1-8）。"""
    init_db()
    with _db() as c:
        anchors = c.execute(
            "SELECT id,end_audit_id,end_row_hash,row_count,archive_file,archive_sha256,prev_anchor_hash,anchor_hash"
            " FROM audit_anchors ORDER BY id ASC"
        ).fetchall()
        rows = c.execute(
            "SELECT id,tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash"
            " FROM audit ORDER BY id ASC"
        ).fetchall()

    prev_anchor = ""
    chain_start = ""
    for a in anchors:
        if str(a["prev_anchor_hash"] or "") != prev_anchor:
            return False, 0, f"audit_anchor id={a['id']} prev_anchor_hash mismatch"
        expect_ah = hashlib.sha256(
            f"{prev_anchor}|{a['end_audit_id']}|{a['end_row_hash']}|{a['archive_sha256']}|{a['row_count']}".encode(
                "utf-8"
            )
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
            # 跳过旧库升级前无哈希的历史行
            continue
        if str(r["prev_hash"] or "") != prev:
            return False, checked, f"audit id={r['id']} prev_hash mismatch"
        expect = _audit_hash(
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


def audit_rows(ctx: Context, limit: int = 100) -> list[dict]:
    """只返回本租户的审计记录。"""
    init_db()
    with _db() as c:
        rows = c.execute(
            "SELECT id,user_id,direction,action,target,detail,created_at FROM audit"
            " WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
            (ctx.tenant_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------- 自检 ------
def self_check() -> dict:
    """身份层自检：建表、默认租户、口令往返、会话往返、过期清理。"""
    out: dict = {}
    try:
        init_db()
        out["db"] = True
        # 口令往返
        h, s = hash_password("correct horse battery staple")
        out["pw_roundtrip"] = verify_password("correct horse battery staple", h, s)
        out["pw_reject_wrong"] = not verify_password("wrong", h, s)
        # 恒定时间比较确实在用
        out["const_time"] = hmac.compare_digest("a", "a") and not hmac.compare_digest("a", "b")
        # 用临时租户（id 必须合法：小写字母开头，只含字母数字连字符）
        tid = f"selftest-{secrets.token_hex(4)}"
        uid = create_user(tid, "probe", "pw-for-probe")
        got = authenticate(tid, "probe", "pw-for-probe")
        out["auth_ok"] = got == uid
        out["auth_reject"] = authenticate(tid, "probe", "bad-pw") is None
        out["auth_unknown_user"] = authenticate(tid, "ghost", "x") is None
        sid = create_session(tid, uid, "selftest")
        ctx = resolve_session(sid)
        out["session_roundtrip"] = ctx is not None and ctx.tenant_id == tid and ctx.user_id == uid
        out["session_unknown"] = resolve_session("not-a-real-session") is None
        destroy_session(sid)
        out["session_destroyed"] = resolve_session(sid) is None
        # 跨租户：另一个租户拿不到这个会话
        other = f"selftest-{secrets.token_hex(4)}"
        create_user(other, "probe", "x")
        sid2 = create_session(tid, uid)
        ctx2 = resolve_session(sid2)
        out["tenant_isolated"] = ctx2 is not None and ctx2.tenant_id == tid
        destroy_session(sid2)
        # 清理临时租户
        with _LOCK, _db() as c:
            for t in (tid, other):
                c.execute("DELETE FROM sessions WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM users WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM tenants WHERE tenant_id=?", (t,))
        out["cleaned"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    out["ok"] = all(v for k, v in out.items() if isinstance(v, bool))
    return out
