"""两层权限（admin 管理员 / user 普通用户）单元测试。"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import api, identity, server, state  # noqa: E402


def test_role_normalization():
    assert identity.normalize_role("admin") == "admin"
    assert identity.normalize_role("ADMIN") == "admin"
    assert identity.normalize_role("member") == "user"
    assert identity.normalize_role("user") == "user"
    assert identity.normalize_role("") == "user"
    assert identity.normalize_role(None) == "user"


def test_local_mode_role_switch_and_admin_guard(monkeypatch):
    monkeypatch.delenv("DSH_AUTH", raising=False)
    sid = "perm-local-sid"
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
    state._SESSION_ROLES.pop(sid, None)


def test_http_admin_route_blocks_ordinary_user(tmp_path, monkeypatch):
    monkeypatch.delenv("DSH_AUTH", raising=False)
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = srv.server_address[1]
    import threading

    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        headers = {
            "Host": f"127.0.0.1:{port}",
            "Origin": base,
            "Content-Type": "application/json",
            "X-CSRF-Token": server.TOKEN,
        }
        sid = "http-perm-test"

        def post(path, payload):
            req = urllib.request.Request(
                base + path,
                data=json.dumps({"session": sid, **payload}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            return urllib.request.urlopen(req, timeout=5)

        # 切为普通用户
        with post("/api/auth/role", {"role": "user"}) as r:
            assert json.loads(r.read())["role"] == "user"

        # 管理员写接口必须返回 403
        for admin_path in ("/api/faults/clear", "/api/llm/config/reset", "/api/project/delete"):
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
