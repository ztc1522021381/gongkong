"""规则级四态判定器（points.rule_records）——不需要编译器。

这是本次改进的核心：旧实现「解析失败就 continue」，解析不了的规则静默消失，
independent.interlocks 却报 len(spec.interlocks)，于是未覆盖被当成通过。

现在每条规则必须有明确状态：executed_pass / executed_fail / unparseable / uncovered。
"""

import pytest

import points

SPEC = {
    "id": "p",
    "state_var": "state",
    "scan_ms": 10,
    "points": [
        {"tag": "SafetyDoor"},
        {"tag": "BeltRun"},
        {"tag": "LampRed"},
        {"tag": "CylDown"},
        {"tag": "StartBtn"},
        {"tag": "PartAtEntry"},
    ],
    "interlocks": [
        {
            "name": "安全门",
            "when": "any",
            "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {
                "timing": "next_cycle",
                "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}, {"tag": "LampRed", "op": "=", "value": 1}],
            },
        },
        {
            "name": "气缸未复位",
            "when": "state=0",
            "trigger": {
                "all_of": [{"tag": "CylDown", "op": "=", "value": 0}, {"tag": "StartBtn", "op": "=", "value": 1}],
                "hold_ms": 0,
            },
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
        },
        {
            "name": "堵料",
            "when": "state 10–35",
            "trigger": {"all_of": [{"tag": "PartAtEntry", "op": "=", "value": 1}], "hold_ms": 5000},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
        },
        {
            "name": "置换未合格",
            "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "same_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
        },
        {
            "name": "氢氮比越限",
            "trigger": {
                "any_of": [
                    {"tag": "PartAtEntry", "op": "<", "value": 2.0},
                    {"tag": "PartAtEntry", "op": ">", "value": 3.2},
                ],
                "hold_ms": 0,
            },
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "LampRed", "op": "=", "value": 1}]},
        },
    ],
    "safety": [],
}


def _rec(name, trace, spec=SPEC):
    for r in points.rule_records(trace, spec):
        if r["name"] == name:
            return r
    raise AssertionError(f"没有规则 {name}")


def _trace(*rows):
    return [{"cycle": i + 1, "state": s} for i, s in enumerate(rows)]


def test_executed_pass():
    # 上升沿在 c1，期望在 c2 检查
    t = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "LampRed": 0, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 10},
    )
    r = _rec("安全门", t)
    assert r["state"] == "executed_pass"
    assert r["expect_checked"] is True and r["fails"] == []
    # next_cycle 改为持续保持断言：触发保持在 c2、c3 期间都会被记录与检查
    assert r["trigger_seen_cycles"] == [2, 3]


def test_executed_fail():
    t = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "LampRed": 0, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 1, "LampRed": 0, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 1, "LampRed": 0, "state": 10},
    )
    r = _rec("安全门", t)
    assert r["state"] == "executed_fail"
    assert r["fails"] and r["fails"][0]["tag"] in ("BeltRun", "LampRed")


# ------------------------------------------------------------- uncovered ---
def test_uncovered_when_trigger_never_holds():
    t = _trace(*[{"SafetyDoor": 1, "BeltRun": 1, "LampRed": 0, "state": 10} for _ in range(5)])
    r = _rec("安全门", t)
    assert r["state"] == "uncovered"
    assert r["expect_checked"] is False
    assert "从未成立" in (r["note"] or "")


def test_uncovered_when_hold_not_satisfied():
    """持续 5s = 500 周期 @10ms；只成立 3 个周期必须记未覆盖。"""
    rows = [{"PartAtEntry": 1, "BeltRun": 1, "state": 10} for _ in range(3)]
    rows += [{"PartAtEntry": 0, "BeltRun": 1, "state": 10} for _ in range(3)]
    r = _rec("堵料", _trace(*rows))
    assert r["state"] == "uncovered"


def test_hold_satisfied_becomes_executed():
    # 持续 5s = 500 周期；c500 满足后检查 c501 的期望
    rows = [{"PartAtEntry": 1, "BeltRun": 1, "state": 10} for _ in range(500)]
    rows += [{"PartAtEntry": 1, "BeltRun": 0, "state": 10}]
    r = _rec("堵料", _trace(*rows))
    assert r["state"] == "executed_pass"


def test_trigger_on_last_cycle_is_uncovered():
    """触发条件在最后一周期成立，没有下一周期可检查 → 必须记未覆盖，不能当通过。"""
    t = _trace({"SafetyDoor": 1, "BeltRun": 1, "state": 10}, {"SafetyDoor": 0, "BeltRun": 1, "state": 10})
    r = _rec("安全门", t)
    assert r["state"] == "uncovered"
    assert r["expect_checked"] is False


# ----------------------------------------------------------- unparseable ---
def test_unparseable_no_silent_skip():
    """关键回归：解析不了必须留条目，不能 continue 消失。"""
    spec = dict(SPEC)
    spec["interlocks"] = [{"name": "气缸未复位", "when": "state=0", "rule": "CylDown=0 时禁止启动"}]
    recs = points.rule_records(_trace({"state": 0, "CylDown": 0}), spec)
    assert len(recs) == 1
    assert recs[0]["state"] == "unparseable"
    assert recs[0]["parse_error"]
    assert "气缸未复位" in recs[0]["parse_error"] or "trigger" in recs[0]["parse_error"]


@pytest.mark.parametrize(
    "rule",
    [
        "PurgeDone=0 时 FeedValve 必须为 0",
        "H2N2 < 2.0 或 > 3.2 → AlarmHorn=1",
        "LevelLow → 回 S0",
        "随便一句人话",
    ],
)
def test_four_formerly_skipped_rules_are_unparseable(rule):
    spec = dict(SPEC)
    spec["interlocks"] = [{"name": "x", "rule": rule}]
    recs = points.rule_records(_trace({"state": 0}), spec)
    assert recs[0]["state"] == "unparseable"


def test_unparseable_when_tag_missing_from_trace():
    spec = dict(SPEC)
    spec["interlocks"] = [
        {
            "name": "幽灵",
            "trigger": {"all_of": [{"tag": "Ghost", "op": "=", "value": 1}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
        }
    ]
    recs = points.rule_records(_trace({"state": 0, "BeltRun": 1}), spec)
    assert recs[0]["state"] == "unparseable"


def test_unparseable_when_scope_var_missing():
    spec = dict(SPEC)
    spec["interlocks"] = [
        {
            "name": "需状态",
            "scope": {"type": "state_eq", "state": 0},
            "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
            "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
        }
    ]
    recs = points.rule_records(_trace({"SafetyDoor": 0, "BeltRun": 0}), spec)  # 轨迹里没有 state
    assert recs[0]["state"] == "unparseable"


# --------------------------------------------------------------- 语义 ------
def test_scope_state_eq_gates():
    """when=state=0：只有在 state=0 时条件成立才算触发。"""
    t = _trace(
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 1, "state": 5},
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 1, "state": 5},
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 1, "state": 5},
    )
    assert _rec("气缸未复位", t)["state"] == "uncovered"
    t = _trace(
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 1, "state": 0},
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 0, "state": 0},
        {"CylDown": 0, "StartBtn": 1, "BeltRun": 0, "state": 0},
    )
    assert _rec("气缸未复位", t)["state"] == "executed_pass"


def test_all_of_requires_both():
    t = _trace(
        {"CylDown": 1, "StartBtn": 1, "BeltRun": 1, "state": 0},
        {"CylDown": 1, "StartBtn": 1, "BeltRun": 0, "state": 0},
        {"CylDown": 1, "StartBtn": 1, "BeltRun": 0, "state": 0},
    )
    assert _rec("气缸未复位", t)["state"] == "uncovered"  # CylDown 不成立 → 触发条件没成立


def test_any_of_either_side():
    for val in (1.5, 3.5):
        t = _trace({"PartAtEntry": val, "LampRed": 0, "state": 0}, {"PartAtEntry": val, "LampRed": 1, "state": 0})
        assert _rec("氢氮比越限", t)["state"] == "executed_pass"


def test_any_of_in_range_is_uncovered():
    t = _trace({"PartAtEntry": 2.8, "LampRed": 0, "state": 0}, {"PartAtEntry": 2.8, "LampRed": 1, "state": 0})
    assert _rec("氢氮比越限", t)["state"] == "uncovered"


def test_same_cycle_is_continuous():
    """持续约束：条件成立的每个周期期望都要成立，任一周期不满足就是 fail。"""
    t = _trace(
        {"SafetyDoor": 0, "BeltRun": 0, "state": 0},
        {"SafetyDoor": 0, "BeltRun": 0, "state": 0},
        {"SafetyDoor": 0, "BeltRun": 1, "state": 0},
    )
    r = _rec("置换未合格", t)
    assert r["state"] == "executed_fail"
    assert r["fails"]


def test_same_cycle_all_good():
    t = _trace(*[{"SafetyDoor": 0, "BeltRun": 0, "state": 0} for _ in range(4)])
    r = _rec("置换未合格", t)
    assert r["state"] == "executed_pass"
    assert len(r["checks"]) == 4


# --------------------------------------------------- 旧散文兼容（推导） ----
def test_legacy_rule_still_evaluated_but_marked():
    spec = dict(SPEC)
    spec["interlocks"] = [{"name": "安全门", "rule": "SafetyDoor=0 → 下一周期 BeltRun=0、LampRed=1"}]
    t = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "LampRed": 0, "state": 0},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 0},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 0},
    )
    recs = points.rule_records(t, spec)
    assert recs[0]["state"] == "executed_pass"
    assert recs[0]["legacy_derived"] is True


# --------------------------------------------------------- 事件与汇总 -----
def test_interlock_events_carry_unparseable_entries():
    """unparseable / uncovered 必须出现在事件列表里，不能只剩计数。"""
    spec = dict(SPEC)
    spec["interlocks"] = [{"name": "气缸未复位", "rule": "CylDown=0 时禁止启动"}]
    ev = points.interlock_events(_trace({"state": 0}), spec)
    assert len(ev) == 1
    assert ev[0]["severity"] == "unparseable"
    assert ev[0]["error"]


def test_summarize_reports_rule_states():
    t = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "LampRed": 0, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 0, "LampRed": 1, "state": 10},
    )
    s = points.summarize(t, SPEC)
    assert "rules" in s and "rules_summary" in s and "rules_line" in s
    assert s["rules_summary"]["rules_total"] == 5
    assert s["rules_blocking"] is True  # 至少一条未覆盖
    assert "仿真通过" not in s["rules_line"]


def test_safety_unparseable_not_dropped():
    spec = {
        "id": "p",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "A"}],
        "interlocks": [],
        "safety": [{"name": "坏规则", "rule": "随便写"}],
    }
    ev = points.safety_events(_trace({"A": 1, "state": 0}), spec)
    assert len(ev) == 1 and ev[0]["severity"] == "unparseable"


def test_safety_violation_detected():
    spec = {
        "id": "p",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "A"}, {"tag": "B"}],
        "interlocks": [],
        "safety": [{"name": "互斥", "rule": "A=1 AND B=1"}],
    }
    ev = points.safety_events(_trace({"A": 1, "B": 1, "state": 0}), spec)
    assert ev and ev[0]["severity"] == "violation"
    assert ev[0]["actual"] == {"A": 1, "B": 1}


def test_stimulus_test_ids_copied_and_merged():
    """_evaluate_one 必须拷贝 stimulus_test_ids；merge_stimulus_rules 把场景激励并入规则四态。"""
    spec = {
        "id": "p",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "SafetyDoor"}, {"tag": "BeltRun"}, {"tag": "LampRed"}],
        "interlocks": [
            {
                "name": "安全门",
                "when": "any",
                "stimulus_test_ids": ["il_door"],
                "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
                "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
            },
        ],
        "safety": [],
    }
    bare_trace = _trace({"SafetyDoor": 1, "BeltRun": 1, "state": 10})
    base_recs = points.rule_records(bare_trace, spec)
    assert base_recs[0]["stimulus_test_ids"] == ["il_door"]
    assert base_recs[0]["state"] == "uncovered"

    stim_trace = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 0, "state": 0},
    )
    test_res = [
        {
            "test_id": "il_door",
            "name": "安全门",
            "verdict": "pass",
            "rule_records": points.rule_records(stim_trace, spec),
        }
    ]
    merged = points.merge_stimulus_rules(base_recs, test_res)
    assert merged[0]["state"] == "executed_pass"
    assert merged[0]["stimulated_by"] == ["il_door"]
    assert merged[0]["expect_checked"] is True


def test_stimulus_merge_preserves_fail():
    spec = {
        "id": "p",
        "state_var": "state",
        "scan_ms": 10,
        "points": [{"tag": "SafetyDoor"}, {"tag": "BeltRun"}],
        "interlocks": [
            {
                "name": "安全门",
                "when": "any",
                "stimulus_test_ids": ["il_door"],
                "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
                "expect": {"timing": "next_cycle", "all_of": [{"tag": "BeltRun", "op": "=", "value": 0}]},
            },
        ],
        "safety": [],
    }
    base_recs = points.rule_records(_trace({"SafetyDoor": 1, "BeltRun": 1, "state": 10}), spec)
    fail_trace = _trace(
        {"SafetyDoor": 1, "BeltRun": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 1, "state": 10},
        {"SafetyDoor": 0, "BeltRun": 1, "state": 10},
    )
    test_res = [
        {
            "test_id": "il_door",
            "name": "安全门",
            "verdict": "fail",
            "rule_records": points.rule_records(fail_trace, spec),
        }
    ]
    merged = points.merge_stimulus_rules(base_recs, test_res)
    assert merged[0]["state"] == "executed_fail"
    assert merged[0]["fails"]
