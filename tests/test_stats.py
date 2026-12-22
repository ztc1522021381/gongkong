"""通过率口径：未判定不得计入通过分子；录播不进分母；旧口径行不可用于验收。"""

from webapp.history import compute_stats, row_verdict


def test_degraded_not_counted():
    rows = [
        {"task": "q1", "verdict": "pass", "seconds": 10, "turns": 2, "tool_calls": 3, "faults": {"total_faults": 0}},
        {"task": "q1", "ok": True, "degraded": True, "seconds": 5, "turns": 1, "tool_calls": 1, "faults": {}},
        {"task": "q2", "verdict": "fail", "seconds": 20, "turns": 4, "tool_calls": 6, "faults": {"total_faults": 2}},
    ]
    s = compute_stats(rows)
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["degraded"] == 1
    assert s["pass_rate"] == 50.0
    assert s["by_task"]["q1"]["runs"] == 1 and s["by_task"]["q1"]["pass"] == 1
    assert s["by_task"]["q2"]["faults"] == 2
    assert s["by_task"]["q2"]["avg_secs"] == 20.0


def test_undetermined_not_in_numerator():
    rows = [
        {"task": "q1", "verdict": "pass"},
        {"task": "q1", "verdict": "undetermined"},
        {"task": "q1", "verdict": "undetermined"},
    ]
    s = compute_stats(rows)
    assert s["total"] == 3 and s["passed"] == 1 and s["undetermined"] == 2
    assert s["pass_rate"] == 33.3


def test_legacy_rows_flagged():
    rows = [{"task": "q1", "ok": True}, {"task": "q1", "ok": False}]
    s = compute_stats(rows)
    assert s["legacy"] == 2 and s["passed"] == 0 and s["pass_rate"] == 0.0
    assert row_verdict({"ok": True}) == "legacy"
    assert row_verdict({"verdict": "pass"}) == "pass"


def test_only_degraded_runs():
    s = compute_stats([{"task": "q1", "ok": False, "degraded": True}])
    assert s["total"] == 0 and s["passed"] == 0 and s["degraded"] == 1 and s["pass_rate"] is None


def test_empty():
    s = compute_stats([])
    assert s["total"] == 0 and s["pass_rate"] is None and s["by_task"] == {}
