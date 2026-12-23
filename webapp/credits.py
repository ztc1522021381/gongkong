"""额度账本（阶段 5-E）。

为什么需要
----------
多人共用后模型调用要花钱。架构方案 6.4：
  - 统一「点数」账本，模型调用按 token 折算、沙箱按 CPU 秒折算
  - 运行前预检余额；运行中达上限就停，并给「未判定 · 额度用尽」

关键：额度用尽是**未判定**，不是未通过 —— 程序没跑完，
不能因为没钱就说它错。

折算
----
    模型   1 点 = 1000 token（入+出合计）
    沙箱   1 点 = 60 CPU 秒
    单次运行默认上限 200 点（可用 DSH_RUN_CREDIT_CAP 调整）

账本只追加（credit_ledger），余额是物化视图 —— 查余额快，对账有据可查。
"""

from __future__ import annotations

import os
import time

from . import identity as I

# 折算率
TOKENS_PER_CREDIT = 1000.0
CPU_SECONDS_PER_CREDIT = 60.0

# 单次运行上限（防止一个失控的 agent 烧光租户余额）
RUN_CAP = float(os.environ.get("DSH_RUN_CREDIT_CAP", "200"))

# 余额低于这个值就拒绝新运行（留一点余量给正在跑的收尾）
MIN_TO_START = float(os.environ.get("DSH_MIN_CREDIT", "1"))


class InsufficientCredit(RuntimeError):
    """余额不足，运行不能开始。"""

    def __init__(self, balance: float, need: float):
        super().__init__(f"额度不足：余额 {balance:.2f} 点，需要至少 {need:.2f} 点")
        self.balance = balance
        self.need = need


def _ensure(ctx: I.Context) -> None:
    I.init_db()
    with I._LOCK, I._db() as c:
        c.execute(
            "INSERT OR IGNORE INTO credits(tenant_id,balance,updated_at) VALUES(?,?,?)",
            (ctx.tenant_id, 0.0, time.time()),
        )


def balance(ctx: I.Context) -> float:
    """本租户余额。"""
    _ensure(ctx)
    with I._db() as c:
        row = c.execute("SELECT balance FROM credits WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()
    return float(row["balance"]) if row else 0.0


def grant(
    ctx: I.Context,
    amount: float,
    reason: str = "充值",
    user_id: str | None = None,
    *,
    kind: str = "grant",
    run_id: str | None = None,
) -> float:
    """加额度。返回新余额（阶段 2.8：显式记录 kind 与 run_id，避免预占退回被记成充值）。"""
    if amount <= 0:
        raise ValueError("充值金额必须为正")
    _ensure(ctx)
    now = time.time()
    amt = round(float(amount), 3)
    with I._LOCK, I._db() as c:
        c.execute(
            "UPDATE credits SET balance=ROUND(balance+?,3), updated_at=? WHERE tenant_id=?", (amt, now, ctx.tenant_id)
        )
        c.execute(
            "INSERT INTO credit_ledger(tenant_id,user_id,delta,reason,run_id,kind,created_at) VALUES(?,?,?,?,?,?,?)",
            (ctx.tenant_id, user_id or ctx.user_id, amt, reason, run_id, kind, now),
        )
        row = c.execute("SELECT balance FROM credits WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()
    return float(row["balance"])


def charge(
    ctx: I.Context,
    amount: float,
    reason: str,
    run_id: str | None = None,
    *,
    kind: str = "charge",
) -> float:
    """扣额度。余额可以为负（欠费），但新运行会被预检拦住。返回新余额。"""
    if amount < 0:
        raise ValueError("扣费金额不能为负")
    _ensure(ctx)
    now = time.time()
    amt = round(float(amount), 3)
    with I._LOCK, I._db() as c:
        c.execute(
            "UPDATE credits SET balance=ROUND(balance-?,3), updated_at=? WHERE tenant_id=?", (amt, now, ctx.tenant_id)
        )
        c.execute(
            "INSERT INTO credit_ledger(tenant_id,user_id,delta,reason,run_id,kind,created_at) VALUES(?,?,?,?,?,?,?)",
            (ctx.tenant_id, ctx.user_id, -amt, reason, run_id, kind, now),
        )
        row = c.execute("SELECT balance FROM credits WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()
    return float(row["balance"])


def precheck(ctx: I.Context, estimated: float = MIN_TO_START) -> float:
    """运行前预检。余额不够就抛 InsufficientCredit —— 不让运行开始。

    匿名模式（单机/CLI）不拦：单机没有额度概念。
    """
    if ctx.is_anonymous:
        return float("inf")
    bal = balance(ctx)
    need = max(MIN_TO_START, min(estimated, RUN_CAP))
    if bal < need:
        raise InsufficientCredit(bal, need)
    return bal


def reserve(ctx: I.Context, amount: float = MIN_TO_START, run_id: str | None = None) -> float:
    """原子预占额度：单条 UPDATE ... WHERE balance >= ?，并登记 reservations 表（阶段 2.8）。"""
    if ctx.is_anonymous:
        return float("inf")
    need = round(max(MIN_TO_START, min(float(amount), RUN_CAP)), 3)
    _ensure(ctx)
    now = time.time()
    with I._LOCK, I._db() as c:
        cur = c.execute(
            "UPDATE credits SET balance=ROUND(balance-?,3), updated_at=? WHERE tenant_id=? AND balance>=?",
            (need, now, ctx.tenant_id, need),
        )
        if cur.rowcount == 0:
            row = c.execute("SELECT balance FROM credits WHERE tenant_id=?", (ctx.tenant_id,)).fetchone()
            raise InsufficientCredit(float(row["balance"]) if row else 0.0, need)
        c.execute(
            "INSERT INTO credit_ledger(tenant_id,user_id,delta,reason,run_id,kind,created_at) VALUES(?,?,?,?,?,?,?)",
            (ctx.tenant_id, ctx.user_id, -need, "运行预占", run_id, "reserve", now),
        )
        if run_id:
            c.execute(
                "INSERT OR REPLACE INTO reservations(run_id,tenant_id,user_id,amount,status,created_at)"
                " VALUES(?,?,?,?,'open',?)",
                (run_id, ctx.tenant_id, ctx.user_id, need, now),
            )
        return need


def settle(ctx: I.Context, reserved: float, actual: float, reason: str, run_id: str | None = None) -> float:
    """结算预占额度：退回多余部分（kind=refund）或补扣差额（kind=settle_extra），关闭 reservation。"""
    if ctx.is_anonymous:
        return float("inf")
    capped_actual = round(max(0.0, min(float(actual), RUN_CAP)), 3)
    diff = round(float(reserved) - capped_actual, 3)
    if run_id:
        with I._LOCK, I._db() as c:
            c.execute("UPDATE reservations SET status='settled', settled_at=? WHERE run_id=?", (time.time(), run_id))
    if abs(diff) < 1e-9:
        return balance(ctx)
    if diff > 0:
        return grant(ctx, diff, f"{reason}（预占退回）", user_id=ctx.user_id, kind="refund", run_id=run_id)
    return charge(ctx, -diff, f"{reason}（超预占补扣）", run_id=run_id, kind="settle_extra")


def refund_orphan_reservations() -> int:
    """启动时退回所有没有对应活跃运行的未结算预占（阶段 2.8）。"""
    I.init_db()
    now = time.time()
    count = 0
    with I._LOCK, I._db() as c:
        rows = c.execute(
            "SELECT r.run_id, r.tenant_id, r.user_id, r.amount"
            " FROM reservations r"
            " LEFT JOIN run_jobs j ON j.run_id=r.run_id"
            " WHERE r.status='open' AND (j.run_id IS NULL OR j.status NOT IN ('queued','running'))"
        ).fetchall()
        for r in rows:
            amt = round(float(r["amount"]), 3)
            c.execute(
                "UPDATE credits SET balance=ROUND(balance+?,3), updated_at=? WHERE tenant_id=?",
                (amt, now, r["tenant_id"]),
            )
            c.execute(
                "INSERT INTO credit_ledger(tenant_id,user_id,delta,reason,run_id,kind,created_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (r["tenant_id"], r["user_id"], amt, "启动退回孤儿预占", r["run_id"], "refund", now),
            )
            c.execute(
                "UPDATE reservations SET status='refunded', settled_at=? WHERE run_id=?",
                (now, r["run_id"]),
            )
            count += 1
    return count


def tokens_to_credits(tokens: int) -> float:
    return max(0.0, float(tokens)) / TOKENS_PER_CREDIT


def cpu_seconds_to_credits(seconds: float) -> float:
    return max(0.0, float(seconds)) / CPU_SECONDS_PER_CREDIT


def usage_of(tokens: int = 0, cpu_seconds: float = 0.0) -> dict:
    """一次运行的用量折算明细。"""
    t = tokens_to_credits(tokens)
    c = cpu_seconds_to_credits(cpu_seconds)
    return {
        "tokens": tokens,
        "cpu_seconds": round(cpu_seconds, 2),
        "token_credits": round(t, 4),
        "cpu_credits": round(c, 4),
        "total": round(t + c, 4),
    }


def ledger(ctx: I.Context, limit: int = 100) -> list[dict]:
    """本租户的额度流水。"""
    I.init_db()
    with I._db() as c:
        rows = c.execute(
            "SELECT id,user_id,delta,reason,run_id,COALESCE(kind,'legacy') AS kind,created_at FROM credit_ledger"
            " WHERE tenant_id=? ORDER BY id DESC LIMIT ?",
            (ctx.tenant_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def exhausted_verdict_reason() -> str:
    """额度用尽时的结论原因 —— 必须走未判定，不是未通过。"""
    return "credits_exhausted:额度用尽，运行被中止，本次没有结论"


def self_check() -> dict:
    """额度账本自检：预检拦截、扣费、欠费、流水对账、匿名豁免。"""
    import secrets

    out: dict = {}
    try:
        I.init_db()
        tid = f"credit-{secrets.token_hex(4)}"
        uid = I.create_user(tid, "probe", "pw")
        ctx = I.Context(tid, uid, "s")

        # 1. 新租户余额 0
        out["starts_zero"] = balance(ctx) == 0.0
        # 2. 预检拦住
        try:
            precheck(ctx, 10)
            out["precheck_blocks_empty"] = False
        except InsufficientCredit:
            out["precheck_blocks_empty"] = True
        # 3. 充值后能过
        grant(ctx, 50.0, "测试充值")
        out["grant_adds"] = abs(balance(ctx) - 50.0) < 1e-9
        try:
            precheck(ctx, 10)
            out["precheck_passes_after_grant"] = True
        except InsufficientCredit:
            out["precheck_passes_after_grant"] = False
        # 4. 扣费
        charge(ctx, 12.5, "测试扣费", "run-1")
        out["charge_subtracts"] = abs(balance(ctx) - 37.5) < 1e-9
        # 5. 欠费
        charge(ctx, 100.0, "超额扣费", "run-2")
        out["can_go_negative"] = balance(ctx) < 0
        try:
            precheck(ctx, 1)
            out["precheck_blocks_after_debt"] = False
        except InsufficientCredit:
            out["precheck_blocks_after_debt"] = True
        # 6. 流水对得上（物化余额 = 流水合计）
        rows = ledger(ctx, 1000)
        total = sum(r["delta"] for r in rows)
        out["ledger_matches_balance"] = abs(total - balance(ctx)) < 1e-6
        # 7. 折算
        out["token_rate"] = abs(tokens_to_credits(2000) - 2.0) < 1e-9
        out["cpu_rate"] = abs(cpu_seconds_to_credits(120) - 2.0) < 1e-9
        u = usage_of(tokens=1500, cpu_seconds=30)
        out["usage_total"] = abs(u["total"] - 2.0) < 1e-6
        # 8. 匿名豁免
        anon = I.anonymous_context("tab")
        out["anonymous_exempt"] = precheck(anon) == float("inf")
        # 9. 跨租户余额互不影响
        tid2 = f"credit-{secrets.token_hex(4)}"
        u2 = I.create_user(tid2, "probe2", "pw")
        ctx2 = I.Context(tid2, u2, "s2")
        out["tenant_isolated"] = balance(ctx2) == 0.0 and balance(ctx) < 0
        # 10. 额度用尽的原因文案走未判定
        out["reason_is_undetermined_style"] = "credits_exhausted" in exhausted_verdict_reason()

        with I._LOCK, I._db() as c:
            for t in (tid, tid2):
                c.execute("DELETE FROM credit_ledger WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM credits WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM sessions WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM users WHERE tenant_id=?", (t,))
                c.execute("DELETE FROM tenants WHERE tenant_id=?", (t,))
        out["cleaned"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    out["ok"] = all(v for k, v in out.items() if isinstance(v, bool))
    return out
