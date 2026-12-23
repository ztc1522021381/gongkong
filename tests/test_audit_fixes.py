"""2026-12-21 深度审核报告（c840aa2）专项对抗性与回归测试。"""

from __future__ import annotations

import importlib.util
import math
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import io_util  # noqa: E402
import layout  # noqa: E402
import mcp_client as MC  # noqa: E402
import points  # noqa: E402
import run_plc  # noqa: E402
import specgen  # noqa: E402
import verdict as V  # noqa: E402
from webapp import api, credits, flash_approvals, identity, security, server, state  # noqa: E402


def _load_emb_tools():
    spec = importlib.util.spec_from_file_location("emb_tools_audit_t", ROOT / "directions" / "embedded" / "tools.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["emb_tools_audit_t"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("emb_tools_audit_t", None)
    return mod


# ------------------------------------------------ 3.1 判定逻辑正确性 -------
@pytest.mark.parametrize(
    "op,actual,want,expect_fail",
    [
        ("=", 1, 1, False),
        ("=", 0, 1, True),
        ("<>", 1, 1, True),
        ("<>", 0, 1, False),
        ("<=", 70.0, 80.0, False),
        ("<=", 85.0, 80.0, True),
        ("<", 79.0, 80.0, False),
        ("<", 80.0, 80.0, True),
        (">=", 80.0, 80.0, False),
        (">=", 79.0, 80.0, True),
        (">", 81.0, 80.0, False),
        (">", 80.0, 80.0, True),
    ],
)
def test_expect_fails_respects_all_operators(op, actual, want, expect_fail):
    fails = points._expect_fails({"Temp": actual}, {"all_of": [{"tag": "Temp", "op": op, "value": want}]})
    assert bool(fails) is expect_fail


def test_last_cycle_retrigger_never_washes_out_violation():
    spec = {
        "id": "demo",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "Door"}, {"tag": "Belt"}],
        "interlocks": [
            {
                "name": "door_il",
                "kind": "interlock",
                "scope": {"type": "any"},
                "trigger": {"all_of": [{"tag": "Door", "op": "=", "value": 0}], "hold_ms": 0},
                "expect": {"timing": "next_cycle", "all_of": [{"tag": "Belt", "op": "=", "value": 0}]},
            }
        ],
        "safety": [],
    }
    # 第 1 周期门开，第 2 周期皮带仍在转（违规）；第 3 周期门关；第 4（末尾）周期门再次开
    trace = [
        {"cycle": 1, "state": {"state": 0, "Door": 0, "Belt": 1}},
        {"cycle": 2, "state": {"state": 0, "Door": 0, "Belt": 1}},
        {"cycle": 3, "state": {"state": 0, "Door": 1, "Belt": 0}},
        {"cycle": 4, "state": {"state": 0, "Door": 0, "Belt": 0}},
    ]
    rec = points.rule_records(trace, spec)[0]
    assert rec["state"] == V.EXECUTED_FAIL
    assert rec["fails"]

    # 即使有通过的场景用例，merge_stimulus_rules 也绝不能把带 fails 的记录洗成 pass
    merged = points.merge_stimulus_rules(
        [{**rec, "state": V.UNCOVERED}],
        [
            {
                "test_id": "t1",
                "targets": ["door_il"],
                "verdict": "pass",
                "rule_records": [{**rec, "state": V.EXECUTED_PASS, "fails": []}],
            }
        ],
    )
    assert merged[0]["state"] == V.EXECUTED_FAIL


def test_next_cycle_catches_violation_mid_hold():
    spec = {
        "id": "demo",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "Door"}, {"tag": "Belt"}],
        "interlocks": [
            {
                "name": "door_il",
                "kind": "interlock",
                "scope": {"type": "any"},
                "trigger": {"all_of": [{"tag": "Door", "op": "=", "value": 0}], "hold_ms": 0},
                "expect": {"timing": "next_cycle", "all_of": [{"tag": "Belt", "op": "=", "value": 0}]},
            }
        ],
        "safety": [],
    }
    # 门持续打开：c2 正常停带，c3 却重新启动 → 必须抓到违规
    trace = [
        {"cycle": 1, "state": {"state": 0, "Door": 0, "Belt": 0}},
        {"cycle": 2, "state": {"state": 0, "Door": 0, "Belt": 0}},
        {"cycle": 3, "state": {"state": 0, "Door": 0, "Belt": 1}},
        {"cycle": 4, "state": {"state": 0, "Door": 0, "Belt": 1}},
    ]
    rec = points.rule_records(trace, spec)[0]
    assert rec["state"] == V.EXECUTED_FAIL


def test_within_ms_truncated_window_is_uncovered_not_fail():
    spec = {
        "id": "demo",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "Req"}, {"tag": "Done"}],
        "interlocks": [
            {
                "name": "resp",
                "kind": "interlock",
                "scope": {"type": "any"},
                "trigger": {"all_of": [{"tag": "Req", "op": "=", "value": 1}], "hold_ms": 0},
                "expect": {"timing": "within_ms", "within_ms": 50, "all_of": [{"tag": "Done", "op": "=", "value": 1}]},
            }
        ],
        "safety": [],
    }
    trace_trunc = [
        {"cycle": 1, "state": {"state": 0, "Req": 0, "Done": 0}},
        {"cycle": 2, "state": {"state": 0, "Req": 1, "Done": 0}},
        {"cycle": 3, "state": {"state": 0, "Req": 1, "Done": 0}},
    ]
    rec = points.rule_records(trace_trunc, spec)[0]
    assert rec["state"] == V.UNCOVERED

    # 窗口完整且超时未满足 → 必须 executed_fail
    trace_full_fail = [{"cycle": i, "state": {"state": 0, "Req": 1, "Done": 0}} for i in range(1, 10)]
    assert points.rule_records(trace_full_fail, spec)[0]["state"] == V.EXECUTED_FAIL


def test_safety_invariant_monitored_without_violation_passes():
    spec = {
        "id": "demo",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "ValveA"}, {"tag": "ValveB"}],
        "interlocks": [],
        "safety": [
            {
                "name": "no_both_open",
                "kind": "safety",
                "scope": {"type": "any"},
                "trigger": {
                    "all_of": [{"tag": "ValveA", "op": "=", "value": 1}, {"tag": "ValveB", "op": "=", "value": 1}],
                    "hold_ms": 0,
                },
            }
        ],
    }
    trace_ok = [{"cycle": i, "state": {"state": 0, "ValveA": i % 2, "ValveB": 1 - (i % 2)}} for i in range(1, 6)]
    rec = points.rule_records(trace_ok, spec)[0]
    assert rec["state"] == V.EXECUTED_PASS
    assert rec.get("monitored_cycles") == 5
    # 少于 min_monitor_cycles（默认 5）时必须记为 uncovered
    rec_short = points.rule_records(trace_ok[:2], spec)[0]
    assert rec_short["state"] == V.UNCOVERED


def test_decide_verdict_allowlist_and_strict_fields():
    ok_scenes = {
        "ran": True,
        "results": [{"name": "t1", "verdict": "pass", "killed": 1}],
        "mutants": {"ran": True, "killed": 1, "tried": 2},
    }
    ok_comp = {"ok": True, "sha256": "a" * 64}
    ok_rule = {"name": "r1", "state": V.EXECUTED_PASS}

    assert (
        V.decide_verdict(
            rules=[{"name": "r1", "state": "custom_unknown"}],
            scenes=ok_scenes,
            validate_ok=True,
            consistency_ok=True,
            compiler=ok_comp,
        )["verdict"]
        == V.UNDETERMINED
    )
    assert (
        V.decide_verdict(
            rules=[{"name": "r1", "state": None}],
            scenes=ok_scenes,
            validate_ok=True,
            consistency_ok=True,
            compiler=ok_comp,
        )["verdict"]
        == V.UNDETERMINED
    )
    assert (
        V.decide_verdict(rules=[ok_rule], scenes=ok_scenes, validate_ok=None, consistency_ok=True, compiler=ok_comp)[
            "verdict"
        ]
        == V.UNDETERMINED
    )
    assert (
        V.decide_verdict(rules=[ok_rule], scenes=ok_scenes, validate_ok=True, consistency_ok=None, compiler=ok_comp)[
            "verdict"
        ]
        == V.UNDETERMINED
    )
    assert (
        V.decide_verdict(
            rules=[ok_rule], scenes=ok_scenes, validate_ok=True, consistency_ok=True, compiler={"ok": True}
        )["verdict"]
        == V.UNDETERMINED
    )
    assert (
        V.decide_verdict(
            rules=[ok_rule],
            scenes={"ran": True, "results": [], "mutants": {"tried": 1, "killed": 1}},
            validate_ok=True,
            consistency_ok=True,
            compiler=ok_comp,
        )["verdict"]
        == V.UNDETERMINED
    )


def test_nan_inf_and_legacy_invalid_number_rejected():
    assert V.validate_structured_rule(
        {
            "name": "bad_nan",
            "kind": "interlock",
            "scope": {"type": "any"},
            "trigger": {"all_of": [{"tag": "T", "op": ">", "value": math.nan}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "O", "op": "=", "value": 0}]},
        },
        tags={"T", "O"},
    )
    assert V.legacy_to_structured({"rule": "T > 1.2.3 → O=0"}) is None
    st = V.legacy_to_structured({"rule": "T < -5.5 → O=1"})
    assert st is not None and st["trigger"]["all_of"][0]["value"] == -5.5
    assert (
        specgen.scenario_ok(
            [{"cycle": i, "state": {"T": 100}} for i in range(1, 4)],
            {"trigger": {"all_of": [{"tag": "T", "op": ">", "value": 50}], "hold_ms": 100}},
            scan_ms=50,
        )
        is True
    )


def test_layout_signed_and_unsigned_mapping():
    assert layout._struct_code_for_st_type("i16", "UINT", "h") == "H"
    assert layout._struct_code_for_st_type("i16", "WORD", "h") == "H"
    assert layout._struct_code_for_st_type("i16", "INT", "h") == "h"
    assert layout._struct_code_for_st_type("i8", "SINT", "B") == "b"
    assert layout._struct_code_for_st_type("i8", "BYTE", "B") == "B"


# ------------------------------------------------ 3.2 安全性 ----------------
def test_embedded_save_file_blocks_ini_py_tests_and_requirements(tmp_path):
    T = _load_emb_tools()
    for bad in ("platformio.ini", "extra.py", "src/hook.py", "test/test_a.c", "requirements.json", "judge.py"):
        r = T.save_file(tmp_path, bad, "evil")
        assert r.ok is False, f"应拒绝写入 {bad}"
    ok = T.save_file(tmp_path, "src/main.c", "int main(void){return 0;}")
    assert ok.ok is True
    assert not T.is_forbidden_tool("read_file")
    assert T.is_forbidden_tool("mcp__pyocd__flash_device")
    assert T.is_forbidden_tool("mcp__srv__shell")


def test_st_safety_rejects_external_and_pointers():
    for bad in (
        "PROGRAM P VAR_EXTERNAL x : INT; END_VAR END_PROGRAM",
        "PROGRAM P VAR p : REF_TO INT; END_VAR END_PROGRAM",
        "PROGRAM P VAR p : POINTER TO INT; END_VAR END_PROGRAM",
        "PROGRAM P VAR a : LINT; x : INT; END_VAR a := ADR(x); END_PROGRAM",
    ):
        with pytest.raises(run_plc.UnsafeStError):
            run_plc.check_st_safety(bad)
    # 注释与字符串里的关键词不误杀
    run_plc.check_st_safety("PROGRAM P (* EXTERNAL REF_TO ADR(x) *) VAR s : INT; END_VAR s := 1; END_PROGRAM")


def test_mcp_hardening_env_cwd_risk_and_bool_parsing(tmp_path):
    assert io_util.as_bool("false") is False
    assert io_util.as_bool("0") is False
    assert io_util.as_bool("true") is True

    # 风险分级：高危工具未在 allowed_tools 显式列出时默认拒绝
    cfg = MC.McpServerConfig.from_dict(
        {"id": "pyocd", "command": "uvx", "args": ["pyocd-debug-mcp"], "enabled": "false"}
    )
    assert cfg.enabled is False
    # D3：未显式声明 effects 的外部工具（即使以 read_ 开头）一律默认拒绝
    assert cfg.tool_permitted("read_memory") is False
    assert cfg.tool_permitted("flash_firmware") is False
    assert cfg.tool_permitted("erase_chip") is False
    assert cfg.tool_permitted("click_mouse") is False

    # 最小环境隔离：剔除 LD_PRELOAD / PYTHONPATH / API_KEY 以及未登记的任意键 SAFE_OPT；仅保留白名单键
    env = MC._build_safe_child_env(
        {
            "LD_PRELOAD": "/evil.so",
            "PYTHONPATH": "/evil",
            "DEEPSEEK_API_KEY": "sk-x",
            "GIT_CONFIG_COUNT": "1",
            "NPM_CONFIG_REGISTRY": "http://evil",
            "SAFE_OPT": "1",
            "COMSOL_BIN": "/opt/comsol",
            "LANG": "C.UTF-8",
        }
    )
    assert "LD_PRELOAD" not in env
    assert "PYTHONPATH" not in env
    assert "DEEPSEEK_API_KEY" not in env
    assert "GIT_CONFIG_COUNT" not in env
    assert "NPM_CONFIG_REGISTRY" not in env
    assert "SAFE_OPT" not in env
    assert env["COMSOL_BIN"] == "/opt/comsol"
    assert env["LANG"] == "C.UTF-8"

    # 冒充路径的 uvx 和越界 cwd 必须拒绝
    with pytest.raises(PermissionError):
        MC.validate_mcp_command(
            MC.McpServerConfig.from_dict({"id": "x", "command": str(tmp_path / "uvx"), "args": ["openocd-mcp"]}),
            root=ROOT,
        )
    with pytest.raises(PermissionError):
        MC.validate_mcp_command(
            MC.McpServerConfig.from_dict(
                {
                    "id": "comsol",
                    "command": sys.executable,
                    "args": ["tools/comsol_mcp_server.py"],
                    "cwd": str(tmp_path),
                }
            ),
            root=ROOT,
        )


def test_flash_approval_lifecycle_and_hash_binding(tmp_path):
    flash_approvals.clear_all()
    fw = tmp_path / "app.bin"
    fw.write_bytes(b"firmware-v1")
    ok, t1 = flash_approvals.consume_or_request(
        tenant_id="t1", action="cubeprog_flash", target_path=fw, probe_serial="SN123", load_addr="0x08000000"
    )
    assert ok is False and t1["status"] == "pending"

    # 批准后一次性消费成功，第二次必须重新申请
    rec = flash_approvals.approve(t1["id"], tenant_id="t1", user_id="admin1")
    assert rec["status"] == "approved"
    ok2, _ = flash_approvals.consume_or_request(
        tenant_id="t1", action="cubeprog_flash", target_path=fw, probe_serial="SN123", load_addr="0x08000000"
    )
    assert ok2 is True
    ok3, _ = flash_approvals.consume_or_request(
        tenant_id="t1", action="cubeprog_flash", target_path=fw, probe_serial="SN123", load_addr="0x08000000"
    )
    assert ok3 is False

    # 申请后篡改源固件：审批单绑定的是只读快照 v1，篡改源固件无法消费该审批单，必须重新发起新审批
    _, t2 = flash_approvals.consume_or_request(
        tenant_id="t1", action="cubeprog_flash", target_path=fw, probe_serial="SN123", load_addr="0x08000000"
    )
    fw.write_bytes(b"firmware-TAMPERED")
    approved_v1 = flash_approvals.approve(t2["id"], tenant_id="t1", user_id="admin1")
    assert approved_v1["status"] == "approved"
    # 源固件已被篡改 → 不可消费 v1 审批单，返回 pending 新审批单
    ok_tampered, t3 = flash_approvals.consume_or_request(
        tenant_id="t1", action="cubeprog_flash", target_path=fw, probe_serial="SN123", load_addr="0x08000000"
    )
    assert ok_tampered is False and t3["id"] != t2["id"] and t3["status"] == "pending"
    # 若快照文件本身被篡改 → approve 直接抛 PermissionError
    import os
    import stat

    snap_p = Path(t3["snapshot_path"])
    os.chmod(snap_p, stat.S_IRUSR | stat.S_IWUSR)
    snap_p.write_bytes(b"CORRUPTED-SNAPSHOT")
    with pytest.raises(PermissionError):
        flash_approvals.approve(t3["id"], tenant_id="t1", user_id="admin1")
    flash_approvals.clear_all()


# ------------------------------------------------ 3.3 健壮性与并发 ----------
def test_http_negative_content_length_and_body_underscore_strip(monkeypatch):
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        import socket

        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(
                f"POST /api/run/ticket HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                "Content-Type: application/json\r\nContent-Length: -1\r\nConnection: close\r\n\r\n".encode()
            )
            resp = s.recv(4096).decode("utf-8", "replace")
        assert resp.startswith("HTTP/1.1 400 ")

        # Same-origin 端口校验
        with pytest.raises(security.Forbidden):
            security.check_same_origin({"Origin": f"http://127.0.0.1:{port + 1}"}, f"127.0.0.1:{port}")
    finally:
        srv.shutdown()
        srv.server_close()


def test_atomic_credit_reserve_prevents_overspend(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    identity.init_db()
    uid = identity.create_user("cr-t", "u", "pw")
    ctx = identity.Context("cr-t", uid, "s1", role="user")
    credits.grant(ctx, 5.0, "init")

    # 并发 5 个线程各预占 3.0：最多 1 个成功
    results: list[bool] = []
    lock = threading.Lock()

    def worker():
        try:
            credits.reserve(ctx, 3.0)
            ok = True
        except credits.InsufficientCredit:
            ok = False
        with lock:
            results.append(ok)

    ts = [threading.Thread(target=worker) for _ in range(5)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    assert results.count(True) == 1
    assert credits.balance(ctx) == pytest.approx(2.0)


def test_spec_draft_cancel_updates_shared_job():
    sid = "cancel-sid"
    pid = "q1"
    ev = threading.Event()
    job = {"pid": pid, "t0": 0.0, "done": False, "cancelled": False, "cancel_event": ev}
    state.set_job(sid, pid, job)
    res = api.spec_draft_cancel({"session": sid, "id": pid})
    assert res["cancelled"] is True
    assert ev.is_set()
    assert job["cancelled"] is True
