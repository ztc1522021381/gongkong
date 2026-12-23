"""阶段 2.2 回归测试：启动时严格检查登录与代理配置。

先确认在当前代码上失败，再实施修复并确认通过。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import api as web_api  # noqa: E402
from webapp import identity as I  # noqa: E402
from webapp import settings as S  # noqa: E402


def test_22_typo_dsh_auth_rejected(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "requried")
    with pytest.raises(ValueError, match="off.*required"):
        I.auth_mode()
    with pytest.raises(ValueError, match="off.*required"):
        S.PlatformSettings.from_env()


def test_22_intranet_mode_lists_all_missing_settings(monkeypatch):
    monkeypatch.setenv("GK_DEPLOY_MODE", "intranet")
    monkeypatch.setenv("DSH_AUTH", "off")
    monkeypatch.delenv("DSH_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("DSH_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("GK_ALLOW_ROLE_SWITCH", "1")
    cfg = S.PlatformSettings.from_env()
    with pytest.raises(PermissionError) as exc:
        cfg.validate_for_listen("127.0.0.1")
    msg = str(exc.value)
    assert "DSH_AUTH=required" in msg
    assert "DSH_ALLOWED_HOSTS" in msg
    assert "DSH_TRUSTED_PROXIES" in msg
    assert "GK_ALLOW_ROLE_SWITCH" in msg


def test_22_extra_allowed_host_without_auth_rejected(monkeypatch):
    monkeypatch.setenv("GK_DEPLOY_MODE", "local")
    monkeypatch.setenv("DSH_AUTH", "off")
    monkeypatch.setenv("DSH_ALLOWED_HOSTS", "plc.internal")
    cfg = S.PlatformSettings.from_env()
    with pytest.raises(PermissionError, match="DSH_AUTH=required"):
        cfg.validate_for_listen("127.0.0.1")


def test_22_trusted_proxy_client_ip_and_three_tier_rate_limit():
    cfg = S.PlatformSettings(trusted_proxies=("127.0.0.1", "10.0.0.1"))
    # 直连方在名单里 → 取最右边不在名单里的 IP
    assert cfg.resolve_client_ip("127.0.0.1", "1.2.3.4, 198.51.100.7, 10.0.0.1") == "198.51.100.7"
    # 直连方不在名单里 → 忽略伪造的 X-Forwarded-For
    assert cfg.resolve_client_ip("203.0.113.9", "1.2.3.4") == "203.0.113.9"

    # 三档限速：同一来源输错 5 次，另一个来源访问同一用户不应被锁
    web_api._LOGIN_FAILS.clear()
    for _ in range(5):
        web_api._record_login_fail_tiers("default", "alice", "10.1.1.1")
    with pytest.raises(PermissionError):
        web_api._check_login_rate_tiers("default", "alice", "10.1.1.1")
    # 另一来源 10.1.1.2 仍可正常尝试
    web_api._check_login_rate_tiers("default", "alice", "10.1.1.2")
    web_api._LOGIN_FAILS.clear()
