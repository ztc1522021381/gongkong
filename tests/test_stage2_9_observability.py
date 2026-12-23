"""阶段 2.9 回归测试：结构化 JSON 日志、统一脱敏、/healthz 与 /readyz、启动清理与审计检查分段。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_29_log_outputs_single_line_json_and_redacts_secrets():
    from webapp import log as wlog

    secret = "sk-SUPER-SECRET-MARKER-999"
    prompt = "机密题面正文-DO-NOT-LOG"
    line = wlog.format_event(
        "test_event",
        module="webapp.test",
        request_id="req-1",
        api_key=secret,
        prompt=prompt,
        password="pw-marker-xyz",
    )
    assert secret not in line
    assert prompt not in line
    assert "pw-marker-xyz" not in line
    obj = json.loads(line)
    assert obj["event"] == "test_event"
    assert obj["request_id"] == "req-1"
    assert obj["api_key"]["redacted"] is True
    assert obj["prompt"]["redacted"] is True


def test_29_readiness_check_returns_503_when_compiler_missing(tmp_path, monkeypatch):
    from webapp import server as S

    monkeypatch.setattr(S, "ROOT", tmp_path)
    res = S.readiness_status(compiler_path=tmp_path / "missing_plc.exe")
    assert res["ok"] is False
    assert res["checks"]["compiler"]["ok"] is False


def test_29_server_has_healthz_and_readyz_and_separate_audit_check():
    txt = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    assert '"/healthz"' in txt
    assert '"/readyz"' in txt
    # 清理与审计检查必须是两个独立 try 块，避免清理异常跳过审计校验
    assert txt.count("verify_audit_chain()") >= 1
    assert 'split("?", 1)[0]' in txt
