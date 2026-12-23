"""Minimal lifecycle Scope and RunContext (Layer 0, stdlib-only).

Design note (D1 — four effect classes)
--------------------------------------
Not all effects can be rolled back automatically. Every resource/tool action
falls into one of four classes:

1. **Auto-cleanable** (``auto_cleanup``):
   Subprocesses, containers, MCP client connections, registered tools, temp
   directories, sandboxes, file locks, session caches. Register their cleanup
   via ``scope.on_dispose(label, fn)``; ``scope.dispose()`` runs them in LIFO
   order.
2. **Device writes** (``manual_recovery``):
   Flashing firmware, erasing flash, writing registers, writing a PLC. Never
   auto-undoable: require explicit human approval before execution and backup
   original firmware when readable; recovery requires its own approval.
3. **Incurred cost / external requests** (``irreversible``):
   Outbound HTTP requests, consumed LLM token credits. Record honestly; do not
   pretend they can be undone.
4. **Append-only records** (``irreversible``):
   Audit logs, accepted code history. Append new entries only; reverting means
   re-accepting an older version.

Tool manifests therefore restrict ``rollback`` to the three values in
``ROLLBACK_CLASSES``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROLLBACK_CLASSES: tuple[str, ...] = ("auto_cleanup", "manual_recovery", "irreversible")


class Scope:
    """Thread-safe LIFO resource cleanup scope."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._undo: list[tuple[str, Callable[[], Any]]] = []
        self._closed = False
        self._lock = threading.Lock()

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def on_dispose(self, label: str, fn: Callable[[], Any]) -> None:
        """Register a cleanup callback. If already closed, run it immediately and raise."""
        with self._lock:
            if not self._closed:
                self._undo.append((label, fn))
                return
        # Scope already closed: clean up immediately, then report the programming error.
        try:
            fn()
        finally:
            raise RuntimeError(f"{self.name} 已关闭，{label} 已立即清理")

    def dispose(self) -> list[tuple[str, str]]:
        """Run all registered cleanups in LIFO order. Errors are isolated and returned."""
        with self._lock:
            if self._closed:
                return []
            self._closed = True
            items = self._undo[::-1]
            self._undo = []
        errors: list[tuple[str, str]] = []
        for label, fn in items:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                errors.append((label, repr(exc)))
        return errors

    def __enter__(self) -> Scope:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.dispose()


@dataclass
class RunContext:
    """Minimal run context carried through engine, bus, and packs."""

    scope: Scope
    run_id: str
    tenant_id: str
    user_id: str
    work_dir: Path
    deadline: Any = None
    approvals: Any = None
    audit: Callable[..., Any] | None = None
    log: Callable[..., Any] | None = None

    def on_dispose(self, label: str, fn: Callable[[], Any]) -> None:
        self.scope.on_dispose(label, fn)

    def dispose(self) -> list[tuple[str, str]]:
        return self.scope.dispose()
