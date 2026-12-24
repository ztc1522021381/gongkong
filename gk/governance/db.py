"""Shared SQLite connection & transaction context manager (Layer 1: governance).

Ensures WAL mode, foreign keys, commit/rollback semantics, and guaranteed
connection closure (preventing WAL file-handle leaks).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path


def connect_sqlite(db_path: Path | str, *, timeout: float = 15.0) -> sqlite3.Connection:
    """Open a WAL-mode SQLite connection with ``row_factory = sqlite3.Row``."""
    p = Path(db_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=timeout, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextlib.contextmanager
def db_session(db_path: Path | str, *, timeout: float = 15.0) -> Iterator[sqlite3.Connection]:
    """Context manager that commits on success, rolls back on error, and always closes."""
    c = connect_sqlite(db_path, timeout=timeout)
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
