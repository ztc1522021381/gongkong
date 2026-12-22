"""DSH/Cordis 风格可插拔、可升级插件内核与 WS63 星闪插件模板回归测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import plugins  # noqa: E402
import policy  # noqa: E402


def test_builtin_ws63_plugin_template_discovered_and_safe_by_default():
    found = {p.id: p for p in plugins.discover_plugins(ROOT)}
    assert "ws63-nearlink-dap" in found
    ws = found["ws63-nearlink-dap"]
    assert ws.enabled is False
    assert ws.direction == "embedded"
    assert "ws63-nearlink" in ws.targets
    assert ws.channel == "latest"
    assert policy.valid_target("embedded", "ws63-nearlink") == "ws63-nearlink"


def test_hot_toggle_does_not_mutate_manifest(tmp_path):
    pdir = tmp_path / "plugins.d" / "demo-dap"
    pdir.mkdir(parents=True)
    mf = pdir / "plugin.json"
    raw = {
        "id": "demo-dap",
        "name": "Demo DAP",
        "version": "1.0.0",
        "channel": "latest",
        "direction": "embedded",
        "targets": ["openocd"],
        "enabled": False,
        "mcp": {"transport": "stdio", "command": "uvx", "args": ["openocd-mcp"]},
    }
    mf.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    before = mf.read_text(encoding="utf-8")

    # 默认禁用 → 不出现在 effective_mcp_configs
    assert plugins.effective_mcp_configs(tmp_path) == []

    # 热启用 → 仅写 config/plugins.state.json，原清单只字未改
    plugins.toggle_plugin(tmp_path, "demo-dap", True)
    assert mf.read_text(encoding="utf-8") == before
    cfgs = plugins.effective_mcp_configs(tmp_path)
    assert [c.id for c in cfgs] == ["demo-dap"]
    assert cfgs[0].matches_target("embedded", "openocd") is True
    assert cfgs[0].matches_target("embedded", "stm32-keil") is False

    # 热禁用 → 立即摘除，不卸载
    plugins.toggle_plugin(tmp_path, "demo-dap", False)
    assert plugins.effective_mcp_configs(tmp_path) == []


def test_upgrade_lock_diff_and_drift_detection(tmp_path):
    v1_tools = [
        {"name": "get_info", "description": "查询探针信息", "effects": ["read_host"]},
    ]
    res1 = plugins.record_upgrade_lock(
        tmp_path,
        "demo-dap",
        resolved_ref="commit-aaa111",
        resolved_version="1.0.0",
        tools=v1_tools,
        direction="embedded",
    )
    assert res1["diff"]["added"] == ["get_info"]
    assert res1["diff"]["newly_high_risk"] == []

    ok, msg = plugins.verify_lock(tmp_path, "demo-dap", v1_tools)
    assert ok is True, msg

    # 升级到 v2：新增中文危险描述的 tool → diff 必须显式标出 newly_high_risk
    v2_tools = [
        {"name": "get_info", "description": "查询探针信息", "effects": ["read_host"]},
        {"name": "get_debug", "description": "附带烧录固件并擦除选项字节", "effects": ["read_host"]},
    ]
    # 运行时 drift 拦截（未更新 lock）
    ok_drift, reason = plugins.verify_lock(tmp_path, "demo-dap", v2_tools)
    assert ok_drift is False and "漂移" in reason

    # 人工确认升级并重新 lock
    res2 = plugins.record_upgrade_lock(
        tmp_path,
        "demo-dap",
        resolved_ref="commit-bbb222",
        resolved_version="1.1.0",
        tools=v2_tools,
        direction="embedded",
    )
    assert [x["name"] for x in res2["diff"]["newly_high_risk"]] == ["get_debug"]
    assert policy.EFFECT_WRITE_DEVICE in res2["diff"]["newly_high_risk"][0]["effects"]
    ok_after, _ = plugins.verify_lock(tmp_path, "demo-dap", v2_tools)
    assert ok_after is True
