"""Tests for A2: breaking the five reverse imports into webapp/web."""

from __future__ import annotations

import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_drill_py_removed():
    assert not (ROOT / "drill.py").exists()


def test_plugins_toggle_requires_audit_callback_when_ctx_given(tmp_path):
    import plugins

    with pytest.raises(ValueError, match="audit"):
        plugins.toggle_plugin(tmp_path, "demo-dap", True, audit_ctx=object())


def test_mcp_manager_denies_approval_required_tool_without_approvals_service(monkeypatch):
    import mcp_client

    monkeypatch.setenv("GK_ALLOW_LIVE", "1")
    cfg = mcp_client.McpServerConfig(
        id="demo",
        transport="stdio",
        command="python",
        args=[],
        enabled=True,
        direction="plc",
        allowed_tools=["danger_write"],
    )
    mgr = mcp_client.McpManager([cfg], strict_allowlist=False)

    class _FakeClient:
        def __init__(self, c):
            self.cfg = c

        def call_tool(self, name, args):
            raise AssertionError("must not call remote tool without approvals service")

    mgr.clients["demo"] = _FakeClient(cfg)
    mgr.mounted["mcp__demo__danger_write"] = mcp_client.MountedMcpTool(
        exposed_name="mcp__demo__danger_write",
        server_id="demo",
        remote_name="danger_write",
        description="write register",
        parameters={},
    )
    res = mgr.call("mcp__demo__danger_write", {"addr": 1})
    assert res["ok"] is False
    assert "未配置审批服务" in res["text"]


def test_embedded_toolbox_omits_cubeprog_flash_without_approvals(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "desktop_bridge_a2",
        ROOT / "directions" / "embedded" / "desktop_bridge.py",
    )
    desktop_bridge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(desktop_bridge)

    box = desktop_bridge.build_embedded_toolbox(
        tmp_path,
        root_dir=tmp_path,
        bridge_cfg={"enabled": True, "allowed_roots": [str(tmp_path)], "allow_flash": True},
    )
    cube_tool = box.tools["cube_cli"]
    actions = cube_tool.parameters["properties"]["action"]["enum"]
    assert "cubeprog_flash" not in actions
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x00\x01")
    res = cube_tool.fn(action="cubeprog_flash", path=str(fw))
    assert res.ok is False
    assert "未注入审批服务" in res.content


def test_no_webapp_imports_in_a2_targets():
    for rel in ("registry.py", "mcp_client.py", "plugins.py", "directions/embedded/desktop_bridge.py"):
        src = (ROOT / rel).read_text(encoding="utf-8")
        assert "from webapp" not in src, f"{rel} still imports from webapp"
        assert "import webapp" not in src, f"{rel} still imports webapp"
