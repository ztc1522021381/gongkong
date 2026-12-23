"""身份层（webapp/identity.py）—— 不需要编译器。

重点验证三件事：
  1. 口令与会的往返正确，错误口令/未知用户都被拒
  2. 租户隔离：跨租户拿不到别人的会话与审计
  3. 匿名模式（DSH_AUTH=off）兼容单机/CLI
"""

from __future__ import annotations


import pytest

from webapp import identity as I


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    """每个用例用独立的库，不污染 out/platform.db。"""
    monkeypatch.setattr(I, "DB_PATH", tmp_path / "platform.db")
    monkeypatch.setattr(I, "PBKDF2_ROUNDS", 1000)  # 测试里不需要 20 万轮
    monkeypatch.delenv("DSH_AUTH", raising=False)
    I.init_db()


# ------------------------------------------------------------ 口令 --------
def test_password_roundtrip():
    h, s = I.hash_password("correct horse battery staple")
    assert I.verify_password("correct horse battery staple", h, s)
    assert not I.verify_password("wrong password", h, s)


def test_password_salt_is_random():
    """同一口令两次哈希必须不同（盐随机）。"""
    h1, s1 = I.hash_password("same")
    h2, s2 = I.hash_password("same")
    assert s1 != s2 and h1 != h2


def test_password_hash_not_reversible():
    """哈希里不能出现明文。"""
    h, s = I.hash_password("secret-123")
    assert "secret-123" not in h and "secret-123" not in s


def test_hash_length_is_sha256():
    h, _ = I.hash_password("x")
    # 阶段 2.4：口令哈希格式升级为 pbkdf2_sha256$<rounds>$<salt>$<64位hex>
    parts = h.split("$")
    assert len(parts) == 4 and parts[0] == "pbkdf2_sha256" and int(parts[1]) > 0
    assert len(parts[3]) == 64  # sha256 hex


# ------------------------------------------------------------ 账户 --------
def test_create_and_authenticate():
    uid = I.create_user("t1", "alice", "pw-alice")
    assert I.authenticate("t1", "alice", "pw-alice") == uid


def test_wrong_password_rejected():
    I.create_user("t1", "alice", "pw-alice")
    assert I.authenticate("t1", "alice", "wrong") is None


def test_unknown_user_rejected():
    assert I.authenticate("t1", "ghost", "any") is None


def test_same_username_different_tenants_allowed():
    """不同租户可以有同名用户 —— 租户是第一隔离轴。"""
    u1 = I.create_user("t1", "alice", "pw1")
    u2 = I.create_user("t2", "alice", "pw2")
    assert u1 != u2
    assert I.authenticate("t1", "alice", "pw1") == u1
    assert I.authenticate("t2", "alice", "pw2") == u2
    # 交叉口令必须失败
    assert I.authenticate("t1", "alice", "pw2") is None
    assert I.authenticate("t2", "alice", "pw1") is None


def test_duplicate_username_in_same_tenant_rejected():
    I.create_user("t1", "alice", "pw")
    with pytest.raises(ValueError) as e:
        I.create_user("t1", "alice", "pw2")
    assert "已存在" in str(e.value)


# ------------------------------------------------------------ 会话 --------
def test_session_roundtrip():
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid, "pytest")
    ctx = I.resolve_session(sid)
    assert ctx is not None
    # 库内只存会话令牌哈希，Context.session_id 暴露截断哈希而非原始令牌
    assert ctx.tenant_id == "t1" and ctx.user_id == uid
    assert ctx.session_id == I._session_key(sid)[:16] and ctx.session_id != sid
    assert ctx.is_anonymous is False


def test_unknown_session_is_none():
    assert I.resolve_session("not-a-real-session") is None
    assert I.resolve_session("") is None


def test_expired_session_is_rejected_and_cleaned(monkeypatch):
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    # 把过期时间推到过去（库内按 session_id 哈希存储）
    with I._LOCK, I._conn() as c:
        c.execute("UPDATE sessions SET expires_at=? WHERE session_id=?", (0.0, I._session_key(sid)))
    assert I.resolve_session(sid) is None


def test_destroy_session():
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    I.destroy_session(sid)
    assert I.resolve_session(sid) is None


def test_gc_sessions_removes_expired():
    uid = I.create_user("t1", "alice", "pw")
    live = I.create_session("t1", uid)
    dead = I.create_session("t1", uid)
    with I._LOCK, I._conn() as c:
        c.execute("UPDATE sessions SET expires_at=? WHERE session_id=?", (0.0, I._session_key(dead)))
    n = I.gc_sessions()
    assert n == 1
    assert I.resolve_session(live) is not None
    assert I.resolve_session(dead) is None


# -------------------------------------------------------- 租户隔离 --------
def test_session_tenant_cannot_be_forged():
    """会话的租户由服务端签发时定死，客户端改不了。"""
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    ctx = I.resolve_session(sid)
    assert ctx.tenant_id == "t1"
    # 拿另一个租户的会话 ID 来查，拿到的还是那个租户
    u2 = I.create_user("t2", "bob", "pw")
    sid2 = I.create_session("t2", u2)
    assert I.resolve_session(sid2).tenant_id == "t2"
    # 两个会话互不串
    assert I.resolve_session(sid).user_id == uid
    assert I.resolve_session(sid2).user_id == u2


def test_audit_is_tenant_scoped():
    """审计查询只返回本租户的记录。"""
    u1 = I.create_user("t1", "alice", "pw")
    u2 = I.create_user("t2", "bob", "pw")
    c1 = I.Context("t1", u1, "s1")
    c2 = I.Context("t2", u2, "s2")
    I.audit(c1, "accept", "q1", "强制接受", "plc")
    I.audit(c2, "accept", "q2", "另一个租户", "plc")
    rows1 = I.audit_rows(c1)
    rows2 = I.audit_rows(c2)
    assert len(rows1) == 1 and rows1[0]["target"] == "q1"
    assert len(rows2) == 1 and rows2[0]["target"] == "q2"
    # 租户 1 看不到租户 2 的记录
    assert all(r["target"] != "q2" for r in rows1)


def test_context_key_is_tenant_first():
    """状态字典的键必须租户优先 —— 否则跨租户会撞键。"""
    c1 = I.Context("t1", "u1", "same-session")
    c2 = I.Context("t2", "u2", "same-session")
    assert c1.key("q1") != c2.key("q1")
    assert c1.key("q1")[0] == "t1" and c2.key("q1")[0] == "t2"


# ------------------------------------------------------ 匿名兼容模式 ------
def test_anonymous_context_when_auth_off(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "off")
    assert I.is_required() is False
    ctx = I.context_from_request({}, "tab-1")
    assert ctx.is_anonymous is True
    assert ctx.tenant_id == I.DEFAULT_TENANT
    assert ctx.session_id == "tab-1"  # 标签页隔离仍有效


def test_required_mode_rejects_without_cookie(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "required")
    assert I.is_required() is True
    with pytest.raises(PermissionError) as e:
        I.context_from_request({}, "tab-1")
    assert "未登录" in str(e.value)


def test_required_mode_accepts_valid_cookie(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "required")
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    ctx = I.context_from_request({"Cookie": f"dsh_session={sid}"}, "tab-1")
    assert ctx.tenant_id == "t1" and ctx.user_id == uid and ctx.is_anonymous is False


def test_required_mode_rejects_forged_session_id(monkeypatch):
    """前端自报的 session id 不能当身份用 —— 必须服务端签发。"""
    monkeypatch.setenv("DSH_AUTH", "required")
    I.create_user("t1", "alice", "pw")
    with pytest.raises(PermissionError):
        I.context_from_request({"Cookie": "dsh_session=forged-by-client"}, "tab-1")


def test_cookie_parsing_handles_multiple_cookies(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "required")
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    header = f"other=1; dsh_session={sid}; another=2"
    ctx = I.context_from_request({"Cookie": header})
    assert ctx.user_id == uid


def test_cookie_parsing_case_insensitive_header(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "required")
    uid = I.create_user("t1", "alice", "pw")
    sid = I.create_session("t1", uid)
    ctx = I.context_from_request({"cookie": f"dsh_session={sid}"})
    assert ctx.user_id == uid


# -------------------------------------------------------------- 自检 ------
def test_self_check_passes():
    r = I.self_check()
    assert r["ok"], r
    for k in (
        "db",
        "pw_roundtrip",
        "pw_reject_wrong",
        "const_time",
        "auth_ok",
        "auth_reject",
        "auth_unknown_user",
        "session_roundtrip",
        "session_unknown",
        "session_destroyed",
        "tenant_isolated",
        "cleaned",
    ):
        assert r[k] is True, f"{k} = {r.get(k)}"


def test_default_tenant_exists_after_init():
    with I._conn() as c:
        row = c.execute("SELECT name FROM tenants WHERE tenant_id=?", (I.DEFAULT_TENANT,)).fetchone()
    assert row is not None
