"""结论模型 verdict.py：规则四态、三态汇总、结构化校验、验收包。

纯函数，不需要编译器。全部是改进方案第 3、4、5 章的可执行形式。
"""

import json

import pytest

import verdict as V


# ------------------------------------------------------------ 结构化校验 ---
def _tags():
    return {"SafetyDoor", "BeltRun", "LampRed", "CylDown", "StartBtn"}


def test_validate_ok_rule():
    r = {
        "name": "安全门",
        "kind": "interlock",
        "scope": {"type": "any"},
        "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
        "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
    }
    assert V.validate_structured_rule(r, tags=_tags(), state_var="state") == []


@pytest.mark.parametrize(
    "mut,frag",
    [
        ({"trigger": {}}, "trigger 必须有非空的"),
        ({"trigger": {"all_of": []}}, "trigger 必须有非空的"),
        ({"trigger": {"all_of": [{"tag": "SafetyDoor", "op": "!!", "value": 0}]}}, "比较符"),
        ({"trigger": {"all_of": [{"tag": "Ghost", "op": "=", "value": 0}]}}, "不在本项目 points[]"),
        ({"trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": -1}}, "hold_ms"),
        ({"trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 1.5}}, "hold_ms"),
        ({"expect": {"timing": "next_cycle", "all_of": []}}, "expect.all_of 不能为空"),
        ({"expect": {"timing": "tomorrow", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]}}, "expect.timing"),
        (
            {"expect": {"timing": "next_cycle", "all_of": [{"tag": "Ghost", "op": "=", "value": 0}]}},
            "不在本项目 points[]",
        ),
    ],
)
def test_validate_rejects(mut, frag):
    r = {
        "name": "x",
        "kind": "interlock",
        "scope": {"type": "any"},
        "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
        "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
    }
    r.update(mut)
    errs = V.validate_structured_rule(r, tags=_tags(), state_var="state")
    assert errs and any(frag in e for e in errs), errs


def test_any_of_allowed():
    """氢氮比越限：OR 条件，旧正则一次只认一个比较。"""
    r = {
        "name": "氢氮比越限",
        "kind": "interlock",
        "scope": {"type": "any"},
        "trigger": {
            "any_of": [{"tag": "SafetyDoor", "op": "<", "value": 2.0}, {"tag": "SafetyDoor", "op": ">", "value": 3.2}],
            "hold_ms": 0,
        },
        "expect": {"timing": "next_cycle", "all_of": [{"tag": "LampRed", "op": "=", "value": 1}]},
    }
    assert V.validate_structured_rule(r, tags=_tags(), state_var="state") == []


def test_both_all_of_and_any_of_rejected():
    r = {
        "name": "x",
        "kind": "interlock",
        "scope": {"type": "any"},
        "trigger": {
            "all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}],
            "any_of": [{"tag": "StartBtn", "op": "=", "value": 1}],
            "hold_ms": 0,
        },
        "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
    }
    errs = V.validate_structured_rule(r, tags=_tags(), state_var="state")
    assert any("不能同时有" in e for e in errs)


def test_state_var_is_a_legal_tag():
    """「回 S0」必须落到 state_var 上，state 不在 points[] 里也允许。"""
    r = {
        "name": "LevelLow 触发",
        "kind": "interlock",
        "scope": {"type": "any"},
        "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 1}], "hold_ms": 0},
        "expect": {"timing": "next_cycle", "all_of": [{"tag": "state", "op": "=", "value": 0}]},
    }
    assert V.validate_structured_rule(r, tags=_tags(), state_var="state") == []


# --------------------------------------------------- 旧散文 → 结构化 --------
def test_legacy_to_structured_ok():
    s = V.legacy_to_structured({"name": "安全门", "rule": "SafetyDoor=0 → 下一周期 BeltRun=0、LampRed=1"})
    assert s["trigger"]["all_of"] == [{"tag": "SafetyDoor", "op": "=", "value": 0.0}]
    assert s["expect"]["timing"] == "next_cycle"
    assert len(s["expect"]["all_of"]) == 2
    assert s["legacy_derived"] is True


def test_legacy_hold_and_scope():
    s = V.legacy_to_structured(
        {"name": "堵料", "when": "state 10–35", "rule": "PartAtEntry=1 持续 5s → 下一周期 BeltRun=0"}
    )
    assert s["trigger"]["hold_ms"] == 5000
    assert s["scope"] == {"type": "state_range", "lo": 10, "hi": 35}


@pytest.mark.parametrize(
    "rule",
    [
        "CylDown=0 时禁止启动",  # 没有 →
        "PurgeDone=0 时 FeedValve 必须为 0",  # 没有 →
        "H2N2 < 2.0 或 > 3.2 → AlarmHorn=1",  # OR 插在比较与 → 之间
        "LevelLow → 回 S0",  # 条件无比较
        "随便写一句",
    ],
)
def test_legacy_unparseable_returns_none(rule):
    """4 条曾经静默跳过的规则：迁移器解析不出来就必须返回 None，由调用方显式报 unparseable。"""
    assert V.legacy_to_structured({"name": "x", "rule": rule}) is None


def test_validate_spec_rules_reports_unparseable():
    spec = {
        "points": [{"tag": "CylDown"}],
        "state_var": "state",
        "interlocks": [{"name": "气缸未复位", "rule": "CylDown=0 时禁止启动"}],
    }
    errs, warns = V.validate_spec_rules(spec)
    assert errs and any("无法解析" in e for e in errs)
    assert warns == []


def test_validate_spec_rules_warns_on_legacy():
    spec = {
        "points": [{"tag": "SafetyDoor"}, {"tag": "BeltRun"}],
        "state_var": "state",
        "interlocks": [{"name": "安全门", "rule": "SafetyDoor=0 → 下一周期 BeltRun=0"}],
    }
    errs, warns = V.validate_spec_rules(spec)
    assert errs == []
    assert warns and "旧散文" in warns[0]


# --------------------------------------------------------------- 汇总 ------
def _rule(state, name="r"):
    return {"name": name, "state": state}


def test_rule_counts():
    c = V.rule_counts(
        [
            _rule(V.EXECUTED_PASS),
            _rule(V.EXECUTED_PASS),
            _rule(V.EXECUTED_FAIL),
            _rule(V.UNPARSEABLE),
            _rule(V.UNCOVERED),
        ]
    )
    assert c["rules_total"] == 5
    assert c["rules_passed"] == 2 and c["rules_failed"] == 1
    assert c["rules_unparseable"] == 1 and c["rules_uncovered"] == 1
    assert c["rules_executed"] == 3


def test_rules_line_never_says_pass_when_blocking():
    line = V.rules_line([_rule(V.UNCOVERED)])
    assert "未覆盖 1" in line and "仿真通过" not in line
    assert V.has_blocking_rule_state([_rule(V.UNCOVERED)]) is True
    assert V.has_blocking_rule_state([_rule(V.EXECUTED_PASS)]) is False


# ------------------------------------------------------- 整次三态 -----------
_OK_SCENES = {
    "ran": True,
    "results": [{"name": "t", "verdict": "pass", "killed": 3}],
    "mutants": {"ran": True, "killed": 3, "tried": 5},
}
_OK_COMPILER = {"ok": True, "sha256": "ab" * 32}


def test_verdict_pass_requires_everything():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=_OK_SCENES, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.PASS


def test_verdict_fail_on_executed_fail():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_FAIL, "安全门")],
        scenes=_OK_SCENES,
        validate_ok=True,
        consistency_ok=True,
        compiler=_OK_COMPILER,
    )
    assert d["verdict"] == V.FAIL
    assert any("rule_failed:安全门" in x for x in d["reasons"])


@pytest.mark.parametrize("state,frag", [(V.UNPARSEABLE, "rule_unparseable"), (V.UNCOVERED, "rule_uncovered")])
def test_verdict_undetermined_on_blocking_rule(state, frag):
    d = V.decide_verdict(
        rules=[_rule(state, "气缸未复位")],
        scenes=_OK_SCENES,
        validate_ok=True,
        consistency_ok=True,
        compiler=_OK_COMPILER,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any(frag in x for x in d["reasons"])


def test_verdict_undetermined_on_lfs_pointer():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)],
        scenes=_OK_SCENES,
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": False, "reason": "lfs_pointer"},
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("compiler_unavailable" in x for x in d["reasons"])


def test_verdict_undetermined_when_tests_missing():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)],
        scenes={"ran": False, "reason": "tests empty"},
        validate_ok=True,
        consistency_ok=True,
        compiler=_OK_COMPILER,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("tests_missing" in x for x in d["reasons"])


def test_verdict_undetermined_on_weak_mutant():
    scenes = {
        "ran": True,
        "results": [{"name": "t", "verdict": "pass", "killed": 0}],
        "mutants": {"ran": True, "killed": 0, "tried": 5},
    }
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=scenes, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("mutant_weak" in x for x in d["reasons"])


def test_verdict_undetermined_when_mutants_not_tried():
    scenes = {
        "ran": True,
        "results": [{"name": "t", "verdict": "pass", "killed": 1}],
        "mutants": {"ran": True, "killed": 0, "tried": 0},
    }
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=scenes, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.UNDETERMINED


def test_verdict_undetermined_on_scene_fail():
    scenes = {
        "ran": True,
        "results": [{"name": "il_x", "verdict": "fail", "killed": 2}],
        "mutants": {"ran": True, "killed": 2, "tried": 5},
    }
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=scenes, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("scene_fail" in x for x in d["reasons"])


def test_verdict_undetermined_on_degraded():
    d = V.decide_verdict(
        rules=[], scenes=_OK_SCENES, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER, degraded=True
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("degraded_replay" in x for x in d["reasons"])


def test_verdict_undetermined_on_spec_error():
    d = V.decide_verdict(
        rules=[],
        scenes=_OK_SCENES,
        validate_ok=True,
        consistency_ok=False,
        compiler=_OK_COMPILER,
        spec_error="JSONDecodeError",
    )
    assert d["verdict"] == V.UNDETERMINED


def test_verdict_undetermined_on_validate_fail():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=_OK_SCENES, validate_ok=False, consistency_ok=True, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.UNDETERMINED
    assert "validate_failed" in d["reasons"]


def test_verdict_undetermined_on_inconsistent():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)], scenes=_OK_SCENES, validate_ok=True, consistency_ok=False, compiler=_OK_COMPILER
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("consistency_failed" in x for x in d["reasons"])


def test_verdict_undetermined_on_agent_not_finished():
    d = V.decide_verdict(
        rules=[_rule(V.EXECUTED_PASS)],
        scenes=_OK_SCENES,
        validate_ok=True,
        consistency_ok=True,
        compiler=_OK_COMPILER,
        agent_ok=False,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert "agent_not_finished" in d["reasons"]


def test_verdict_undetermined_on_empty_rules_without_expected():
    """裸调 decide_verdict(rules=[]) 且不传 expected_rule_count 时必须未判定，不能放行 pass。"""
    d = V.decide_verdict(rules=[], scenes=_OK_SCENES, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER)
    assert d["verdict"] == V.UNDETERMINED
    assert any("rules_empty" in r for r in d["reasons"])


def test_verdict_undetermined_on_empty_rules_even_with_zero_expected():
    """显式传 expected_rule_count=0 且 rules=[] 时同样必须未判定，防止空真放行。"""
    d = V.decide_verdict(
        rules=[], scenes=_OK_SCENES, validate_ok=True, consistency_ok=True, compiler=_OK_COMPILER, expected_rule_count=0
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("rules_empty" in r for r in d["reasons"])


def test_committed_pass_acceptance_sample_is_valid():
    """仓内留档的真实 verdict=pass 验收包样例必须满足整包哈希、规则全覆盖、场景与变异全过。"""
    from pathlib import Path

    sample = Path(__file__).resolve().parent.parent / "samples" / "acceptance_pass.json"
    assert sample.is_file(), "缺少 samples/acceptance_pass.json"
    pkg = json.loads(sample.read_text(encoding="utf-8"))
    # 仓内历史归档样例为 v2（当前引擎已升级至 v3），必须满足版本 >= 2 且 <= 当前版本
    assert 2 <= pkg["acceptance_version"] <= V.ACCEPTANCE_VERSION
    assert pkg["verdict"] == V.PASS
    assert pkg["rules_declared"] == pkg["rules_summary"]["rules_total"] > 0
    assert pkg["rules_summary"]["rules_passed"] == pkg["rules_declared"]
    assert pkg["rules_summary"]["rules_failed"] == 0
    assert pkg["rules_summary"]["rules_uncovered"] == 0
    assert pkg["rules_summary"]["rules_unparseable"] == 0
    assert pkg["scenes"]["ran"] is True
    assert pkg["mutants"]["killed"] > 0
    assert pkg["artifacts"]["compiler_sha256"] and pkg["artifacts"]["compiler_lfs_pointer"] is False
    body = {k: v for k, v in pkg.items() if k != "content_sha256"}
    assert pkg["content_sha256"] == V.sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str))


# ------------------------------------------------------------- 验收包 -------
def test_build_acceptance_shape(tmp_path):
    pkg = V.build_acceptance(
        run_id="20261205T001852Z-q2-a3f1",
        project_id="q2",
        started_at="2026-12-05T00:18:52+08:00",
        finished_at="2026-12-05T00:19:40+08:00",
        verdict=V.UNDETERMINED,
        verdict_reason=["rule_unparseable:气缸未复位", "tests_missing"],
        artifacts={
            "compiler_lfs_pointer": True,
            "compiler_pointer_oid": "sha256:26b8",
            "scan_ms": 10,
            "time_base": "scan_cycle",
            "wall_clock_note": "持续时间按 scan_ms×周期数换算",
        },
        rules=[{"name": "气缸未复位", "state": V.UNPARSEABLE, "parse_error": "expected trigger"}],
        scenes={"ran": False, "reason": "tests empty", "results": []},
        consistency={"ok": True},
        validate={"ok": True},
        agent={"turns": 6, "tool_calls": 11, "degraded": False},
    )
    for k in (
        "acceptance_version",
        "run_id",
        "project_id",
        "verdict",
        "verdict_cn",
        "verdict_reason",
        "artifacts",
        "rules",
        "rules_summary",
        "scenes",
        "mutants",
        "consistency",
        "validate",
        "agent",
    ):
        assert k in pkg, k
    assert pkg["acceptance_version"] == V.ACCEPTANCE_VERSION
    assert pkg["verdict_cn"] == "未判定"
    assert pkg["rules_summary"]["rules_unparseable"] == 1
    p = V.write_acceptance(tmp_path, pkg)
    assert p.exists()
    back = V.load_acceptance(tmp_path, pkg["run_id"])
    assert back == pkg
    assert V.latest_acceptance(tmp_path)["run_id"] == pkg["run_id"]
    assert V.latest_acceptance(tmp_path, "q1") is None


def test_render_rule_roundtrip():
    s = V.legacy_to_structured({"name": "安全门", "rule": "SafetyDoor=0 → 下一周期 BeltRun=0、LampRed=1"})
    txt = V.render_rule(s)
    assert "SafetyDoor=0" in txt and "下一周期" in txt and "BeltRun=0" in txt


def test_new_run_id_shape():
    rid = V.new_run_id("q2")
    assert rid.endswith(tuple("0123456789abcdef")) and "-q2-" in rid
