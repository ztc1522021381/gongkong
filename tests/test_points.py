"""点表解析与独立判定（联锁 / 安全规则）——纯函数，不需要编译器。"""

import points

SPEC = {
    "state_var": "state",
    "scan_ms": 10,
    "points": [
        {"tag": "Start", "dir": "DI", "type": "BOOL", "addr": "I0.0", "cn": "启动"},
        {"tag": "Motor", "dir": "DO", "type": "BOOL", "addr": "Q0.0", "cn": "电机"},
    ],
    "interlocks": [
        {"name": "停机", "rule": "Start=0 → 下一周期 Motor=0", "points": ["Start", "Motor"], "action": "停机"}
    ],
    "safety": [{"name": "互斥", "rule": "Motor=1 AND Start=1"}],
}

SRC = """PROGRAM Main
VAR
    Start : BOOL;
    Motor : BOOL;
    state : INT;
END_VAR
    Motor := Start;
END_PROGRAM
"""


def test_parse_st_vars():
    v = points.parse_st_vars(SRC)
    assert v["Start"]["type"] == "BOOL"
    assert v["state"]["section"] == "VAR"


def test_check_consistency_ok_and_missing():
    ok = points.check_consistency(SPEC, SRC)
    assert ok["ok"] and ok["matched"] == 2
    bad = points.check_consistency(SPEC, SRC.replace("Motor : BOOL;", ""))
    assert not bad["ok"] and "Motor" in bad["missing"]


def test_check_consistency_type_mismatch():
    bad = points.check_consistency(SPEC, SRC.replace("Motor : BOOL;", "Motor : INT;"))
    assert not bad["ok"] and bad["type_mismatch"][0]["tag"] == "Motor"


def test_interlock_violation_detected():
    trace = [
        {"cycle": 1, "state": {"Start": 1, "Motor": 1, "state": 1}},
        {"cycle": 2, "state": {"Start": 0, "Motor": 1, "state": 1}},
        {"cycle": 3, "state": {"Start": 0, "Motor": 1, "state": 1}},
    ]
    ev = points.interlock_events(trace, SPEC)
    assert ev and ev[0]["severity"] == "violation"
    assert ev[0]["fails"][0]["tag"] == "Motor"


def test_interlock_action_when_program_responds():
    trace = [
        {"cycle": 1, "state": {"Start": 1, "Motor": 1, "state": 1}},
        {"cycle": 2, "state": {"Start": 0, "Motor": 0, "state": 1}},
        {"cycle": 3, "state": {"Start": 0, "Motor": 0, "state": 1}},
    ]
    ev = points.interlock_events(trace, SPEC)
    assert ev and ev[0]["severity"] == "action"


def test_safety_events_detects_forbidden_state():
    ev = points.safety_events([{"cycle": 1, "state": {"Start": 1, "Motor": 1, "state": 1}}], SPEC)
    assert ev and ev[0]["cycle"] == 1 and ev[0]["actual"] == {"Motor": 1, "Start": 1}


def test_safety_events_reports_unreachable_rule():
    spec = {"state_var": "state", "points": [], "safety": [{"name": "不存在", "rule": "Ghost=1"}]}
    ev = points.safety_events([{"cycle": 1, "state": {"state": 1}}], spec)
    assert ev and "error" in ev[0]


def test_parse_safety():
    assert points.parse_safety("A=1 AND B=1")[0] == [("A", 1), ("B", 1)]
    assert points.parse_safety("A=1 when state=5")[1] == "state=5"
    assert points.parse_safety("随便写") is None
