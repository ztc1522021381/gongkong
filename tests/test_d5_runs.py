"""Tests for D5: gk.engine.runs four-stage lifecycle with LIFO Scope cleanup."""

from __future__ import annotations

from gk.engine.runs import run_lifecycle


def test_run_lifecycle_runs_all_stages_and_disposes_lifo():
    events: list[str] = []

    def prepare(scope):
        events.append("prepare")
        scope.on_dispose("sandbox", lambda: events.append("dispose:sandbox"))
        scope.on_dispose("mcp", lambda: events.append("dispose:mcp"))
        return {"prepared": True}

    def execute(scope, prep):
        assert prep == {"prepared": True}
        events.append("execute")
        return {"verdict": "pass"}

    def persist(scope, prep, res):
        assert res == {"verdict": "pass"}
        events.append("persist")

    outcome = run_lifecycle("r1", prepare=prepare, execute=execute, persist=persist)
    assert outcome.ok is True
    assert outcome.result == {"verdict": "pass"}
    assert outcome.dispose_errors == []
    assert events == ["prepare", "execute", "persist", "dispose:mcp", "dispose:sandbox"]


def test_run_lifecycle_disposes_even_on_exception_and_reports_cleanup_errors():
    events: list[str] = []
    seen_dispose_errs: list[tuple[str, str]] = []

    def prepare(scope):
        scope.on_dispose("a", lambda: events.append("dispose:a"))

        def _bad():
            events.append("dispose:b")
            raise RuntimeError("cleanup failed")

        scope.on_dispose("b", _bad)
        return None

    def execute(scope, _prep):
        events.append("execute")
        raise TimeoutError("run timed out")

    outcome = run_lifecycle(
        "r2",
        prepare=prepare,
        execute=execute,
        on_dispose_errors=lambda errs: seen_dispose_errs.extend(errs),
    )
    assert outcome.ok is False
    assert isinstance(outcome.error, TimeoutError)
    assert events == ["execute", "dispose:b", "dispose:a"]
    assert len(outcome.dispose_errors) == 1
    assert seen_dispose_errs == outcome.dispose_errors
