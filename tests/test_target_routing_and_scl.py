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
    tia = MC.McpServerConfig.from_dict(
        {
            "id": "tia-mcp",
            "direction": "plc",
            "targets": ["siemens-tia"],
            "enabled": True,
        }
    )
    gxw = MC.McpServerConfig.from_dict(
        {
            "id": "gxworks2",
            "direction": "plc",
            "targets": ["mitsubishi-gxw2"],
            "enabled": True,
        }
    )
    shared_plc = MC.McpServerConfig.from_dict(
        {
            "id": "modbus-mcp",
            "direction": "plc",
            "targets": ["*"],
            "enabled": True,
        }
    )
    unscoped_plc = MC.McpServerConfig.from_dict(
        {
            "id": "unscoped-mcp",
            "direction": "plc",
            "enabled": True,
        }
    )
    comsol = MC.McpServerConfig.from_dict(
        {
            "id": "comsol-stdio-mcp",
            "direction": "*",
            "targets": ["*"],
            "enabled": True,
        }
    )

    # 选西门子博图：仅加载博图 + 显式 targets=['*'] 通用服务 + * 辅助服务，绝不加载三菱或未声明 targets 的服务（P0-3 fail-closed）
    assert tia.matches_target("plc", "siemens-tia") is True
    assert gxw.matches_target("plc", "siemens-tia") is False
    assert shared_plc.matches_target("plc", "siemens-tia") is True
    assert unscoped_plc.matches_target("plc", "siemens-tia") is False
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
        MC.McpServerConfig.from_dict(
            {
                "id": "tia-mcp",
                "direction": "plc",
                "targets": ["siemens-tia"],
                "command": "uvx",
                "args": ["openocd-mcp"],
                "enabled": True,
            }
        ),
        MC.McpServerConfig.from_dict(
            {
                "id": "gxworks2",
                "direction": "plc",
                "targets": ["mitsubishi-gxw2"],
                "command": "uvx",
                "args": ["openocd-mcp"],
                "enabled": True,
            }
        ),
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


def test_m3_tia_scl_exporter_verdict_gate_and_safety(tmp_path, monkeypatch):
    import hashlib
    import json

    import registry
    import verdict as V
    from webapp import identity as I
    from webapp import store

    st = "PROGRAM Main\nVAR\n  Start : BOOL;\n  Motor : BOOL;\nEND_VAR\nMotor := Start;\nEND_PROGRAM\n"
    st_sha = hashlib.sha256(st.encode("utf-8")).hexdigest()
    # A-2：裸传 verdict="pass" 且无 acceptance_pkg → 必须拒绝
    with pytest.raises(PermissionError):
        tia_scl.export_to_scl(st, project_id="q1", verdict="pass", acceptance_run_id="run-123")

    # 合法签名、哈希匹配且**真实落盘**的 acceptance_pkg → 正式文件，不含 DRAFT 警示
    monkeypatch.setattr(store, "ROOT", tmp_path)
    monkeypatch.setattr(registry, "HERE", tmp_path)
    ctx = I.Context("default", "admin1", "s1", role=I.ROLE_ADMIN)
    pkg = {
        "project_id": "q1",
        "run_id": "run-123",
        "verdict": "pass",
        "artifacts": {"code_sha256": st_sha},
    }
    pkg["content_sha256"] = V.sha256_text(json.dumps(pkg, ensure_ascii=False, sort_keys=True, default=str))
    store.write_acceptance(ctx, "run-123", pkg)
    ok_res = tia_scl.export_to_scl(st, project_id="q1", acceptance_pkg=pkg, tenant_id=ctx.tenant_id)
    assert ok_res["verified"] is True
    assert ok_res["draft_only"] is False
    assert ok_res["filename"] == "q1.scl"
    assert "VERIFIED_PASS" in ok_res["content"]
    assert "DRAFT_ONLY_NOT_VERIFIED" not in ok_res["content"]

    # 未通过/未判定 → 默认 fail-closed 拒绝；仅显式 require_verified=False 时允许草稿导出并标记 DRAFT
    with pytest.raises(PermissionError):
        tia_scl.export_to_scl(st, project_id="q1", verdict="undetermined")
    draft_res = tia_scl.export_to_scl(st, project_id="q1", verdict="undetermined", require_verified=False)
    assert draft_res["verified"] is False
    assert draft_res["draft_only"] is True
    assert draft_res["filename"] == "q1_DRAFT.scl"
    assert "DRAFT_ONLY_NOT_VERIFIED" in draft_res["content"]

    # 含危险语法 → 安全审查拦截
    bad_st = "PROGRAM P VAR_EXTERNAL x : INT; END_VAR END_PROGRAM"
    with pytest.raises(run_plc.UnsafeStError):
        tia_scl.export_to_scl(bad_st, project_id="bad", verdict="pass")
