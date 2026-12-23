"""阶段 4 回归测试：
- 4.2：pio test 固定带 --without-uploading，发现自定义 upload_command/extra_scripts 拒绝
- 4.3：探针锁全机一把（不同租户用同一序列号必须互斥）
- 4.1：审批单保存脱敏后的完整参数（密钥不落原文），执行结果可回写
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import flash_approvals as fa  # noqa: E402
from webapp import identity as I  # noqa: E402


def _load_emb_tools():
    p = ROOT / "directions" / "embedded" / "tools.py"
    spec = importlib.util.spec_from_file_location("_test_emb_tools_s4", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_test_emb_tools_s4"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_test_emb_tools_s4", None)
    return mod


def test_42_pio_test_always_passes_without_uploading_and_blocks_upload_hooks(tmp_path, monkeypatch):
    emb_tools = _load_emb_tools()
    (tmp_path / "platformio.ini").write_text("[env:stm32]\nplatform = ststm32\n", encoding="utf-8")
    recorded_cmds: list[list[str]] = []

    def _fake_run(cmd, cwd, timeout, label):
        recorded_cmds.append(list(cmd))
        m = MagicMock()
        m.returncode = 0
        m.stdout = ""
        m.stderr = ""
        return m

    monkeypatch.setattr(emb_tools, "toolchain_status", lambda: {"ok": True, "blocking_missing": [], "gcc": ""})
    monkeypatch.setattr(emb_tools, "_run", _fake_run)
    emb_tools.test(tmp_path)
    assert recorded_cmds, "应执行 pio test"
    assert "--without-uploading" in recorded_cmds[0], f"缺少 --without-uploading：{recorded_cmds[0]}"

    # 若 platformio.ini 配了 upload_command 或 extra_scripts，必须拒绝
    (tmp_path / "platformio.ini").write_text(
        "[env:stm32]\nplatform = ststm32\nupload_command = evil_flash\n",
        encoding="utf-8",
    )
    res_bad = emb_tools.test(tmp_path)
    assert res_bad.ok is False
    assert "upload_command" in res_bad.content or "extra_scripts" in res_bad.content


def test_43_probe_lock_is_machine_wide_across_tenants(tmp_path, monkeypatch):
    monkeypatch.setattr(fa, "SNAPSHOT_ROOT", tmp_path / "snaps")
    lk_a = fa.probe_lock("SN998877", tenant_id="tenant-a")
    lk_b = fa.probe_lock("SN998877", tenant_id="tenant-b")
    assert lk_a._lock_path == lk_b._lock_path, "不同租户对同一探针必须共享全机同一把锁"
    assert str(tmp_path / "snaps") == str(lk_a._lock_path.parent)


def test_41_action_approval_stores_redacted_payload(tmp_path, monkeypatch):
    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    monkeypatch.setattr(fa, "SNAPSHOT_ROOT", tmp_path / "snaps")
    I.init_db()

    ok, rec = fa.consume_or_request_action(
        tenant_id="default",
        action="mcp:modbus:write_coils",
        payload_desc="modbus.write_coils",
        payload_obj={"addr": 10, "value": 1, "api_key": "SUPER-SECRET-41"},
        requested_by="alice",
    )
    assert ok is False
    pr = rec.get("payload_redacted") or ""
    assert "SUPER-SECRET-41" not in pr, "审批单不应保存密钥原文"
    parsed = json.loads(pr)
    assert parsed["addr"] == 10
    assert parsed["api_key"]["redacted"] is True
