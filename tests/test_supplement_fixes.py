"""补充审查意见（N1–N13 / M10–M22 / R9–R10 / P2）PoC 对抗回归测试。"""

from __future__ import annotations

import importlib.util
import os
import socket
import struct
import sys
import threading
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import layout  # noqa: E402
import mcp_client as MC  # noqa: E402
import points  # noqa: E402
import policy  # noqa: E402
import proxy  # noqa: E402
import run_plc  # noqa: E402
import tools as tools_mod  # noqa: E402
import verdict as V  # noqa: E402
from webapp import api, credits, flash_approvals, identity, sandbox, server, store  # noqa: E402


def _load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DB = _load_mod(ROOT / "directions" / "embedded" / "desktop_bridge.py", "desktop_bridge_poc")


# ------------------------------------------------------------------ N1 / N2 / N3 / N4 ---
def test_n1_probe_serial_injection_rejected():
    for bad in ("12345678 -ob RDP=0xCC", "-e all", "SN 1234", "sn;whoami", "../evil"):
        with pytest.raises(PermissionError):
            flash_approvals.validate_probe_serial(bad)
    assert flash_approvals.validate_probe_serial("066EFF535252888367031637") == "066EFF535252888367031637"


def test_n2_n4_uvprojx_refused_and_separation_of_duties(tmp_path, monkeypatch):
    flash_approvals.clear_all()
    uv = tmp_path / "demo.uvprojx"
    uv.write_text("<Project/>", encoding="utf-8")
    with pytest.raises(PermissionError):
        flash_approvals.consume_or_request(tenant_id="sod-t", action="keil_flash", target_path=uv)

    fw = tmp_path / "app.hex"
    fw.write_text(":00000001FF\n", encoding="utf-8")
    monkeypatch.setenv("DSH_AUTH", "required")
    ok, t = flash_approvals.consume_or_request(
        tenant_id="sod-t", action="cubeprog_flash", target_path=fw, requested_by="alice"
    )
    assert ok is False
    # 强认证模式下禁止申请人自批（职责分离）
    with pytest.raises(PermissionError):
        flash_approvals.approve(t["id"], tenant_id="sod-t", user_id="alice")
    rec = flash_approvals.approve(t["id"], tenant_id="sod-t", user_id="bob")
    assert rec["status"] == "approved"
    # 快照权限只读
    snap = Path(rec["snapshot_path"])
    assert snap.is_file()
    if os.name != "nt":
        assert (snap.stat().st_mode & 0o222) == 0
    flash_approvals.clear_all()


def test_n3_empty_allowed_roots_and_dangerous_exts_blocked(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "foo.c").write_text("int a;", encoding="utf-8")
    box_empty = DB.build_embedded_toolbox(
        ws,
        root_dir=ROOT,
        bridge_cfg={"enabled": True, "allow_flash": False, "allowed_roots": []},
    )
    r = box_empty.call("stm32_read_ext_file", {"path": str(ws / "foo.c")})
    assert r.ok is False

    ext = tmp_path / "ext"
    ext.mkdir()
    box = DB.build_embedded_toolbox(
        ws,
        root_dir=ROOT,
        bridge_cfg={"enabled": True, "allow_flash": False, "allowed_roots": [str(ext)]},
    )
    for bad in ("CMakeLists.txt", "platformio.ini", "build.cmake"):
        res = box.call("stm32_write_ext_file", {"path": bad, "content": "evil"})
        assert res.ok is False, f"应禁止写入 {bad}"


def test_n3_renode_and_native_pio_blocked_by_default(tmp_path, monkeypatch):
    emb_tools = _load_mod(ROOT / "directions" / "embedded" / "tools.py", "emb_tools_poc")
    monkeypatch.delenv("GK_ENABLE_RENODE_SCRIPT", raising=False)
    monkeypatch.delenv("GK_ALLOW_NATIVE_PIO", raising=False)
    r = emb_tools.renode_run(tmp_path, "mach create")
    assert r.ok is False
    monkeypatch.setattr(emb_tools, "toolchain_status", lambda: {"ok": True, "missing": []})
    (tmp_path / "platformio.ini").write_text("[env:native]\nplatform = native\n", encoding="utf-8")
    rt = emb_tools.test(tmp_path)
    assert rt.ok is False and "native" in rt.content.lower()


# ------------------------------------------------------------------ N5 ---
def test_n5_chunked_multi_token_rejected_and_503_no_attribute_error():
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(
                f"POST /api/run/ticket HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                "Content-Type: application/json\r\nTransfer-Encoding: gzip, chunked\r\nConnection: close\r\n\r\n".encode()
            )
            resp = s.recv(4096).decode("utf-8", errors="replace")
        assert "411" in resp.splitlines()[0]

        # 模拟 API 并发满额时仍正常返回 503（不抛 AttributeError）
        import time as _time

        _time.sleep(0.1)  # 等待上一个 411 请求的 handler 线程完成 sem.release()
        acquired = [server._REQ_SEM.acquire(blocking=False) for _ in range(server.MAX_CONCURRENT_REQUESTS)]
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(
                    f"GET /api/directions HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode()
                )
                resp503 = s.recv(4096).decode("utf-8", errors="replace")
            assert "503" in resp503.splitlines()[0]
        finally:
            for ok in acquired:
                if ok:
                    server._REQ_SEM.release()
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------ N6 / M12 ---
def test_n6_m12_unknown_and_dangerous_mcp_tools_denied_by_default(tmp_path):
    cfg = MC.McpServerConfig.from_dict({"id": "third", "command": "uvx", "args": ["openocd-mcp"], "enabled": True})
    for tname in ("openocd_command", "write_u32", "pio_upload", "ssh_execute", "s7_call", "mystery_tool_xyz"):
        assert cfg.tool_permitted(tname) is False, f"应默认拒绝 {tname}"
    # D3：未显式声明 effects 的外部工具（即使以 read_ 开头）一律默认拒绝
    assert cfg.tool_permitted("read_register") is False

    # ToolBox.register 遇到单个 forbidden mcp__ 工具仅跳过并审计，不炸掉整个工具箱
    box = tools_mod.ToolBox(tmp_path, plc_exe=tmp_path / "fake.exe")
    res = box.register(
        tools_mod.Tool("mcp__bad__shell", "bad", {"type": "object"}, lambda: tools_mod.ToolResult(True, ""))
    )
    assert res is False
    assert "mcp__bad__shell" not in box.tools
    with pytest.raises(ValueError):
        box.register(tools_mod.Tool("shell", "bad", {"type": "object"}, lambda: tools_mod.ToolResult(True, "")))


def test_mcp_python_spoof_and_ssrf_metadata_blocked(tmp_path):
    fake_py = tmp_path / "python3"
    fake_py.write_text("", encoding="utf-8")
    assert MC._is_python_command(str(fake_py)) is False
    assert MC._is_python_command(sys.executable) is True

    for url in ("http://169.254.169.254/latest/meta-data/", "http://metadata.google.internal/"):
        c = MC.McpHttpClient(MC.McpServerConfig.from_dict({"id": "ssrf", "transport": "http", "url": url}))
        with pytest.raises(MC.McpError):
            c._post({"jsonrpc": "2.0", "id": 1, "method": "ping"})


# ------------------------------------------------------------------ N7 ---
def test_n7_st_state_machine_lexer_and_llvm_ir_allowlist():
    # `'(*'` 和 `'//'` 在字符串字面量内绝不能掩盖后面的危险关键字
    bypass_sq = "PROGRAM P VAR s : STRING := '(*'; END_VAR VAR_EXTERNAL x : INT; END_VAR END_PROGRAM"
    with pytest.raises(run_plc.UnsafeStError):
        run_plc.check_st_safety(bypass_sq)
    bypass_line = "PROGRAM P VAR s : STRING := '//'; END_VAR VAR a : LINT; b : INT; END_VAR a := ADR(b); END_PROGRAM"
    with pytest.raises(run_plc.UnsafeStError):
        run_plc.check_st_safety(bypass_line)
    for kw in ("REFERENCE TO INT", "__NEW(INT)", "__DELETE(p)", "__TRY", "__SYSTEM.foo"):
        with pytest.raises(run_plc.UnsafeStError):
            run_plc.check_st_safety(f"PROGRAM P VAR x : INT; END_VAR {kw}; END_PROGRAM")

    # 嵌套注释 `(* (* *) *)` 正确剥离
    nested_ok = "PROGRAM P (* outer (* inner ADR(x) *) still comment *) VAR x : INT; END_VAR x := 1; END_PROGRAM"
    run_plc.check_st_safety(nested_ok)

    # IR 外部声明白名单与内联汇编拦截
    with pytest.raises(run_plc.UnsafeStError):
        run_plc.check_ir_safety("declare i32 @system(ptr)")
    with pytest.raises(run_plc.UnsafeStError):
        run_plc.check_ir_safety('call void asm sideeffect "nop", ""()')
    run_plc.check_ir_safety("declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)")


# ------------------------------------------------------------------ N8 / N9 / P2 ---
def test_n8_float32_tolerance_and_n9_safety_merge():
    f32 = struct.unpack("f", struct.pack("f", 50.1))[0]
    assert V.compare_value(f32, ">=", 50.1) is True
    assert V.compare_value(f32, "=", 50.1) is True
    assert V.legacy_to_structured({"rule": "T > 1.2.3 → O=0"}) is None

    # 安全违规在无关场景里绝不能因存在 targeted 用例而被洗白
    base = [
        {
            "id": "sf-1",
            "kind": "safety",
            "name": "no_short",
            "state": V.EXECUTED_PASS,
            "fails": [],
            "stimulus_test_ids": ["t_targeted"],
        }
    ]
    test_results = [
        {
            "test_id": "t_targeted",
            "verdict": "pass",
            "rule_records": [
                {"id": "sf-1", "kind": "safety", "name": "no_short", "state": V.EXECUTED_PASS, "fails": []}
            ],
        },
        {
            "test_id": "t_unrelated",
            "verdict": "fail",
            "rule_records": [
                {
                    "id": "sf-1",
                    "kind": "safety",
                    "name": "no_short",
                    "state": V.EXECUTED_FAIL,
                    "fails": [{"tag": "A/B"}],
                }
            ],
        },
    ]
    merged = points.merge_stimulus_rules(base, test_results)
    assert merged[0]["state"] == V.EXECUTED_FAIL

    # killed: None 必须判 undetermined
    d = V.decide_verdict(
        rules=[{"name": "r1", "state": V.EXECUTED_PASS}],
        scenes={
            "ran": True,
            "results": [{"name": "t1", "verdict": "pass", "killed": 1}],
            "mutants": {"tried": 2, "killed": None},
        },
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": True, "sha256": "a" * 64},
    )
    assert d["verdict"] == V.UNDETERMINED


def test_layout_tight_init_and_int_bounds():
    st = "PROGRAM Main\nVAR\n  x : UINT:=5;\n  y : INT := -1;\nEND_VAR\nEND_PROGRAM\n"
    decls = layout.st_var_decls(st, "Main")
    assert ("x", "UINT") in decls and ("y", "INT") in decls
    lay = layout.PouLayout("Main", "Main", 4, [layout.Field("x", "i16", 0, 2, "H")])
    buf = bytearray(8)
    with pytest.raises(ValueError):
        lay.write(buf, {"x": 70000})
    with pytest.raises(ValueError):
        lay.write(buf, {"x": -1})


# ------------------------------------------------------------------ M10 / M11 / M13 ---
def test_m10_proxy_auth_and_limits(monkeypatch):
    class _FakeHandler:
        def __init__(self, headers):
            self.headers = headers

    monkeypatch.setattr(proxy.CFG, "token", "secret-tok")
    assert proxy._check_proxy_auth(_FakeHandler({"X-Proxy-Token": ""})) is False
    assert proxy._check_proxy_auth(_FakeHandler({"X-Proxy-Token": "wrong"})) is False
    assert proxy._check_proxy_auth(_FakeHandler({"X-Proxy-Token": "secret-tok"})) is True
    assert proxy._check_proxy_auth(_FakeHandler({"Authorization": "Bearer secret-tok"})) is True


def test_m11_bridge_save_restricted_to_save_root_and_st(tmp_path, monkeypatch):
    bridge = _load_mod(ROOT / "dsh-plugin" / "engine" / "bridge.py", "bridge_poc")
    save_root = tmp_path / "saves"
    monkeypatch.setenv("PLC_LAB_SAVE_ROOT", str(save_root))
    with pytest.raises(PermissionError):
        bridge.cmd_save({"path": "evil.py", "source": "print(1)"})
    with pytest.raises(PermissionError):
        bridge.cmd_save({"path": "../escape.st", "source": "PROGRAM P END_PROGRAM"})
    res_ok = bridge.cmd_save({"path": "demo.st", "source": "PROGRAM P END_PROGRAM"})
    saved = Path(res_ok["path"]).resolve()
    assert saved.is_file() and saved.is_relative_to(save_root.resolve())


def test_m13_comsol_default_root_and_xml_dtd_guard(tmp_path, monkeypatch):
    cm = _load_mod(ROOT / "tools" / "comsol_mcp_server.py", "comsol_poc")
    monkeypatch.delenv("COMSOL_ALLOWED_ROOTS", raising=False)
    monkeypatch.delenv("COMSOL_WORKSPACE", raising=False)
    roots = cm._allowed_roots()
    assert roots[0].name == "comsol" and roots[0].parent.name == "out"

    # XML DTD/ENTITY 拒绝
    mph = tmp_path / "bomb.mph"
    with zipfile.ZipFile(mph, "w") as zf:
        zf.writestr("modelinfo.xml", '<!DOCTYPE x [<!ENTITY lol "a">]><model title="&lol;"/>')
    with pytest.raises(ValueError, match="DTD|ENTITY"):
        cm._read_mph_archive(mph)


# ------------------------------------------------------------------ R9 / R10 / N11 / M17 ---
def test_r9_r10_identity_hash_cookie_rejected_and_audit_chain():
    identity.init_db()
    tid = "poc-sec-tenant"
    identity.create_tenant(tid, tid)
    try:
        uid = identity.create_user(tid, "u1", "pw-strong-123")
    except ValueError:
        uid = identity.authenticate(tid, "u1", "pw-strong-123")
    assert uid
    raw_sid = identity.create_session(tid, uid)
    stored_hash = identity._session_key(raw_sid)
    assert identity.resolve_session(raw_sid) is not None
    # 严禁拿数据库中存的 SHA-256 摘要直接当 Cookie 登录
    assert identity.resolve_session(stored_hash) is None
    identity.destroy_session(raw_sid)

    identity.audit(identity.Context(tid, uid, "s1"), "poc_event", "t", "ok")
    ok, count, err = identity.verify_audit_chain()
    assert ok is True and count >= 1, err


def test_r10_auth_status_depends_strictly_on_dsh_auth(monkeypatch):
    monkeypatch.setenv("DSH_AUTH", "required")
    st = api.auth_status({}, None)
    assert st["required"] is True
    monkeypatch.setenv("DSH_AUTH", "off")
    st2 = api.auth_status({}, None)
    assert st2["required"] is False


def test_store_acceptance_exclusive_create_and_tenant_sandbox(tmp_path):
    ctx = identity.Context("poc-acc-t", "u1", "s1")
    rid = "poc-run-once"
    p = store.write_acceptance(ctx, rid, {"verdict": "undetermined"})
    try:
        with pytest.raises(FileExistsError):
            store.write_acceptance(ctx, rid, {"verdict": "pass"})
    finally:
        if p.exists():
            p.unlink()
            try:
                p.parent.rmdir()
            except OSError:
                pass

    src = tmp_path / "src"
    src.mkdir()
    (src / "main.st").write_text("PROGRAM Main END_PROGRAM", encoding="utf-8")
    with sandbox.Sandbox("t-sb", src, tenant_id="acme") as sb:
        assert "acme" in sb.path.parts
        assert sb.path.is_dir()


def test_n11_credits_reserve_and_settle():
    identity.init_db()
    tid = "poc-cred-t"
    identity.create_tenant(tid, tid)
    ctx = identity.Context(tid, "u1", "s1")
    start_bal = credits.balance(ctx)
    if start_bal > 0:
        credits.charge(ctx, start_bal, "reset")
    credits.grant(ctx, 10.0, "init")
    res = credits.reserve(ctx, 5.0, "r1")
    assert abs(res - 5.0) < 1e-9
    assert abs(credits.balance(ctx) - 5.0) < 1e-9
    # 实际仅消耗 1.5 → 退回 3.5，余额应为 8.5
    credits.settle(ctx, res, 1.5, "settle-test", "r1")
    assert abs(credits.balance(ctx) - 8.5) < 1e-9
    # 余额不够预占 20 → 抛 InsufficientCredit
    with pytest.raises(credits.InsufficientCredit):
        credits.reserve(ctx, 20.0, "r2")
    assert policy.ENTRY_POINTS and len(policy.ENTRY_POINTS) == 11
