"""阈值自搜索：剪枝规则、保留判定、打分可复现。"""
import pytest

import threshold_search as ts
import trend


@pytest.fixture(autouse=True)
def _restore_baseline():
    yield
    trend.apply_harness(trend.BASELINE_HARNESS)


def test_prune_rejects_out_of_range():
    new, why = ts._prune({"edits": {"rsi_hi": 999}}, trend.current_harness())
    assert new is None and "越界" in why


def test_prune_rejects_too_many_edits():
    cur = trend.current_harness()
    new, why = ts._prune({"edits": {"rsi_hi": 71, "slope_hi": 0.6, "r2_hi": 0.8, "rsi_n": 12}}, cur)
    assert new is None and "超过" in why


def test_prune_rejects_unknown_key():
    new, why = ts._prune({"edits": {"os_system": 1}}, trend.current_harness())
    assert new is None and "不允许" in why


def test_prune_rejects_no_change():
    cur = trend.current_harness()
    new, why = ts._prune({"edits": {"rsi_hi": cur["rsi_hi"]}}, cur)
    assert new is None and why


def test_prune_accepts_valid_edit():
    new, why = ts._prune({"edits": {"rsi_hi": 72}}, trend.current_harness())
    assert new is not None and why == "" and new["rsi_hi"] == 72


def test_prune_accepts_template_only():
    cur = trend.current_harness()
    tpl = dict(cur["templates"])
    tpl["normal"] = tpl["normal"] + "（措辞调整）"
    new, why = ts._prune({"edits": {"templates": {"normal": tpl["normal"]}}}, cur)
    assert new is not None and why == ""


def test_decide_keep_rules():
    assert ts.decide_keep(50, 60, 40, 40, False)[0] is True        # 训练提高、盲测不降 → 保留
    assert ts.decide_keep(50, 60, 40, 39, False)[0] is False       # 盲测下降 → 撤回
    assert ts.decide_keep(50, 49, 40, 40, False)[0] is False       # 训练下降 → 撤回
    assert ts.decide_keep(50, 50, 40, 40, False)[0] is False       # 没提高又不是只改模板 → 撤回
    assert ts.decide_keep(50, 50, 40, 40, True)[0] is True         # 只改模板、分数不变 → 保留


def test_evaluate_is_deterministic():
    trend.apply_harness(trend.BASELINE_HARNESS)
    a = ts.evaluate(trend.TRAIN_KINDS)["total"]
    b = ts.evaluate(trend.TRAIN_KINDS)["total"]
    assert a == b
    assert 0 <= a <= 100
