"""阶段 3.3 回归测试：
- COMSOL 不再默认允许整个仓库根目录（也不允许 config/）
- GK_ALLOW_LIVE 在保存配置与每次 McpManager.call() 时都强制检查
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client  # noqa: E402
from webapp import api as web_api  # noqa: E402
from webapp import identity as I  # noqa: E402


def test_33_comsol_does_not_default_allowed_roots_to_repo_root(tmp_path):
    cfg = mcp_client.McpServerConfig(
        id="comsol-stdio-mcp",
        transport="stdio",
        command=sys.executable,
        args=["tools/comsol_mcp_server.py"],
        direction="*",
        targets=["offline"],
        enabled=True,
    )
    injected = mcp_client.inject_comsol_env(cfg, bridge={}, fallback_root=tmp_path)
    assert "COMSOL_ALLOWED_ROOTS" not in injected.env, "未配置 comsol_allowed_roots 时不得默认放行整个仓库根"


def test_33_mcp_manager_call_blocks_live_mcp_when_switch_turned_off(monkeypatch):
    monkeypatch.delenv("GK_ALLOW_LIVE", raising=False)
    cfg = mcp_client.McpServerConfig(
        id="modbus-live",
        direction="plc",
        targets=["modbus"],
        enabled=True,
    )
    mgr = mcp_client.McpManager([cfg])

    class _FakeClient:
        def __init__(self, c):
            self.cfg = c

        def call_tool(self, name, args):
            return {"ok": True, "text": "SHOULD_NOT_RUN", "raw": {}}

    mgr.clients["modbus-live"] = _FakeClient(cfg)  # type: ignore[assignment]
    mgr.mounted["mcp__modbus_live__read_reg"] = mcp_client.MountedMcpTool(
        exposed_name="mcp__modbus_live__read_reg",
        server_id="modbus-live",
        remote_name="read_reg",
        description="read",
        parameters={},
    )
    res = mgr.call("mcp__modbus_live__read_reg", {})
    assert res["ok"] is False
    assert "GK_ALLOW_LIVE" in res["text"]


def test_33_mcp_config_save_blocks_enabling_live_mcp_without_switch(monkeypatch):
    monkeypatch.delenv("GK_ALLOW_LIVE", raising=False)
    ctx = I.Context("default", "admin1", "s1", is_anonymous=False, role=I.ROLE_ADMIN)
    with pytest.raises(PermissionError, match="GK_ALLOW_LIVE"):
        web_api.mcp_config_save(
            {
                "_ctx": ctx,
                "servers": [
                    {
                        "id": "openocd-mcp",
                        "transport": "stdio",
                        "command": "uvx",
                        "args": ["openocd-mcp"],
                        "direction": "embedded",
                        "targets": ["openocd"],
                        "enabled": True,
                    }
                ],
            }
        )
