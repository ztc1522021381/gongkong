"""阶段 1.1 回归测试：PLC 收尾只认一份代码（webapp/evidence.py）。

先在 v17.5 上验证全部失败，再实施修复并确认通过。
"""

from __future__ import annotations

import hashlib
import json
import queue
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import points  # noqa: E402
import verdict as V  # noqa: E402
from webapp import sandbox as sb_mod  # noqa: E402


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def test_sandbox_copies_old_candidate_as_agent_base_st_only(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "main.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    (proj / "agent.st").write_text("PROGRAM OldCand\nEND_PROGRAM\n", encoding="utf-8")
    monkeypatch.setattr(sb_mod, "SANDBOX_ROOT", tmp_path / "sb")
    sb = sb_mod.Sandbox("r1", proj).create()
    try:
        assert sb.exists("agent.st") is False, "旧候选版不应再伪装成本次保存的 agent.st"
        assert sb.read("agent.base.st") == "PROGRAM OldCand\nEND_PROGRAM\n"
    finally:
        sb.destroy()


def test_decide_verdict_rejects_evidence_mismatch():
    sha_a = _sha("code A")
    sha_b = _sha("code B")
    dec = V.decide_verdict(
        rules=[{"name": "R1", "kind": "interlock", "state": V.EXECUTED_PASS, "source_sha256": sha_a}],
        scenes={
            "ran": True,
            "results": [{"name": "T1", "verdict": "pass", "killed": 1, "source_sha256": sha_b}],
            "mutants": {"ran": True, "killed": 1, "tried": 1},
        },
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": True, "sha256": "c" * 64},
        agent_ok=True,
        expected_rule_count=1,
        subject_sha256=sha_b,
    )
    assert dec["verdict"] == V.UNDETERMINED
    assert any("evidence_mismatch" in r for r in dec["reasons"])


def test_merge_stimulus_rules_rejects_mismatched_source_sha256():
    sha_a = _sha("code A")
    sha_b = _sha("code B")
    base = [{"id": "r1", "name": "R1", "kind": "interlock", "state": V.UNCOVERED, "source_sha256": sha_a}]
    tests = [
        {
            "name": "T1",
            "verdict": "pass",
            "source_sha256": sha_b,
            "rule_records": [{"id": "r1", "name": "R1", "kind": "interlock", "state": V.EXECUTED_PASS}],
        }
    ]
    with pytest.raises(ValueError, match="evidence_mismatch"):
        points.merge_stimulus_rules(base, tests, source_sha256=sha_b)


def test_runner_no_candidate_saved_even_with_old_agent_st(tmp_path, monkeypatch):
    """工程里有旧 agent.st，但本次模型只聊天不保存 → 结论必须是 undetermined（no_candidate_saved）。"""
    from webapp import runner as web_runner

    proj = tmp_path / "projects" / "demo"
    proj.mkdir(parents=True)
    (proj / "main.st").write_text("PROGRAM Main\nVAR x:BOOL; END_VAR\nx:=TRUE;\nEND_PROGRAM\n", encoding="utf-8")
    (proj / "agent.st").write_text("PROGRAM Old\nVAR x:BOOL; END_VAR\nx:=TRUE;\nEND_PROGRAM\n", encoding="utf-8")
    (proj / "spec.json").write_text(
        json.dumps(
            {
                "id": "demo",
                "points": [{"tag": "x", "type": "BOOL", "dir": "DO"}],
                "interlocks": [],
                "safety": [],
                "tests": [],
            }
        ),
        encoding="utf-8",
    )

    class _FakeAgent:
        turns_used = 1
        tool_calls_total = 0
        usage_total = {}
        cfg = None

        async def run(self, _prompt: str) -> str:
            return "我只是聊了聊天，没有保存任何代码。"

    monkeypatch.setattr(sb_mod, "SANDBOX_ROOT", tmp_path / "sb")
    monkeypatch.setattr(web_runner, "ROOT", tmp_path)
    monkeypatch.setattr(web_runner.registry, "project_dir", lambda pid: proj)
    monkeypatch.setattr(
        web_runner.registry, "load_spec", lambda pid: json.loads((proj / "spec.json").read_text("utf-8"))
    )
    monkeypatch.setattr(web_runner.registry, "agent_source", lambda pid: (proj / "agent.st").read_text("utf-8"))
    monkeypatch.setattr(web_runner.registry, "load_source", lambda pid: (proj / "main.st").read_text("utf-8"))
    monkeypatch.setattr(web_runner.agent_mod, "build_agent", lambda *a, **kw: _FakeAgent())
    monkeypatch.setattr(web_runner.llm.LlmConfig, "load", classmethod(lambda cls, r: None))
    monkeypatch.setattr(web_runner.llm, "make_stream_fn", lambda cfg: None)
    monkeypatch.setattr(web_runner, "_collect_mcp_configs", lambda *a, **kw: [])

    q: queue.Queue[dict] = queue.Queue()
    with (
        patch("webapp.store.write_acceptance", return_value=None),
        patch("webapp.store.write_artifact", return_value={}),
    ):
        web_runner.run_task_blocking("demo", q, prompt="test", direction_id="plc", session_id="s1")

    events = []
    while not q.empty():
        ev = q.get_nowait()
        if ev is not None:
            events.append(ev)
    fin = next(e for e in events if e.get("kind") == "finish")
    assert fin["verdict"] == V.UNDETERMINED
    assert any("no_candidate_saved" in r for r in fin["verdict_reason"])
