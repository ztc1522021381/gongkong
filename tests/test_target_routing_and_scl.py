"""M1（目标平台/官方软件自动路由 MCP）与 M3（西门子博图 TIA `.scl` 导出器）回归测试。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client as MC  # noqa: E402
import policy  # noqa: E402
import run_plc  # noqa: E402
from exporters import tia_scl  # noqa: E402
from webapp import api, runner  # noqa: E402


def test_m1_matches_target_isolates_vendors_and_offline():
    tia = MC.McpServerConfig.from_dict({
        "id": "tia-mcp", "direction": "plc", "targets": ["siemens-tia"], "enabled": True,
    })
    gxw = MC.McpServerConfig.from_dict({
        "id": "gxworks2", "direction": "plc", "targets": ["mitsubishi-gxw2"], "enabled": True,
    })
    shared_plc = MC.McpServerConfig.from_dict({
        "id": "modbus-mcp", "direction": "plc", "enabled": True,
    })
    comsol = MC.McpServerConfig.from_dict({
        "id": "comsol-stdio-mcp", "direction": "*", "enabled": True,
    })

    # 选西门子博图：仅加载博图 + 未限定的 plc 通用服务 + * 服务，绝不加载三菱
    assert tia.matches_target("plc", "siemens-tia") is True
    assert gxw.matches_target("plc", "siemens-tia") is False
    assert shared_plc.matches_target("plc", "siemens-tia") is True
    assert comsol.matches_target("plc", "siemens-tia") is True

    # 选三菱 GX Works2：仅加载三菱，绝不加载西门子
    assert tia.matches_target("plc", "mitsubishi-gxw2") is False
    assert gxw.matches_target("plc", "mitsubishi-gxw2") is True

    # 选仅离线仿真：不加载任何 plc/embedded 外部服务，仅保留 * 纯辅助仿真服务
    assert tia.matches_target("plc", "offline") is False
    assert gxw.matches_target("plc", "offline") is False
    assert shared_plc.matches_target("plc", "offline") is False
    assert comsol.matches_target("plc", "offline") is True

    # 非法/未知 target 回退 offline（fail-closed）
    assert policy.valid_target("plc", "unknown-brand") == "offline"
    assert policy.valid_target("plc", "siemens-tia") == "siemens-tia"


def test_m1_runner_collect_mcp_configs_filters_by_target(monkeypatch):
    fake_servers = [
        MC.McpServerConfig.from_dict({
            "id": "tia-mcp", "direction": "plc", "targets": ["siemens-tia"],
            "command": "uvx", "args": ["openocd-mcp"], "enabled": True,
        }),
        MC.McpServerConfig.from_dict({
            "id": "gxworks2", "direction": "plc", "targets": ["mitsubishi-gxw2"],
            "command": "uvx", "args": ["openocd-mcp"], "enabled": True,
        }),
    ]
    monkeypatch.setattr(MC, "load_mcp_servers", lambda root, tenant_id=None: fake_servers)
    monkeypatch.setattr(MC, "load_bridge_config", lambda root, tenant_id=None: {})
    monkeypatch.setattr(MC, "validate_mcp_command", lambda cfg, root=None: None)

    got_tia = [c.id for c in runner._collect_mcp_configs("plc", target_id="siemens-tia")]
    got_gxw = [c.id for c in runner._collect_mcp_configs("plc", target_id="mitsubishi-gxw2")]
    got_off = [c.id for c in runner._collect_mcp_configs("plc", target_id="offline")]
    assert got_tia == ["tia-mcp"]
    assert got_gxw == ["gxworks2"]
    assert got_off == []


def test_m1_api_directions_exposes_targets():
    resp = api.directions({})
    assert "targets" in resp
    plc_ids = [t["id"] for t in resp["targets"]["plc"]]
    assert "offline" in plc_ids and "siemens-tia" in plc_ids and "mitsubishi-gxw2" in plc_ids


def test_m3_tia_scl_exporter_verdict_gate_and_safety():
    st = "PROGRAM Main\nVAR\n  Start : BOOL;\n  Motor : BOOL;\nEND_VAR\nMotor := Start;\nEND_PROGRAM\n"
    # pass → 正式文件，不含 DRAFT 警示
    ok_res = tia_scl.export_to_scl(st, project_id="q1", verdict="pass", acceptance_run_id="run-123")
    assert ok_res["verified"] is True
    assert ok_res["draft_only"] is False
    assert ok_res["filename"] == "q1.scl"
    assert "VERIFIED_PASS" in ok_res["content"]
    assert "DRAFT_ONLY_NOT_VERIFIED" not in ok_res["content"]

    # 未通过/未判定 → 草稿标记，且 require_verified=True 直接拒绝
    draft_res = tia_scl.export_to_scl(st, project_id="q1", verdict="undetermined")
    assert draft_res["verified"] is False
    assert draft_res["draft_only"] is True
    assert draft_res["filename"] == "q1_DRAFT.scl"
    assert "DRAFT_ONLY_NOT_VERIFIED" in draft_res["content"]
    with pytest.raises(PermissionError):
        tia_scl.export_to_scl(st, project_id="q1", verdict="undetermined", require_verified=True)

    # 含危险语法 → 安全审查拦截
    bad_st = "PROGRAM P VAR_EXTERNAL x : INT; END_VAR END_PROGRAM"
    with pytest.raises(run_plc.UnsafeStError):
        tia_scl.export_to_scl(bad_st, project_id="bad", verdict="pass")
