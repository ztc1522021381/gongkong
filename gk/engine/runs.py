"""Four-stage run lifecycle orchestration backed by ``gk.kernel.scope.Scope`` (D5).

Every run follows the exact sequence:
    prepare(scope) -> execute(scope, prepared) -> persist(scope, prepared, result) -> dispose(scope)

Whether execution finishes normally, is cancelled, times out, or raises, the
``Scope`` guarantees all registered cleanups (MCP connections, temp dirs,
sandboxes, subprocesses, locks) run in LIFO order with error isolation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from gk.kernel.scope import Scope


@dataclass
class RunLifecycleResult:
    ok: bool
    result: Any = None
    error: BaseException | None = None
    dispose_errors: list[tuple[str, str]] = field(default_factory=list)


def run_lifecycle(
    run_id: str,
    *,
    prepare: Callable[[Scope], Any],
    execute: Callable[[Scope, Any], Any],
    persist: Callable[[Scope, Any, Any], Any] | None = None,
    on_dispose_errors: Callable[[list[tuple[str, str]]], Any] | None = None,
) -> RunLifecycleResult:
    """Run ``prepare -> execute -> persist`` inside a LIFO ``Scope``."""
    scope = Scope(f"run:{run_id}")
    result: Any = None
    error: BaseException | None = None
    try:
        prepared = prepare(scope)
        result = execute(scope, prepared)
        if persist is not None:
            persist(scope, prepared, result)
    except BaseException as exc:  # noqa: BLE001
        error = exc
    finally:
        dispose_errors = scope.dispose()
        if dispose_errors and on_dispose_errors is not None:
            on_dispose_errors(dispose_errors)
    return RunLifecycleResult(ok=error is None, result=result, error=error, dispose_errors=dispose_errors)
