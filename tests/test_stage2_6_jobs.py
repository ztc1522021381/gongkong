"""阶段 2.6 回归测试：后台运行任务表（run_jobs / run_events）、断线续传 seq、启动中断恢复。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import identity as I  # noqa: E402


def test_26_job_events_monotonic_and_replayable(tmp_path, monkeypatch):
    from webapp import jobs

    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    ctx_a = I.Context("tenant-a", "alice", "s1", is_anonymous=False, role=I.ROLE_USER)
    ctx_b = I.Context("tenant-b", "bob", "s2", is_anonymous=False, role=I.ROLE_USER)

    job = jobs.create_job(ctx_a, "run-100", "q1", "plc", {"prompt": "test"})
    assert job["status"] == "queued"

    s1 = jobs.append_event("run-100", "start", {"task": "q1"})
    s2 = jobs.append_event("run-100", "turn_start", {"turn": 1})
    s3 = jobs.append_event("run-100", "finish", {"verdict": "undetermined"})
    assert [s1, s2, s3] == [1, 2, 3]

    # 断线从 seq=1 续传，只返回 2 和 3（连续、不重复）
    replayed = jobs.list_events_after("run-100", after_seq=1)
    assert [e["seq"] for e in replayed] == [2, 3]

    # 跨租户不可读
    assert jobs.get_job(ctx_b, "run-100") is None
    assert jobs.get_job(ctx_a, "run-100") is not None


def test_26_startup_recovers_running_jobs_as_interrupted(tmp_path, monkeypatch):
    from webapp import jobs

    db = tmp_path / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    ctx = I.Context("default", "alice", "s1", is_anonymous=False, role=I.ROLE_USER)
    jobs.create_job(ctx, "run-crash", "q1", "plc", {"prompt": "x"})
    jobs.update_status("run-crash", "running")

    recovered = jobs.recover_interrupted_jobs()
    assert "run-crash" in recovered
    assert jobs.get_job(ctx, "run-crash")["status"] == "interrupted"
