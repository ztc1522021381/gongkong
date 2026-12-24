"""Tests for gk.governance.db connection & transaction helpers."""

from __future__ import annotations

import pytest

from gk.governance import db


def test_db_session_commits_and_rolls_back(tmp_path):
    db_file = tmp_path / "test.db"
    with db.db_session(db_file) as c:
        c.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT INTO kv(k, v) VALUES('a', '1')")

    with pytest.raises(RuntimeError, match="boom"):
        with db.db_session(db_file) as c:
            c.execute("INSERT INTO kv(k, v) VALUES('b', '2')")
            raise RuntimeError("boom")

    with db.db_session(db_file) as c:
        rows = c.execute("SELECT k, v FROM kv ORDER BY k").fetchall()
    assert [(r["k"], r["v"]) for r in rows] == [("a", "1")]
