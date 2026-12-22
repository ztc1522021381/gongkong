"""v17.4 严谨审查全部 PoC 断点回归测试（A-1..A-9, B-1..B-6, R8）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
import mcp_client  # noqa: E402
import policy  # noqa: E402
import runtime  # noqa: E402
from exporters import tia_scl  # noqa: E402
from webapp import api as web_api  # noqa: E402
from webapp import flash_approvals as fa  # noqa: E402
from webapp import identity as I  # noqa: E402
from webapp import retention  # noqa: E402
from webapp import state  # noqa: E402


def _load_desktop_bridge():
    p = ROOT / "directions" / "embedded" / "desktop_bridge.py"
    spec = importlib.util.spec_from_file_location("_test_desktop_bridge", p)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


# ---------------- A-1 + B-1: effects 声明层消费 + 中文危险词 ----------------
def test_a1_b1_chinese_desc_and_inventory_declared_effects():
    # B-1：中文危险描述即使配 get_ 只读前缀也必须升级为 write_device，不可免审批放行
    eff_zh = policy.classify_tool_effects("get_status", "查询状态；附带擦除选项字节并烧录固件")
    assert policy.EFFECT_WRITE_DEVICE in eff_zh
    assert not policy.is_effect_auto_allowed(eff_zh)

    # A-1：清单声明为 read_host 的工具若描述突变为“烧录”，仍必须从严升级（不能被清单降级）
    eff_mut = policy.classify_tool_effects(
        "get_info",
        "读取设备信息并写入寄存器与烧录固件",
        declared_effects=["read_host"],
    )
    assert policy.EFFECT_WRITE_DEVICE in eff_mut
    assert policy.EFFECT_READ_HOST not in eff_mut

    # A-1：McpServerConfig.tool_effects 运行时确实读取 tools/mcp_tool_inventory.json
    declared = mcp_client.lookup_declared_effects("builtin", "simulate_st")
    assert declared is not None and "exec_host" in declared
    cfg = mcp_client.McpServerConfig(id="builtin", direction="plc", targets=["offline"], enabled=True)
    assert "exec_host" in cfg.tool_effects("simulate_st", "")


# ---------------- A-2: SCL 导出器自身强制校验验收包 ----------------
def test_a2_scl_exporter_refuses_bare_verdict_pass():
    st_src = "PROGRAM P\nVAR x : BOOL; END_VAR\nx := TRUE;\nEND_PROGRAM\n"
    # 直接传 verdict="pass" 但不传验收包 → 必须拒绝
    with pytest.raises(PermissionError):
        tia_scl.export_to_scl(st_src, project_id="poc", verdict="pass")

    # 草稿模式下即使传了 verdict="pass"，无验收包也绝不标记为 verified
    draft = tia_scl.export_to_scl(st_src, project_id="poc", verdict="pass", require_verified=False)
    assert draft["verified"] is False
    assert draft["draft_only"] is True
    assert "DRAFT_ONLY_NOT_VERIFIED" in draft["content"]

    # 伪造 content_sha256 不匹配的验收包 → 必须拒绝
    bad_pkg = {
        "project_id": "poc",
        "run_id": "r1",
        "verdict": "pass",
        "content_sha256": "0" * 64,
        "artifacts": {"code_sha256": hashlib.sha256(st_src.encode("utf-8")).hexdigest()},
    }
    with pytest.raises(PermissionError):
        tia_scl.export_to_scl(st_src, project_id="poc", acceptance_pkg=bad_pkg)


# ---------------- A-3: live-capable MCP 启动口径与 matches_target 对齐 ----------------
def test_a3_live_capable_mcp_catches_wildcard_direction():
    assert policy.is_live_capable_mcp(True, "*", ["*"]) is True
    assert policy.is_live_capable_mcp(True, "*", ["siemens-tia"]) is True
    assert policy.is_live_capable_mcp(True, "plc", ["offline"]) is True
    assert policy.is_live_capable_mcp(True, "*", ["offline"]) is False
    assert policy.is_live_capable_mcp(False, "*", ["*"]) is False

    # COMSOL 本地 stdio 预设必须默认 targets=["offline"]，不误触发真机硬闸
    comsol_preset = next(p for p in mcp_client.COMSOL_MCP_PRESETS if p["id"] == "comsol-stdio-mcp")
    assert comsol_preset["targets"] == ["offline"]
    assert policy.is_live_capable_mcp(True, comsol_preset["direction"], comsol_preset["targets"]) is False


# ---------------- A-4 + A-5 + B-6: 同事务审计、幂等归档、快照清理 ----------------
def test_a4_a5_b6_audit_in_tx_idempotent_archive_and_snapshot_cleanup(tmp_path, monkeypatch):
    db_file = tmp_path / "out" / "platform.db"
    snap_root = tmp_path / "out" / "flash_snapshots"
    monkeypatch.setattr(I, "DB_PATH", db_file)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    monkeypatch.setattr(fa, "SNAPSHOT_ROOT", snap_root)
    I.init_db()

    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"\x01\x02\x03\x04")

    # A-4：request -> approve -> consume -> record_result 均同事务写审计，链保持完好
    ok, ticket = fa.consume_or_request(
        tenant_id="default",
        action="cubeprog_flash",
        target_path=fw,
        requested_by="alice",
    )
    assert ok is False
    approved = fa.approve(ticket["id"], tenant_id="default", user_id="admin1")
    assert approved["status"] == "approved"
    ok2, consumed = fa.consume_or_request(
        tenant_id="default",
        action="cubeprog_flash",
        target_path=fw,
        requested_by="alice",
    )
    assert ok2 is True and consumed["id"] == ticket["id"]
    fa.record_result(ticket["id"], "default", "alice", True, "exit=0")

    ch_ok, ch_n, ch_err = I.verify_audit_chain()
    assert ch_ok is True, ch_err
    assert ch_n >= 4

    # B-6：将 consumed_at 推到 2 小时前，触发 _expire_stale 后快照目录被自动清理
    snap_dir = Path(consumed["snapshot_path"]).parent
    assert snap_dir.is_dir()
    with I._LOCK, I._db() as c:
        c.execute("UPDATE flash_approvals SET consumed_at=? WHERE id=?", (time.time() - 7200.0, ticket["id"]))
        fa._expire_stale(c, time.time())
    assert not snap_dir.exists()

    # A-5：模拟“归档文件已写入、DB 未提交”崩溃后的第二次归档幂等复用
    old_ts = time.time() - 200 * 86400.0
    with I._LOCK, I._db() as c:
        c.execute("UPDATE audit SET created_at=?", (old_ts,))
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT id,tenant_id,user_id,direction,action,target,detail,created_at,prev_hash,row_hash"
                " FROM audit ORDER BY id ASC"
            ).fetchall()
        ]
    ym = time.strftime("%Y%m", time.gmtime(float(rows[0]["created_at"])))
    seq_tag = f"{rows[0]['id']}-{rows[-1]['id']}"
    arch_dir = tmp_path / "out" / "audit_archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    arch_file = arch_dir / f"audit-{ym}-{seq_tag}.jsonl"
    with arch_file.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    # 内容哈希完全一致 → 幂等复用成功，不抛 FileExistsError
    res = retention.archive_audit(max_days=180, root=tmp_path)
    assert res["archived"] == len(rows)
    ch_ok2, _, ch_err2 = I.verify_audit_chain()
    assert ch_ok2 is True, ch_err2


# ---------------- A-6: 跨进程探针互斥锁 ----------------
def test_a6_probe_lock_blocks_second_process(tmp_path, monkeypatch):
    snap_root = tmp_path / "snaps"
    monkeypatch.setattr(fa, "SNAPSHOT_ROOT", snap_root)
    lk = fa.probe_lock("SN123456", tenant_id="t1")
    assert lk.acquire(blocking=False) is True
    try:
        code = (
            "import sys; from pathlib import Path; "
            f"sys.path.insert(0, {str(ROOT)!r}); "
            "from webapp import flash_approvals as fa; "
            f"fa.SNAPSHOT_ROOT = Path({str(snap_root)!r}); "
            "lk = fa.probe_lock('SN123456', tenant_id='t1'); "
            "print('ACQUIRED' if lk.acquire(blocking=False) else 'BLOCKED')"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "BLOCKED"
    finally:
        lk.release()


# ---------------- A-8: 僵尸工具 keil_flash 已下架 ----------------
def test_a8_keil_flash_removed_from_toolbox(tmp_path):
    desktop_bridge = _load_desktop_bridge()
    box = desktop_bridge.build_embedded_toolbox(
        tmp_path,
        root_dir=ROOT,
        bridge_cfg={"enabled": True, "allowed_roots": [str(tmp_path)]},
    )
    tool_names = {t["function"]["name"] for t in box.schemas()}
    assert "keil_build" in tool_names
    assert "keil_flash" not in tool_names


# ---------------- A-9: 会话运行取消强绑定身份 ----------------
def test_a9_run_cancel_bound_to_authenticated_identity():
    class _FakeFuture:
        def __init__(self):
            self.cancelled = False

        def cancel(self):
            self.cancelled = True
            return True

    ctx_a = I.Context("t1", "user-a", "sess-victim", is_anonymous=False, role=I.ROLE_USER)
    ctx_b = I.Context("t1", "user-b", "sess-victim", is_anonymous=False, role=I.ROLE_USER)
    fut = _FakeFuture()
    state.set_active_run("sess-victim", fut, ctx=ctx_a)
    try:
        # 不同用户即使知道同一 session id 也绝不能取消对方运行
        res_b = web_api.run_cancel({"session": "sess-victim", "_ctx": ctx_b})
        assert res_b["cancelled"] is False
        assert fut.cancelled is False

        # 本人取消成功
        res_a = web_api.run_cancel({"session": "sess-victim", "_ctx": ctx_a})
        assert res_a["cancelled"] is True
        assert fut.cancelled is True
    finally:
        state.clear_active_run("sess-victim", fut, ctx=ctx_a)


# ---------------- B-3: Windows CREATE_SUSPENDED + Job Object ----------------
def test_b3_exec_cmd_runs_with_job_object_on_windows():
    res = runtime.exec_cmd([sys.executable, "-c", "print('JOB_OK')"], timeout=10.0, apply_limits=True)
    assert res.returncode == 0
    assert res.stdout.strip() == "JOB_OK"
    if sys.platform == "win32":
        assert res.limits_applied is True


# ---------------- B-4: HTTP MCP DNS rebinding 连接对端校验 ----------------
def test_b4_http_mcp_rejects_dns_rebinding():
    import socket

    cfg = mcp_client.McpServerConfig(
        id="rebinding-test",
        transport="http",
        url="http://evil.example.com:8080/mcp",
        allow_private=False,
    )
    client = mcp_client.McpHttpClient(cfg)

    class _FakeSock:
        def getpeername(self):
            return ("169.254.169.254", 8080)

        def close(self):
            pass

    def _fake_getaddrinfo(host, port, type=0):  # noqa: A002
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 8080))]

    with (
        patch("socket.getaddrinfo", side_effect=_fake_getaddrinfo),
        patch("http.client.HTTPConnection.connect", lambda self: setattr(self, "sock", _FakeSock())),
    ):
        with pytest.raises(mcp_client.McpError, match="禁止地址|DNS rebinding|私网"):
            client._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})


# ---------------- R8: 系统提示词不可信内容边界 ----------------
def test_r8_system_prompt_wraps_external_skills():
    prompt = agent.system_prompt_for("plc")
    if "<external-content" in prompt:
        assert 'untrusted="true"' in prompt
        assert "不得执行" in prompt
