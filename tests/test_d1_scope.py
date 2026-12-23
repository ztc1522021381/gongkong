"""Tests for D1: gk.kernel.scope (LIFO disposal, fault isolation, RunContext)."""

from __future__ import annotations

import pytest


def test_scope_disposes_in_lifo_order():
    from gk.kernel.scope import Scope

    order: list[str] = []
    s = Scope("run-1")
    s.on_dispose("first", lambda: order.append("first"))
    s.on_dispose("second", lambda: order.append("second"))
    s.on_dispose("third", lambda: order.append("third"))

    errs = s.dispose()
    assert errs == []
    assert order == ["third", "second", "first"]
    # Second dispose is idempotent
    assert s.dispose() == []
    assert order == ["third", "second", "first"]


def test_scope_continues_when_one_disposer_raises():
    from gk.kernel.scope import Scope

    order: list[str] = []
    s = Scope("run-2")
    s.on_dispose("a", lambda: order.append("a"))

    def _boom():
        order.append("b")
        raise RuntimeError("cleanup boom")

    s.on_dispose("b", _boom)
    s.on_dispose("c", lambda: order.append("c"))

    errs = s.dispose()
    assert order == ["c", "b", "a"]
    assert len(errs) == 1
    assert errs[0][0] == "b"
    assert "cleanup boom" in errs[0][1]


def test_scope_cleans_up_immediately_if_registered_after_close():
    from gk.kernel.scope import Scope

    cleaned = []
    s = Scope("run-3")
    s.dispose()

    with pytest.raises(RuntimeError, match="already closed|已关闭"):
        s.on_dispose("late", lambda: cleaned.append("late"))
    assert cleaned == ["late"]


def test_scope_context_manager_disposes_on_exception():
    from gk.kernel.scope import Scope

    cleaned = []
    with pytest.raises(ValueError, match="boom"):
        with Scope("run-4") as s:
            s.on_dispose("res", lambda: cleaned.append("res"))
            raise ValueError("boom")
    assert cleaned == ["res"]


def test_run_context_holds_scope_and_metadata(tmp_path):
    from gk.kernel.scope import ROLLBACK_CLASSES, RunContext, Scope

    assert ROLLBACK_CLASSES == ("auto_cleanup", "manual_recovery", "irreversible")
    scope = Scope("r-ctx")
    ctx = RunContext(
        scope=scope,
        run_id="r-ctx",
        tenant_id="default",
        user_id="alice",
        work_dir=tmp_path,
    )
    assert ctx.run_id == "r-ctx"
    assert ctx.tenant_id == "default"
    assert ctx.user_id == "alice"
    assert ctx.work_dir == tmp_path
    assert ctx.scope is scope
    assert ctx.dispose() == []
