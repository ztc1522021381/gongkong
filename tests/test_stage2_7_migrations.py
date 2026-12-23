"""阶段 2.7 回归测试：数据库版本号（PRAGMA user_version）、迁移前备份、失败回滚、禁止外层裸调 _conn()。"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import identity as I  # noqa: E402


def test_27_init_db_sets_user_version_and_is_idempotent(tmp_path, monkeypatch):
    from webapp import migrations

    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    with sqlite3.connect(str(db)) as c:
        ver = c.execute("PRAGMA user_version").fetchone()[0]
    assert ver == len(migrations.STEPS) and ver >= 1

    # 重复执行幂等
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()
    with sqlite3.connect(str(db)) as c:
        ver2 = c.execute("PRAGMA user_version").fetchone()[0]
    assert ver2 == ver


def test_27_newer_db_version_refused(tmp_path):
    from webapp import migrations

    db = tmp_path / "future.db"
    with sqlite3.connect(str(db)) as c:
        c.execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError, match="比程序新"):
        migrations.migrate(db)


def test_27_failed_migration_rolls_back_version_and_data(tmp_path):
    from webapp import migrations

    db = tmp_path / "rollback.db"

    def step1(c: sqlite3.Connection) -> None:
        c.execute("CREATE TABLE t1 (id INTEGER PRIMARY KEY)")

    def bad_step2(c: sqlite3.Connection) -> None:
        c.execute("INSERT INTO t1 VALUES (1)")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        migrations.migrate(db, steps=(step1, bad_step2))

    with sqlite3.connect(str(db)) as c:
        ver = c.execute("PRAGMA user_version").fetchone()[0]
        cnt = c.execute("SELECT COUNT(*) FROM t1").fetchone()[0]
    assert ver == 1
    assert cnt == 0


def test_27_no_external_conn_calls_in_webapp():
    for name in ("credits.py", "store.py"):
        txt = (ROOT / "webapp" / name).read_text(encoding="utf-8")
        assert "_conn(" not in txt, f"webapp/{name} 仍直接调用 _conn()，应改用 _db()"
