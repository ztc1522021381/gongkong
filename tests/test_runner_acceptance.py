"""runner 收尾路径：不联网，用桩 LLM 跑一次完整 agent，验证验收包真的落盘。

桩 LLM 依次返回：validate_st → simulate_st → save_file → 收尾文本。
这样能覆盖 run_task_blocking 里「规则四态 + 场景用例 + 变异 + 编译器 → 三态结论 → 验收包」整条链。
"""
from __future__ import annotations

import asyncio
import json
import queue
from pathlib import Path

import pytest

import compiler_probe
import registry
import verdict as V
from webapp import runner

ROOT = Path(__file__).resolve().parent.parent
_COMPILER_STATUS = compiler_probe.compiler_status(compiler_probe.find_compiler(ROOT))
_NEED_COMPILER = pytest.mark.skipif(
    not _COMPILER_STATUS["ok"],
    reason=f"需要真实编译器：{_COMPILER_STATUS.get('reason')}",
)


def _src(pid: str) -> str:
    return registry.load_source(pid)


class _Stub:
    """把固定的一串工具调用当成模型的输出。"""

    def __init__(self, pid: str):
        src = _src(pid)
        self.steps = [
            {"text": "", "calls": [("validate_st", {"source": src})]},
            {"text": "", "calls": [("simulate_st", {"source": src, "cycles": 30})]},
            {"text": "", "calls": [("save_file", {"source": src})]},
            {"text": "已保存候选版。", "calls": []},
        ]
        self.i = 0

    def __call__(self, messages, schemas):
        step = self.steps[min(self.i, len(self.steps) - 1)]
        self.i += 1

        async def gen():
            from llm import StreamDone, ToolCallRequest

            calls = [ToolCallRequest(id=f"c{i}", name=n, arguments=a) for i, (n, a) in enumerate(step["calls"])]
            yield StreamDone(text=step["text"], tool_calls=calls,
                             usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

        return gen()


@pytest.fixture()
def stub_agent(monkeypatch):
    monkeypatch.setattr(runner.llm, "LlmConfig", type("C", (), {"load": staticmethod(lambda _r: None)}))
    monkeypatch.setattr(runner.llm, "make_stream_fn", lambda _cfg: _Stub("q2"))
    # 把 agent 绑到 q2；签名要接受 direction_id（按方向读提示词）
    real_build = runner.agent_mod.build_agent

    def build(stream_fn, box, emit, max_turns=20, **kw):
        return real_build(_Stub("q2"), box, emit, max_turns=20,
                          system_prompt=kw.get("system_prompt") or "桩提示词")

    monkeypatch.setattr(runner.agent_mod, "build_agent", build)


@_NEED_COMPILER
def test_runner_writes_acceptance_and_three_state(stub_agent, monkeypatch):
    monkeypatch.setattr(runner, "AGENT_TIMEOUT", 120)
    q: "queue.Queue[dict]" = queue.Queue()
    runner.run_task_blocking("q2", q, None)
    events = []
    while True:
        item = q.get(timeout=30)
        if item is None:
            break
        events.append(item)
    fin = next((e for e in events if e.get("kind") == "finish"), None)
    assert fin is not None, [e.get("kind") for e in events]
    # 场景用例与 stimulus_test_ids 融合进规则四态：q2 全量用例过关且杀伤变异 → 整次 verdict=pass
    assert fin["verdict"] == "pass", fin.get("verdict_reason")
    assert fin["ok"] is True
    assert fin["run_id"] and fin["acceptance_path"]
    pkg = json.loads(Path(fin["acceptance_path"]).read_text(encoding="utf-8"))
    assert pkg["verdict"] == "pass"
    assert pkg["acceptance_version"] == V.ACCEPTANCE_VERSION
    assert pkg["rules_summary"]["rules_total"] == 4
    assert pkg["rules_summary"]["rules_passed"] == 4
    assert all(r.get("stimulus_test_ids") for r in pkg["rules"])
    # 规格声明的规则条数必须记进验收包，判定器交回的条数要与它相等
    assert pkg["rules_declared"] == 4
    assert pkg["rules_summary"]["rules_total"] == pkg["rules_declared"]
    # 整包哈希：写入后不可修改
    assert pkg["content_sha256"] and len(pkg["content_sha256"]) == 64
    body = {k: v for k, v in pkg.items() if k != "content_sha256"}
    assert pkg["content_sha256"] == V.sha256_text(
        json.dumps(body, ensure_ascii=False, sort_keys=True, default=str))
    assert pkg["artifacts"]["compiler_sha256"] and pkg["artifacts"]["compiler_lfs_pointer"] is False
    assert pkg["artifacts"]["time_base"] == "scan_cycle"
    # 场景用例真的在收尾跑了（不是旁路按钮）
    assert pkg["scenes"]["ran"] is True
    assert pkg["mutants"]["tried"] > 0


@_NEED_COMPILER
def test_runner_uncovered_rule_without_stimulus_is_undetermined(stub_agent, monkeypatch):
    """没有场景激励覆盖、仿真也没触发的规则保持 uncovered → 整次必须 undetermined。"""
    monkeypatch.setattr(runner, "AGENT_TIMEOUT", 120)
    orig_load_spec = runner.registry.load_spec

    def spec_without_tests(pid: str) -> dict:
        sp = json.loads(json.dumps(orig_load_spec(pid)))
        sp["tests"] = []
        return sp

    monkeypatch.setattr(runner.registry, "load_spec", spec_without_tests)
    q: "queue.Queue[dict]" = queue.Queue()
    runner.run_task_blocking("q2", q, None)
    events = []
    while True:
        item = q.get(timeout=30)
        if item is None:
            break
        events.append(item)
    fin = next((e for e in events if e.get("kind") == "finish"), None)
    assert fin is not None, [e.get("kind") for e in events]
    assert fin["verdict"] == "undetermined", fin.get("verdict_reason")
    assert fin["ok"] is False
    assert any("rule_uncovered" in r for r in fin["verdict_reason"]), fin["verdict_reason"]


def test_runner_missing_compiler_writes_undetermined_acceptance(stub_agent, monkeypatch, tmp_path):
    """缺编译器时 runner 不能 fatal，必须写出未判定验收包并正常 finish。"""
    monkeypatch.setattr(runner, "AGENT_TIMEOUT", 120)
    monkeypatch.setattr(runner.run_plc, "PLC_EXE", tmp_path / "missing_plc.exe")
    q: "queue.Queue[dict]" = queue.Queue()
    runner.run_task_blocking("q2", q, None)
    events = []
    while True:
        item = q.get(timeout=30)
        if item is None:
            break
        events.append(item)
    assert not any(e.get("kind") == "fatal" for e in events), events
    fin = next((e for e in events if e.get("kind") == "finish"), None)
    assert fin is not None, [e.get("kind") for e in events]
    assert fin["verdict"] == "undetermined"
    assert fin["ok"] is False
    assert any("compiler_unavailable" in r or "rules_count_mismatch" in r or "rules_empty" in r
               for r in fin["verdict_reason"]), fin["verdict_reason"]
    pkg = json.loads(Path(fin["acceptance_path"]).read_text(encoding="utf-8"))
    assert pkg["verdict"] == "undetermined"
    assert pkg["artifacts"]["compiler_reason"] == "missing"


def test_runner_timeout_is_undetermined_not_replay(monkeypatch):
    """超时如实标未判定，不再回放旧记录（录播已从产品里删掉）。"""

    def slow_stream(_messages, _schemas):
        async def gen():
            from llm import StreamDone

            await asyncio.sleep(0.5)
            yield StreamDone(text="太慢了", tool_calls=[],
                             usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

        return gen()

    monkeypatch.setattr(runner.llm, "LlmConfig", type("C", (), {"load": staticmethod(lambda _r: None)}))
    monkeypatch.setattr(runner.llm, "make_stream_fn", lambda _cfg: slow_stream)
    monkeypatch.setattr(runner, "AGENT_TIMEOUT", 0.02)
    q: "queue.Queue[dict]" = queue.Queue()
    runner.run_task_blocking("q2", q, None)
    fin = None
    while True:
        item = q.get(timeout=30)
        if item is None:
            break
        if item.get("kind") == "finish":
            fin = item
    assert fin is not None
    assert fin["timed_out"] is True
    assert fin["verified"] is False
    assert fin["verdict"] == "undetermined"
    assert fin["ok"] is False
    assert any("run_timeout" in r for r in fin["verdict_reason"]), fin["verdict_reason"]
    # 不再有录播：不能把旧记录当成这次的结果
    assert "录播" not in (fin.get("text") or "")
    assert "replay_of" not in fin
