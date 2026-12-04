"""通过率口径：录播（degraded）不算通过，也不进分母。"""
from webapp.history import compute_stats


def test_degraded_not_counted():
    rows = [
        {"task": "q1", "ok": True, "seconds": 10, "turns": 2, "tool_calls": 3, "faults": {"total_faults": 0}},
        {"task": "q1", "ok": True, "degraded": True, "seconds": 5, "turns": 1, "tool_calls": 1, "faults": {}},
        {"task": "q2", "ok": False, "seconds": 20, "turns": 4, "tool_calls": 6, "faults": {"total_faults": 2}},
    ]
    s = compute_stats(rows)
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["degraded"] == 1
    assert s["pass_rate"] == 50.0
    assert s["by_task"]["q1"]["runs"] == 1 and s["by_task"]["q1"]["pass"] == 1
    assert s["by_task"]["q2"]["faults"] == 2
    assert s["by_task"]["q2"]["avg_secs"] == 20.0


def test_only_degraded_runs():
    s = compute_stats([{"task": "q1", "ok": False, "degraded": True}])
    assert s["total"] == 0 and s["passed"] == 0 and s["degraded"] == 1 and s["pass_rate"] is None


def test_empty():
    s = compute_stats([])
    assert s["total"] == 0 and s["pass_rate"] is None and s["by_task"] == {}
