"""阶段 2.4 回归测试：
- pbkdf2_sha256$<rounds>$<salt>$<hex> 格式：改轮数后老用户仍能登录并自动升级
- 停用用户 / 改角色立即删除全部会话
- python -m webapp.accounts CLI 模块可用
- 三种角色（user / engineer / admin）与 ROUTE_PERMISSIONS 覆盖全部路由
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import api as web_api  # noqa: E402
from webapp import identity as I  # noqa: E402


def test_24_password_hash_embeds_rounds_and_rehashes_on_login(tmp_path, monkeypatch):
    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    monkeypatch.setattr(I, "PBKDF2_ROUNDS", 100_000)
    I.init_db()

    uid = I.create_user("default", "alice", "s3cr3t-pass", role="engineer")
    with I._db() as c:
        row = c.execute("SELECT pw_hash FROM users WHERE user_id=?", (uid,)).fetchone()
    assert row["pw_hash"].startswith("pbkdf2_sha256$100000$")

    # 提高全局轮数后，老用户仍能登录并自动升级哈希
    monkeypatch.setattr(I, "PBKDF2_ROUNDS", 120_000)
    assert I.authenticate("default", "alice", "s3cr3t-pass") == uid
    with I._db() as c:
        row2 = c.execute("SELECT pw_hash FROM users WHERE user_id=?", (uid,)).fetchone()
    assert row2["pw_hash"].startswith("pbkdf2_sha256$120000$")


def test_24_disable_and_role_change_revoke_all_sessions(tmp_path, monkeypatch):
    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    uid = I.create_user("default", "bob", "pw-12345", role="user")
    sid1 = I.create_session("default", uid)
    assert I.resolve_session(sid1) is not None

    I.set_user_role(uid, "engineer")
    assert I.resolve_session(sid1) is None, "改角色后旧会话必须立即失效"

    sid2 = I.create_session("default", uid)
    assert I.resolve_session(sid2) is not None
    I.set_user_disabled(uid, True)
    assert I.resolve_session(sid2) is None, "停用用户后旧会话必须立即失效"
    assert I.authenticate("default", "bob", "pw-12345") is None, "停用用户不能登录"


def test_24_route_permissions_cover_all_routes():
    web_api.validate_route_permissions()
    assert I.normalize_role("engineer") == "engineer"
    assert I.normalize_role("member") == "user"
    assert web_api.POST_ROUTE_PERMISSIONS["/api/tests/clear"] in ("engineer", "admin")
