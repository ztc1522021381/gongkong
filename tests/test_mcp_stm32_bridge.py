"""STM32 桌面工具链桥、Skills 加载与通用 MCP Client 集成测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
import mcp_client as MC  # noqa: E402
import skills as SK  # noqa: E402
from webapp import api, runner  # noqa: E402


def _load_bridge():
    spec = importlib.util.spec_from_file_location(
        "embedded_desktop_bridge_test",
        ROOT / "directions" / "embedded" / "desktop_bridge.py",
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["embedded_desktop_bridge_test"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("embedded_desktop_bridge_test", None)
    return mod


DB = _load_bridge()


def _write_fake_mcp_server(path: Path) -> Path:
    script = """import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    mid = req.get("id")
    m = req.get("method")
    if m == "initialize":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "serverInfo": {"name": "fake-stm32-mcp", "version": "0.1"},
            "capabilities": {"tools": {}},
        }}
    elif m == "tools/list":
        resp = {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "diagnose_fault", "description": "Decode CFSR/HFSR", "inputSchema": {
                "type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]}},
            {"name": "erase_all", "description": "Dangerous erase", "inputSchema": {"type": "object", "properties": {}}},
        ]}}
    elif m == "tools/call":
        args = (req.get("params") or {}).get("arguments") or {}
        name = (req.get("params") or {}).get("name")
        resp = {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": f"{name}:target={args.get('target', '')}:CFSR=0x00000400"}],
            "isError": False,
        }}
    else:
        continue
    sys.stdout.write(json.dumps(resp) + "\\n")
    sys.stdout.flush()
"""
    path.write_text(script, encoding="utf-8")
    return path


def test_skills_discovered_and_injected_for_embedded():
    docs = SK.discover_skills(ROOT, "embedded")
    ids = {d.id for d in docs}
    assert {"keil5-uvision", "stm32cube-toolchain", "stm32-swd-debug"}.issubset(ids)
    prompt = agent.system_prompt_for("embedded")
    assert "keil5-uvision" in prompt
    assert "stm32-swd-debug" in prompt


def test_mcp_stdio_client_and_manager_mount(tmp_path, monkeypatch):
    monkeypatch.setenv("GK_ALLOW_LIVE", "1")
    srv = _write_fake_mcp_server(tmp_path / "fake_mcp.py")
    cfg = MC.McpServerConfig.from_dict(
        {
            "id": "pyocd-debug",
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(srv)],
            "enabled": True,
            "blocked_tools": ["erase_all"],
        }
    )
    # D3：未显式声明 effects 的外部工具（即使以 diagnose_ 开头）默认拒绝
    probe_undeclared = MC.probe_mcp_server(cfg, strict_allowlist=False)
    assert probe_undeclared["ok"] is True
    assert probe_undeclared["total_tools"] == 2
    assert probe_undeclared["tools"] == []

    # 显式声明 read_host 后才允许免审批挂载
    orig_effects = MC.McpServerConfig.tool_effects
    monkeypatch.setattr(
        MC.McpServerConfig,
        "tool_effects",
        lambda self, name, desc="": ["read_host"] if name == "diagnose_fault" else orig_effects(self, name, desc),
    )
    probe = MC.probe_mcp_server(cfg, strict_allowlist=False)
    assert probe["ok"] is True
    assert probe["total_tools"] == 2
    assert [t["name"] for t in probe["tools"]] == ["diagnose_fault"]

    mgr = MC.McpManager([cfg], strict_allowlist=False)
    try:
        mounted = mgr.connect_all()
        assert len(mounted) == 1
        assert mounted[0].exposed_name == "mcp__pyocd-debug__diagnose_fault"

        box = DB.build_embedded_toolbox(
            tmp_path / "work",
            root_dir=ROOT,
            mcp_manager=mgr,
            bridge_cfg={"enabled": False},
        )
        assert "mcp__pyocd-debug__diagnose_fault" in box.tools
        assert "stm32_scan_project" not in box.tools
        res = box.call("mcp__pyocd-debug__diagnose_fault", {"target": "stm32f407"})
        assert res.ok is True
        assert "CFSR=0x00000400" in res.content
    finally:
        mgr.close_all()
        assert mgr.clients == {}


def test_mcp_probe_missing_binary_is_graceful():
    cfg = MC.McpServerConfig.from_dict(
        {
            "id": "missing",
            "command": "definitely_no_such_mcp_exe_12345",
            "enabled": True,
        }
    )
    res = MC.probe_mcp_server(cfg, strict_allowlist=False)
    assert res["ok"] is False
    assert "找不到" in res["error"] or "No such file" in res["error"]


def test_desktop_bridge_scan_ext_guard_and_flash_gate(tmp_path):
    ext = tmp_path / "stm32_proj"
    (ext / "Core" / "Src").mkdir(parents=True)
    (ext / "MDK-ARM").mkdir()
    (ext / "MDK-ARM" / "demo.uvprojx").write_text("<Project/>", encoding="utf-8")
    (ext / "demo.ioc").write_text("Mcu.Name=STM32F407VGTx", encoding="utf-8")
    (ext / "Core" / "Src" / "main.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
    outside = tmp_path / "secret.c"
    outside.write_text("secret", encoding="utf-8")

    box = DB.build_embedded_toolbox(
        tmp_path / "work",
        root_dir=ROOT,
        bridge_cfg={
            "enabled": True,
            "allow_flash": False,
            "allowed_roots": [str(ext)],
        },
    )
    scan = box.call("stm32_scan_project", {})
    assert scan.ok is True
    assert len(scan.data["uvprojx"]) == 1
    assert len(scan.data["ioc"]) == 1

    # 越界读取必须被拒绝
    bad_read = box.call("stm32_read_ext_file", {"path": str(outside)})
    assert bad_read.ok is False
    assert "不在允许" in bad_read.content

    # 授权目录内读写正常
    ok_read = box.call("stm32_read_ext_file", {"path": str(ext / "Core" / "Src" / "main.c")})
    assert ok_read.ok is True and "main" in ok_read.content

    ok_write = box.call("stm32_write_ext_file", {"path": "Core/Src/user.c", "content": "void foo(void){}\n"})
    assert ok_write.ok is True
    assert (ext / "Core" / "Src" / "user.c").exists()

    # 不允许直接写 .uvprojx XML
    bad_ext = box.call("stm32_write_ext_file", {"path": "MDK-ARM/demo.uvprojx", "content": "x"})
    assert bad_ext.ok is False

    # A-8：keil_flash 僵尸工具已彻底从工具箱下架；cube_cli 在 allow_flash=False 时拒绝烧录
    fl1 = box.call("keil_flash", {"uvprojx_path": str(ext / "MDK-ARM" / "demo.uvprojx")})
    assert fl1.ok is False and "未知工具" in fl1.content
    fl2 = box.call("cube_cli", {"action": "cubeprog_flash", "path": "Core/Src/main.c"})
    assert fl2.ok is False and "allow_flash" in fl2.content

    # allow_flash=True 时无服务端人工审批单仍必须拒绝烧录（schema 中已无 confirm_flash）
    from webapp import flash_approvals as FA

    FA.clear_all()
    box_flash = DB.build_embedded_toolbox(
        tmp_path / "work",
        root_dir=ROOT,
        bridge_cfg={
            "enabled": True,
            "allow_flash": True,
            "allowed_roots": [str(ext)],
        },
        tenant_id="test-flash-t",
    )
    assert "keil_flash" not in box_flash.tools
    assert "confirm_flash" not in box_flash.tools["cube_cli"].parameters["properties"]
    fl3 = box_flash.call("keil_flash", {"uvprojx_path": str(ext / "MDK-ARM" / "demo.uvprojx")})
    assert fl3.ok is False and "未知工具" in fl3.content
    fl4 = box_flash.call("cube_cli", {"action": "cubeprog_flash", "path": "Core/Src/main.c"})
    assert fl4.ok is False and "无效的固件文件" in fl4.content
    FA.clear_all()


def test_keil_log_parser():
    log = (
        r"..\Core\Src\main.c(42): error:  #20: identifier \"led\" is undefined"
        "\n"
        r"../Core/Src/isr.c:18:3: warning: unused variable 'k'"
        "\n"
        "Program Size: Code=12480 RO-data=420 RW-data=36 ZI-data=1640\n"
    )
    parsed = DB._parse_keil_log(log)
    assert len(parsed["errors"]) == 1
    assert parsed["errors"][0]["line"] == 42
    assert len(parsed["warnings"]) == 1
    assert parsed["footprint"]["flash_bytes"] == 12480 + 420 + 36
    assert parsed["footprint"]["ram_bytes"] == 36 + 1640


def test_api_mcp_config_roundtrip(tmp_path, monkeypatch):
    (tmp_path / "directions" / "embedded" / "skills" / "s1").mkdir(parents=True)
    (tmp_path / "directions" / "embedded" / "skills" / "s1" / "SKILL.md").write_text(
        "---\nname: s1\ndescription: d1\n---\nbody\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setenv("GK_ALLOW_LIVE", "1")
    saved = api.mcp_config_save(
        {
            "direction": "embedded",
            "servers": [{"id": "openocd", "command": "uvx", "args": ["openocd-mcp"], "enabled": True}],
            "bridge": {"enabled": True, "allow_flash": False, "allowed_roots": [str(tmp_path)]},
        }
    )
    assert saved["bridge"]["enabled"] is True
    assert len(saved["servers"]) == 1
    assert saved["skills"][0]["id"] == "s1"

    got = api.mcp_config({"direction": "embedded"})
    assert got["servers"][0]["id"] == "openocd"
    assert len(got["presets"]) >= 5


def test_runner_finalize_embedded_states():
    class _DummyAg:
        turns_used = 2
        tool_calls_total = 3

    verdict, reasons, _, _, _, _, pkg, arts = runner._finalize_embedded_run(
        task_id="q1",
        started=100.0,
        started_iso="2026-12-13T00:00:00+0800",
        timed_out=False,
        text="已完成 Keil 编译",
        ag=_DummyAg(),
        emb_state={
            "pio_data": None,
            "logs": ["[keil_build] OK: 0 errors"],
            "files": {"main.c": "int main(){}"},
            "tool_errors": [],
        },
        direction_id="embedded",
    )
    assert verdict == "undetermined"
    assert any("no_sim_regression" in r for r in reasons)
    assert pkg["vertical"]["id"] == "embedded"
    assert {a["type"] for a in arts} == {"code", "log", "verdict", "acceptance"}


def test_mcp_stdio_blocks_shell_and_bridge_handles_cp1252():
    import os
    import subprocess

    bad_cfg = MC.McpServerConfig.from_dict(
        {
            "id": "shell-bad",
            "transport": "stdio",
            "command": "cmd.exe" if sys.platform == "win32" else "sh",
            "args": ["/c", "echo hi"] if sys.platform == "win32" else ["-c", "echo hi"],
            "enabled": True,
        }
    )
    res = MC.probe_mcp_server(bad_cfg)
    assert res["ok"] is False
    assert "禁止" in res["error"]

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "cp1252"
    payload = json.dumps({"topic": "timer"}, ensure_ascii=False)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "dsh-plugin" / "engine" / "bridge.py"), "docs"],
        input=payload.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    out = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    assert out["ok"] is True
    assert out["result"]["topic"] == "timer"


def test_comsol_mcp_rejects_unauthorized_path(tmp_path, monkeypatch):
    import importlib.util as _iu

    spec = _iu.spec_from_file_location("comsol_mcp_sec_test", ROOT / "tools" / "comsol_mcp_server.py")
    mod = _iu.module_from_spec(spec)
    sys.modules["comsol_mcp_sec_test"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("comsol_mcp_sec_test", None)

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.mph"
    outside.write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("COMSOL_ALLOWED_ROOTS", str(allowed))
    with pytest.raises((PermissionError, ValueError)):
        mod._resolve_authorized_path(str(outside))
