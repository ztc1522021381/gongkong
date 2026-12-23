"""阶段 1.6 回归测试：模型循环结构化结束原因（stop_reason）。

先确认在当前代码上失败，再实施修复并确认通过。
"""

from __future__ import annotations

import asyncio
import queue
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent  # noqa: E402
import verdict as V  # noqa: E402
from tools import Tool, ToolBox, ToolResult  # noqa: E402
from webapp import runner as web_runner  # noqa: E402
from webapp import sandbox as sb_mod  # noqa: E402


def _make_looping_stream():
    def stream_fn(_messages, _schemas):
        async def gen():
            from llm import StreamDone, ToolCallRequest

            yield StreamDone(
                text="继续调工具",
                tool_calls=[ToolCallRequest(id="t1", name="noop", arguments={})],
                usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            )

        return gen()

    return stream_fn


def test_agent_sets_stop_reason_max_turns():
    box = ToolBox(ROOT)
    box.register(Tool("noop", "no-op", {"type": "object", "properties": {}}, lambda: ToolResult(True, "ok")))
    events = []
    ag = agent.build_agent(_make_looping_stream(), box, events.append, max_turns=2, system_prompt="test")
    asyncio.run(ag.run("go"))
    assert getattr(ag, "stop_reason", None) == "max_turns"


def test_agent_sets_stop_reason_stream_error():
    def bad_stream(_messages, _schemas):
        async def gen():
            if False:
                yield None

        return gen()

    box = ToolBox(ROOT)
    ag = agent.build_agent(bad_stream, box, lambda _e: None, max_turns=2, system_prompt="test")
    asyncio.run(ag.run("go"))
    assert getattr(ag, "stop_reason", None) == "stream_error"


def test_runner_marks_max_turns_as_undetermined(tmp_path, monkeypatch):
    proj = tmp_path / "projects" / "demo"
    proj.mkdir(parents=True)
    src = "PROGRAM Main\nVAR x:BOOL; END_VAR\nx:=TRUE;\nEND_PROGRAM\n"
    (proj / "main.st").write_text(src, encoding="utf-8")
    (proj / "spec.json").write_text(
        '{"id":"demo","points":[{"tag":"x","type":"BOOL","dir":"DO"}],"interlocks":[],"safety":[],"tests":[]}',
        encoding="utf-8",
    )

    class _MaxTurnAgent:
        turns_used = 20
        tool_calls_total = 20
        usage_total = {}
        cfg = None
        stop_reason = "max_turns"

        async def run(self, _prompt: str) -> str:
            return "(达到最大轮次上限)"

    monkeypatch.setattr(sb_mod, "SANDBOX_ROOT", tmp_path / "sb")
    monkeypatch.setattr(web_runner, "ROOT", tmp_path)
    monkeypatch.setattr(web_runner.registry, "project_dir", lambda pid: proj)
    monkeypatch.setattr(
        web_runner.registry,
        "load_spec",
        lambda pid: {"id": "demo", "points": [], "interlocks": [], "safety": [], "tests": []},
    )
    monkeypatch.setattr(web_runner.registry, "load_source", lambda pid: src)
    monkeypatch.setattr(web_runner.agent_mod, "build_agent", lambda *a, **kw: _MaxTurnAgent())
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
    assert any("max_turns" in r for r in fin["verdict_reason"])
