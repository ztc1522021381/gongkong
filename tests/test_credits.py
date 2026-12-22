"""额度账本（webapp/credits.py）—— 不需要编译器。

重点：额度用尽必须是**未判定**，不是未通过 —— 程序没跑完，
不能因为没钱就说它错。
"""

from __future__ import annotations

import pytest

from webapp import credits as C
from webapp import identity as I


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(I, "DB_PATH", tmp_path / "platform.db")
    monkeypatch.setattr(I, "PBKDF2_ROUNDS", 1000)
    I.init_db()


def _ctx(tenant: str = "t1", user: str = "u") -> I.Context:
    return I.Context(tenant, user, "s")


# ------------------------------------------------------------ 余额 --------
def test_new_tenant_starts_zero():
    assert C.balance(_ctx()) == 0.0


def test_grant_adds():
    c = _ctx()
    assert C.grant(c, 50.0, "充值") == 50.0
    assert C.grant(c, 25.0, "再充") == 75.0


def test_grant_rejects_non_positive():
    c = _ctx()
    with pytest.raises(ValueError):
        C.grant(c, 0)
    with pytest.raises(ValueError):
        C.grant(c, -5)


def test_charge_subtracts():
    c = _ctx()
    C.grant(c, 50.0)
    assert C.charge(c, 12.5, "扣费") == 37.5


def test_charge_rejects_negative():
    c = _ctx()
    C.grant(c, 10.0)
    with pytest.raises(ValueError):
        C.charge(c, -1, "负数扣费")


def test_charge_can_go_negative():
    """欠费允许记（已经跑了的要记账），但新运行会被预检拦住。"""
    c = _ctx()
    C.grant(c, 10.0)
    assert C.charge(c, 100.0, "超额") < 0


# ------------------------------------------------------------ 预检 --------
def test_precheck_blocks_when_empty():
    with pytest.raises(C.InsufficientCredit) as e:
        C.precheck(_ctx(), 10)
    assert e.value.balance == 0.0
    assert e.value.need >= 10


def test_precheck_passes_after_grant():
    c = _ctx()
    C.grant(c, 50.0)
    assert C.precheck(c, 10) == 50.0


def test_precheck_blocks_after_debt():
    c = _ctx()
    C.grant(c, 10.0)
    C.charge(c, 100.0, "超额")
    with pytest.raises(C.InsufficientCredit):
        C.precheck(c, 1)


def test_precheck_caps_estimated_at_run_cap():
    """预估用量超过单次上限时，按上限预检（不是按预估）。"""
    c = _ctx()
    C.grant(c, C.RUN_CAP)  # 刚好够上限
    assert C.precheck(c, C.RUN_CAP * 100) == C.RUN_CAP


def test_anonymous_is_exempt():
    """单机/CLI 匿名模式没有额度概念，不能拦。"""
    anon = I.anonymous_context("tab")
    assert C.precheck(anon) == float("inf")


# ------------------------------------------------------------ 折算 --------
def test_token_rate():
    assert C.tokens_to_credits(1000) == 1.0
    assert C.tokens_to_credits(2500) == 2.5
    assert C.tokens_to_credits(0) == 0.0
    assert C.tokens_to_credits(-100) == 0.0  # 负数归零，不退钱


def test_cpu_rate():
    assert C.cpu_seconds_to_credits(60) == 1.0
    assert C.cpu_seconds_to_credits(90) == 1.5
    assert C.cpu_seconds_to_credits(-5) == 0.0


def test_usage_of():
    u = C.usage_of(tokens=1500, cpu_seconds=30)
    assert u["token_credits"] == 1.5
    assert u["cpu_credits"] == 0.5
    assert u["total"] == 2.0


# ------------------------------------------------------------ 流水 --------
def test_ledger_records_all():
    c = _ctx()
    C.grant(c, 50.0, "充值")
    C.charge(c, 10.0, "运行", "run-1")
    rows = C.ledger(c)
    assert len(rows) == 2
    assert {r["reason"] for r in rows} == {"充值", "运行"}


def test_ledger_matches_balance():
    """物化余额必须等于流水合计 —— 对账依据。"""
    c = _ctx()
    C.grant(c, 50.0)
    C.charge(c, 12.5, "a")
    C.charge(c, 7.25, "b")
    C.grant(c, 3.0, "c")
    total = sum(r["delta"] for r in C.ledger(c, 1000))
    assert abs(total - C.balance(c)) < 1e-6


def test_ledger_is_tenant_scoped():
    a, b = _ctx("ta"), _ctx("tb")
    C.grant(a, 100.0, "A 的充值")
    C.grant(b, 5.0, "B 的充值")
    assert len(C.ledger(a)) == 1
    assert C.ledger(a)[0]["reason"] == "A 的充值"
    assert C.balance(b) == 5.0


def test_ledger_records_run_id():
    c = _ctx()
    C.grant(c, 50.0)
    C.charge(c, 3.0, "运行", "run-xyz")
    rows = [r for r in C.ledger(c) if r["run_id"]]
    assert rows and rows[0]["run_id"] == "run-xyz"


# ------------------------------------------------- 额度用尽 = 未判定 --------
def test_exhausted_reason_is_undetermined_style():
    """额度用尽的结论原因必须是「没有结论」，不是「程序错了」。"""
    r = C.exhausted_verdict_reason()
    assert "credits_exhausted" in r
    assert "没有结论" in r
    # 不能带「失败」字样（那会误导成未通过）
    assert "失败" not in r


# -------------------------------------------------------------- 自检 ------
def test_self_check_passes():
    r = C.self_check()
    assert r["ok"], r
    for k in (
        "starts_zero",
        "precheck_blocks_empty",
        "grant_adds",
        "precheck_passes_after_grant",
        "charge_subtracts",
        "can_go_negative",
        "precheck_blocks_after_debt",
        "ledger_matches_balance",
        "token_rate",
        "cpu_rate",
        "usage_total",
        "anonymous_exempt",
        "tenant_isolated",
        "reason_is_undetermined_style",
        "cleaned",
    ):
        assert r[k] is True, f"{k} = {r.get(k)}"
