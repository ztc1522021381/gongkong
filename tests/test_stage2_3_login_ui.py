"""阶段 2.3 回归测试：loginRequired 与 showBilling 解耦、401 触发 auth:expired、未知角色默认 user。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_23_account_js_separates_login_required_and_billing():
    txt = (ROOT / "web" / "js" / "account.js").read_text(encoding="utf-8")
    assert "function loginRequired()" in txt
    assert "function showBilling()" in txt
    assert "return loginRequired() || showBilling();" in txt
    assert 'AUTH.ctx.role === "admin" ? "admin" : "user"' in txt
    assert 'AUTH.ctx.role === "user" ? "user" : "admin"' not in txt
    assert 'new CustomEvent("auth:login"' in txt


def test_23_core_js_dispatches_auth_expired_on_401():
    txt = (ROOT / "web" / "js" / "core.js").read_text(encoding="utf-8")
    assert txt.count('new CustomEvent("auth:expired"') >= 2
    assert "r.status === 401" in txt


def test_23_stream_checks_identity_even_without_external_llm():
    txt = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    assert 'if identity.is_required() and (ctx is None or getattr(ctx, "is_anonymous", True)):' in txt
