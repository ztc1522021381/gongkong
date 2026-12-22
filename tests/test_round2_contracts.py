"""第二轮复测报告（T1–T2 / R1–R15）真实契约回归测试（不 mock 关键契约条件）。"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import compiler_probe  # noqa: E402
import llm  # noqa: E402
import mcp_client as MC  # noqa: E402
import runtime  # noqa: E402
from webapp import flash_approvals, retention, settings  # noqa: E402


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_port(port: int, timeout: float = 8.0, proc: subprocess.Popen | None = None) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            err = ""
            if proc.stderr is not None:
                try:
                    err = proc.stderr.read()
                except Exception:  # noqa: BLE001
                    err = ""
            raise RuntimeError(f"process exited early with rc={proc.returncode} before opening port {port}: {err}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"port {port} did not open within {timeout}s")


# ------------------------------------------------------------------ T1 ---
def test_t1_proxy_requires_token_and_llm_client_sends_it(monkeypatch):
    # 1. 未设 PROXY_TOKEN 时必须 fail-fast（退出码 2）
    env_no_tok = {k: v for k, v in os.environ.items() if k != "PROXY_TOKEN"}
    p_fail = subprocess.run(
        [sys.executable, "proxy.py", "--mock", "--port", str(_free_port())],
        cwd=str(ROOT),
        env=env_no_tok,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    assert p_fail.returncode == 2
    assert "PROXY_TOKEN" in (p_fail.stderr or "")

    # 2. 外部地址绝不泄露本地 PROXY_TOKEN
    monkeypatch.setenv("PROXY_TOKEN", "tok-local-secret")
    assert llm._proxy_headers("https://api.deepseek.com/v1") is None
    assert llm._proxy_headers("http://127.0.0.1:18080") == {"X-Proxy-Token": "tok-local-secret"}

    # 3. 真起 proxy.py --mock + 真用 llm.complete 调通；无 token / Bearer local 必须 401 且带 Connection: close
    port = _free_port()
    env_tok = {**os.environ, "PROXY_TOKEN": "tok-e2e-abc"}
    proc = subprocess.Popen(
        [sys.executable, "proxy.py", "--mock", "--port", str(port)],
        cwd=str(ROOT),
        env=env_tok,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        _wait_port(port, proc=proc)
        body = json.dumps({"model": "mock", "messages": [{"role": "user", "content": "hi"}]}).encode("utf-8")
        for hdrs in ({}, {"Authorization": "Bearer local"}):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/chat/completions",
                data=body,
                headers={"Content-Type": "application/json", **hdrs},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as ei:
                urllib.request.urlopen(req, timeout=5)
            assert ei.value.code == 401
            assert (ei.value.headers.get("Connection") or "").lower() == "close"

        monkeypatch.setenv("PROXY_TOKEN", "tok-e2e-abc")
        cfg = llm.LlmConfig(api_key="local", base_url=f"http://127.0.0.1:{port}/v1", model="mock")
        reply = llm.complete(cfg, [{"role": "user", "content": "ping"}], timeout=10.0)
        assert isinstance(reply, str) and len(reply) > 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


# ------------------------------------------------------------------ T2 ---
def test_t2_plugin_save_contract_with_engine_js_and_bridge(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.st"
    engine_dir = (ROOT / "dsh-plugin" / "engine").resolve()
    engine_js = (ROOT / "dsh-plugin" / "lib" / "engine.js").resolve().as_uri()
    script = (
        f"import {{ runEngine }} from {json.dumps(engine_js)};\n"
        f"const r = await runEngine({{\n"
        f"  engineDir: {json.dumps(str(engine_dir))},\n"
        f"  python: {json.dumps(sys.executable)},\n"
        f"  command: 'save',\n"
        f"  payload: {{ path: 'demo.st', source: 'PROGRAM Main\\nEND_PROGRAM\\n' }},\n"
        f"  timeoutMs: 15000,\n"
        f"  workspaceRoot: {json.dumps(str(ws))},\n"
        f"}});\n"
        f"console.log(JSON.stringify(r));\n"
        f"if (!r.ok) process.exit(1);\n"
    )
    node_res = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    assert node_res.returncode == 0, node_res.stderr or node_res.stdout
    data = json.loads(node_res.stdout.strip().splitlines()[-1])
    assert data["ok"] is True
    assert (ws / "demo.st").is_file()

    # 绝对路径位于 workspaceRoot 内同样成功；越界/非 .st 必拒
    bridge = _load_mod(ROOT / "dsh-plugin" / "engine" / "bridge.py", "bridge_r2_contract")
    old_env = os.environ.get("PLC_LAB_SAVE_ROOT")
    os.environ["PLC_LAB_SAVE_ROOT"] = str(ws)
    try:
        res_abs = bridge.cmd_save({"path": str(ws / "abs_demo.st"), "source": "PROGRAM P END_PROGRAM"})
        assert Path(res_abs["path"]).resolve() == (ws / "abs_demo.st").resolve()
        for bad in (str(outside), "../escape.st", "evil.py"):
            with pytest.raises(PermissionError):
                bridge.cmd_save({"path": bad, "source": "x"})
    finally:
        if old_env is None:
            os.environ.pop("PLC_LAB_SAVE_ROOT", None)
        else:
            os.environ["PLC_LAB_SAVE_ROOT"] = old_env


# ------------------------------------------------------------------ R1 / R2 ---
def test_r1_r2_settings_and_m9_startup_combos(monkeypatch):
    monkeypatch.setenv("GK_MAX_CONCURRENT_API", "32")
    monkeypatch.setenv("GK_MAX_CONCURRENT_RUNS", "2")
    monkeypatch.setenv("DSH_AUTH", "off")
    monkeypatch.setenv("GK_ALLOW_ROLE_SWITCH", "1")
    s = settings.PlatformSettings.from_env()
    assert s.max_concurrent_api == 32
    assert s.max_concurrent_runs == 2
    assert s.redacted_summary()["max_concurrent_api"] == 32

    with pytest.raises(PermissionError, match="allow_flash"):
        s.validate_for_listen("127.0.0.1", allow_flash=True)
    with pytest.raises(PermissionError, match="互斥"):
        s.validate_for_listen("0.0.0.0", allow_insecure_remote=True, allow_flash=True)
    monkeypatch.setenv("DSH_AUTH", "required")
    s2 = settings.PlatformSettings.from_env()
    with pytest.raises(PermissionError, match="GK_ALLOW_ROLE_SWITCH"):
        s2.validate_for_listen("0.0.0.0")


# ------------------------------------------------------------------ R3 ---
def test_r3_allowed_tools_cannot_bypass_effects_and_action_approval():
    cfg = MC.McpServerConfig.from_dict({"id": "modbus", "command": "x", "allowed_tools": ["write_coils"]})
    assert cfg.tool_permitted("write_coils") is False
    assert cfg.tool_needs_approval("write_coils") is True

    flash_approvals.clear_all()
    ok, rec = flash_approvals.consume_or_request_action(
        tenant_id="r3-t",
        action="mcp:modbus:write_coils",
        payload_desc="modbus.write_coils",
        payload_obj={"addr": 1, "value": True},
        requested_by="agent",
    )
    assert ok is False and rec["status"] == "pending"
    flash_approvals.approve(rec["id"], tenant_id="r3-t", user_id="admin1")
    ok2, _ = flash_approvals.consume_or_request_action(
        tenant_id="r3-t",
        action="mcp:modbus:write_coils",
        payload_desc="modbus.write_coils",
        payload_obj={"addr": 1, "value": True},
        requested_by="agent",
    )
    assert ok2 is True
    ok3, _ = flash_approvals.consume_or_request_action(
        tenant_id="r3-t",
        action="mcp:modbus:write_coils",
        payload_desc="modbus.write_coils",
        payload_obj={"addr": 1, "value": True},
        requested_by="agent",
    )
    assert ok3 is False
    flash_approvals.clear_all()


# ------------------------------------------------------------------ R4 ---
def test_r4_retention_prunes_old_runs_and_caps_snapshots(tmp_path):
    old_run = tmp_path / "out" / "runs" / "old-run"
    fresh_run = tmp_path / "out" / "runs" / "fresh-run"
    old_run.mkdir(parents=True)
    fresh_run.mkdir(parents=True)
    old_ts = time.time() - 31 * 86400
    os.utime(old_run, (old_ts, old_ts))

    r = retention.prune_runs(max_days=30, root=tmp_path)
    assert r["removed"] == 1
    assert not old_run.exists()
    assert fresh_run.exists()

    snap_base = tmp_path / "out" / "flash_snapshots" / "t1"
    for i in range(105):
        d = snap_base / f"s-{i:03d}"
        d.mkdir(parents=True)
        ts = time.time() - (200 - i)
        os.utime(d, (ts, ts))
    cs = retention.cap_snapshots(max_keep=100, root=tmp_path)
    assert cs["removed"] == 5
    assert len(list(snap_base.iterdir())) == 100


# ------------------------------------------------------------------ R7 / R8 / R11 / R13 ---
def test_r7_runtime_limits_applied_and_r11_required_env():
    res = runtime.exec_cmd([sys.executable, "-c", "print('ok')"], timeout=10.0)
    assert res.returncode == 0 and "ok" in res.stdout
    if os.name == "nt":
        assert res.limits_applied is True

    # R11: 未声明 required_env 时过滤；声明后放行；但 PYTHONPATH / API_KEY 依然死拦
    e_drop = MC._build_safe_child_env({"OPENOCD_BIN": "/bin/openocd", "PYTHONPATH": "/evil"})
    assert "OPENOCD_BIN" not in e_drop and "PYTHONPATH" not in e_drop
    e_allow = MC._build_safe_child_env(
        {"OPENOCD_BIN": "/bin/openocd", "PYTHONPATH": "/evil", "DEEPSEEK_API_KEY": "sk-x"},
        allowed_extra_keys=["OPENOCD_BIN", "PYTHONPATH", "DEEPSEEK_API_KEY"],
    )
    assert e_allow["OPENOCD_BIN"] == "/bin/openocd"
    assert "PYTHONPATH" not in e_allow
    assert "DEEPSEEK_API_KEY" not in e_allow


def test_r8_comsol_inprocess_solve_disabled_by_default(tmp_path, monkeypatch):
    cm = _load_mod(ROOT / "tools" / "comsol_mcp_server.py", "comsol_r2")
    monkeypatch.setenv("COMSOL_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.delenv("COMSOL_ALLOW_INPROCESS_SOLVE", raising=False)
    mph = tmp_path / "m.mph"
    mph.write_bytes(b"placeholder")
    with pytest.raises(PermissionError, match="COMSOL_ALLOW_INPROCESS_SOLVE"):
        cm.tool_solve({"model_path": str(mph), "mode": "mph"})


def test_r13_require_compiler_hash_fail_closed(tmp_path, monkeypatch):
    fake_plc = tmp_path / "plc.exe"
    fake_plc.write_bytes(b"x" * 1_100_000)
    monkeypatch.setenv("GK_REQUIRE_COMPILER_HASH", "1")
    monkeypatch.delenv("GK_COMPILER_SHA256", raising=False)
    monkeypatch.delenv("GK_LINUX_PLC_SHA256", raising=False)
    st = compiler_probe.compiler_status(fake_plc)
    assert st["ok"] is False and st["reason"] == "hash_required_but_unset"
