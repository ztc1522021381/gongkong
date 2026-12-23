"""阶段 2.8 回归测试：额度账本 kind 分类、预占退回不记成充值、reservations 表与崩溃退回。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import credits as C  # noqa: E402
from webapp import identity as I  # noqa: E402


def test_28_reserve_and_settle_record_distinct_kinds_and_run_id(tmp_path, monkeypatch):
    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    uid = I.create_user("t28", "alice", "pw", role="user")
    ctx = I.Context("t28", uid, "s1")
    C.grant(ctx, 10.0, "初始化充值")
    reserved = C.reserve(ctx, 5.0, run_id="run-a")
    assert reserved == 5.0
    C.settle(ctx, reserved, 2.0, "运行结算", run_id="run-a")

    rows = C.ledger(ctx, 20)
    by_kind = [r.get("kind") for r in rows]
    assert "grant" in by_kind
    assert "reserve" in by_kind
    assert "refund" in by_kind
    refund_row = next(r for r in rows if r.get("kind") == "refund")
    assert refund_row["run_id"] == "run-a"
    assert abs(C.balance(ctx) - 8.0) < 1e-6


def test_28_refund_orphan_reservations_restores_balance(tmp_path, monkeypatch):
    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    uid = I.create_user("t28b", "bob", "pw", role="user")
    ctx = I.Context("t28b", uid, "s2")
    C.grant(ctx, 10.0, "充值")
    C.reserve(ctx, 4.0, run_id="run-orphan")
    assert abs(C.balance(ctx) - 6.0) < 1e-6

    refunded = C.refund_orphan_reservations()
    assert refunded == 1
    assert abs(C.balance(ctx) - 10.0) < 1e-6
    # 幂等：再次调用不会重复退回
    assert C.refund_orphan_reservations() == 0
    assert abs(C.balance(ctx) - 10.0) < 1e-6
