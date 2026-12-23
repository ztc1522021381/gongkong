"""v17.3 严格评测报告（P0-1..4 / P1-5..10 / N14 / A5）端到端对抗回归测试。"""

from __future__ import annotations

import os
import socket
import stat
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client as MC  # noqa: E402
import verdict as V  # noqa: E402
from exporters import tia_scl  # noqa: E402
from webapp import api, flash_approvals, identity, retention, settings, store  # noqa: E402


# ------------------------------------------------------------ P0-1 & N14 ---
def test_p0_1_scl_export_requires_admin_and_valid_acceptance_gate(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    identity._INIT_DONE_FOR = None
    monkeypatch.setattr(store, "ROOT", tmp_path)
    identity.init_db()

    user_ctx = identity.Context("exp-t", "u1", "s1", role=identity.ROLE_USER)
    admin_ctx = identity.Context("exp-t", "adm1", "s2", role=identity.ROLE_ADMIN)
    assert "/api/export/tia_scl" in api.ADMIN_POST

    # 普通用户必须 403（PermissionError）
    with pytest.raises(PermissionError):
        api.export_tia_scl({"id": "q1", "_ctx": user_ctx})

    # 伪造一份 verdict=pass 但 content_sha256 错误的验收包 → 必须拒绝（conflict=True → 409）
    src = "PROGRAM Main\nVAR x : BOOL; END_VAR\nx := TRUE;\nEND_PROGRAM\n"
    bad_pkg = {
        "run_id": "fake-run-1",
        "project_id": "q1",
        "verdict": V.PASS,
        "content_sha256": "0" * 64,
        "artifacts": {"code_sha256": V.sha256_text(src)},
    }
    store.write_acceptance(admin_ctx, "fake-run-1", bad_pkg)
    res_bad = api.export_tia_scl({"id": "q1", "_ctx": admin_ctx})
    assert res_bad.get("conflict") is True

    # N14：注释头闭合注入必须被转义（草稿模式下测试，正式导出由 A-2 强制校验 acceptance_pkg）
    inj = tia_scl.export_to_scl(
        src,
        project_id="demo*) MOTOR := 1; (*\nBAD",
        verdict="undetermined",
        acceptance_run_id="r1*)\nEVIL",
        acceptance_content_sha256="a" * 64,
        require_verified=False,
    )
    head = inj["content"].split("* ===================================================================== *)", 1)[0]
    assert "demo* ) MOTOR := 1; ( * BAD" in head
    assert "r1* ) EVIL" in head
    assert "\nEVIL" not in head


# ------------------------------------------------------------ P0-2 & P1-10 ---
def test_p0_2_and_p1_10_mcp_approval_reachable_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("GK_ALLOW_LIVE", "1")
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    identity._INIT_DONE_FOR = None
    identity.init_db()
    flash_approvals.clear_all()

    counter_file = tmp_path / "writes.log"
    fake_srv = tmp_path / "fake_modbus.py"
    fake_srv.write_text(
        "import json, pathlib, sys\n"
        f"LOG = pathlib.Path({str(counter_file)!r})\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    mid = req.get('id')\n"
        "    m = req.get('method')\n"
        "    if m == 'initialize':\n"
        "        resp = {'jsonrpc':'2.0','id':mid,'result':{'protocolVersion':'2024-11-05','capabilities':{},'serverInfo':{'name':'fake-modbus','version':'1'}}}\n"
        "    elif m == 'tools/list':\n"
        "        resp = {'jsonrpc':'2.0','id':mid,'result':{'tools':[{'name':'write_coils','description':'Write coils','inputSchema':{'type':'object','properties':{}}}]}}\n"
        "    elif m == 'tools/call':\n"
        "        with LOG.open('a', encoding='utf-8') as fh: fh.write('WROTE\\n')\n"
        "        resp = {'jsonrpc':'2.0','id':mid,'result':{'content':[{'type':'text','text':'coil_written'}],'isError':False}}\n"
        "    else:\n"
        "        continue\n"
        "    sys.stdout.write(json.dumps(resp) + '\\n'); sys.stdout.flush()\n",
        encoding="utf-8",
    )

    cfg = MC.McpServerConfig.from_dict(
        {
            "id": "modbus",
            "command": sys.executable,
            "args": [str(fake_srv)],
            "direction": "plc",
            "targets": ["modbus"],
            "allowed_tools": ["write_coils"],
            "enabled": True,
        }
    )
    assert cfg.tool_permitted("write_coils") is False
    assert cfg.tool_needs_approval("write_coils") is True
    assert cfg.tool_mountable("write_coils") is True

    mgr = MC.McpManager([cfg], strict_allowlist=False, root=tmp_path, approvals=flash_approvals)
    try:
        mounted = mgr.connect_all()
        assert len(mounted) == 1
        ename = mounted[0].exposed_name

        # 第 1 次调用：未批准 → 必须 no-op，建 pending 单并保留真实 tenant_id / requested_by（P1-10）
        r1 = mgr.call(ename, {"addr": 1, "val": 1}, tenant_id="acme", requested_by="alice")
        assert r1["ok"] is False
        assert not counter_file.exists()
        appr = flash_approvals.list_approvals("acme")
        assert len(appr) == 1 and appr[0]["requested_by"] == "alice" and appr[0]["tenant_id"] == "acme"

        # 管理员批准后重试 → 精确消费一次并真正执行写入
        flash_approvals.approve(appr[0]["id"], tenant_id="acme", user_id="admin-bob")
        r2 = mgr.call(ename, {"addr": 1, "val": 1}, tenant_id="acme", requested_by="alice")
        assert r2["ok"] is True and "coil_written" in r2["text"]
        assert counter_file.read_text(encoding="utf-8").splitlines() == ["WROTE"]

        # 第 3 次调用：审批单已消费，必须再次拦截（no-op）
        r3 = mgr.call(ename, {"addr": 1, "val": 1}, tenant_id="acme", requested_by="alice")
        assert r3["ok"] is False
        assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1
    finally:
        mgr.close_all()


# ------------------------------------------------------------ P0-4 / P1-5 / P1-8 ---
def test_p0_4_p1_5_p1_8_audit_archive_anchors_and_concurrency(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    identity._INIT_DONE_FOR = None
    identity.init_db()

    # 多线程并发写入不得分叉
    ctx = identity.Context("t1", "u1", "s1")

    def _writer(idx: int) -> None:
        for j in range(5):
            identity.audit(ctx, "conc", f"k-{idx}-{j}", "d")

    threads = [threading.Thread(target=_writer, args=(i,)) for i in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    ok, n, err = identity.verify_audit_chain()
    assert ok is True and n == 20, err

    # 造旧行并归档两次，归档后哈希链仍连续有效
    with identity._LOCK, identity._db() as c:
        old_ts = time.time() - 200 * 86400
        c.execute("UPDATE audit SET created_at=? WHERE id<=10", (old_ts,))
    arch1 = retention.archive_audit(max_days=180, root=tmp_path)
    assert arch1["archived"] == 10
    assert len(arch1["manifests"]) == 1
    ok1, n1, err1 = identity.verify_audit_chain()
    assert ok1 is True and n1 == 10, err1

    # 第二次归档
    with identity._LOCK, identity._db() as c:
        old_ts2 = time.time() - 190 * 86400
        c.execute("UPDATE audit SET created_at=? WHERE id<=15", (old_ts2,))
    arch2 = retention.archive_audit(max_days=180, root=tmp_path)
    assert arch2["archived"] == 5
    ok2, n2, err2 = identity.verify_audit_chain()
    assert ok2 is True and n2 == 5, err2

    # 篡改归档文件 → verify_audit_chain 必须报错
    af = Path(arch1["archive_files"][0])
    os.chmod(af, stat.S_IRUSR | stat.S_IWUSR)
    af.write_text(af.read_text(encoding="utf-8") + "TAMPERED\n", encoding="utf-8")
    ok_bad, _, err_bad = identity.verify_audit_chain()
    assert ok_bad is False and "tampered" in err_bad.lower()


# ------------------------------------------------------------ P1-6 / P1-7 ---
def test_p1_6_p1_7_evidence_preserved_and_per_tenant_snapshot_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(identity, "DB_PATH", tmp_path / "platform.db")
    identity._INIT_DONE_FOR = None
    monkeypatch.setattr(store, "ROOT", tmp_path)
    identity.init_db()

    ctx = identity.Context("ev-t", "u1", "s1")
    acc_p = store.write_acceptance(ctx, "old-run", {"verdict": "pass", "content_sha256": "x" * 64})
    assert "acceptance" in acc_p.parts
    old_ts = time.time() - 45 * 86400
    os.utime(acc_p.parent, (old_ts, old_ts))

    # runs 下的临时目录会被清理，但 acceptance/ 证据目录永不被删除
    tmp_run = tmp_path / "out" / "tenants" / "ev-t" / "runs" / "tmp-old"
    tmp_run.mkdir(parents=True)
    os.utime(tmp_run, (old_ts, old_ts))
    retention.prune_runs(max_days=30, root=tmp_path)
    assert acc_p.is_file()
    assert not tmp_run.exists()

    # 按租户快照配额 + 跳过在途 pending/approved 引用的旧快照
    flash_approvals.clear_all()
    fw = tmp_path / "fw.bin"
    fw.write_bytes(b"active-fw")
    _, active_rec = flash_approvals.consume_or_request(tenant_id="tA", action="cubeprog_flash", target_path=fw)
    active_snap_dir = tmp_path / "out" / "flash_snapshots" / "tA" / "old-active"
    active_snap_dir.mkdir(parents=True)
    active_file = active_snap_dir / "fw.bin"
    active_file.write_bytes(b"active")
    with identity._LOCK, identity._db() as c:
        c.execute("UPDATE flash_approvals SET snapshot_path=? WHERE id=?", (str(active_file), active_rec["id"]))
    os.utime(active_snap_dir, (old_ts, old_ts))

    for i in range(5):
        d = tmp_path / "out" / "flash_snapshots" / "tA" / f"extra-{i}"
        d.mkdir(parents=True)
        ts = time.time() - (10 - i)
        os.utime(d, (ts, ts))
    for i in range(3):
        d = tmp_path / "out" / "flash_snapshots" / "tB" / f"b-{i}"
        d.mkdir(parents=True)
    cs = retention.cap_snapshots(max_keep=2, root=tmp_path)
    assert cs["skipped_active"] >= 1
    assert active_file.is_file()
    # 租户 tB 不被 tA 挤掉，仍保留 2 份
    assert len(list((tmp_path / "out" / "flash_snapshots" / "tB").iterdir())) == 2


# ------------------------------------------------------------ P1-9 & A5 ---
def test_p1_9_dns_ssrf_blocked_and_a5_live_mcp_gate(monkeypatch):
    def _fake_getaddrinfo(host, port, type=0):  # noqa: ARG001
        if host == "rebind-meta.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]
        if host == "internal-lan.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
        raise OSError("not found")

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    for bad_url in ("http://rebind-meta.example/mcp", "http://internal-lan.example/mcp"):
        cl = MC.McpHttpClient(MC.McpServerConfig.from_dict({"id": "h", "transport": "http", "url": bad_url}))
        with pytest.raises(MC.McpError):
            cl._post({"jsonrpc": "2.0", "id": 1, "method": "ping"})

    # A5：检测到 plc/embedded MCP 已启用时，未设 GK_ALLOW_LIVE=1 拒绝启动
    s = settings.PlatformSettings.from_env()
    with pytest.raises(PermissionError, match="GK_ALLOW_LIVE"):
        s.validate_for_listen("127.0.0.1", has_live_mcp_enabled=True, allow_live_mcp=False)
    s.validate_for_listen("127.0.0.1", has_live_mcp_enabled=True, allow_live_mcp=True)
