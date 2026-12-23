"""后台运行任务与断线续传事件日志（阶段 2.6）。

表结构由 `webapp/migrations.py` v4 管理：
  - `run_jobs`：queued | running | finished | failed | cancelled | interrupted
  - `run_events`：(run_id, seq) 复合主键，单调递增序号，供 SSE `Last-Event-ID` 补发续传
"""

from __future__ import annotations

import json
import time
from typing import Any

from . import identity as I

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_STATUSES = ("finished", "failed", "cancelled", "interrupted")
ALL_STATUSES = (*ACTIVE_STATUSES, *TERMINAL_STATUSES)


def create_job(
    ctx: I.Context,
    run_id: str,
    project_id: str,
    direction: str,
    request_obj: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """登记一个新的后台运行任务，初始状态为 queued。"""
    I.init_db()
    now = time.time()
    req_json = json.dumps(request_obj or {}, ensure_ascii=False, default=str)
    with I._LOCK, I._db() as c:
        c.execute(
            "INSERT INTO run_jobs(run_id,tenant_id,user_id,project_id,direction,status,request_json,created_at)"
            " VALUES(?,?,?,?,?,'queued',?,?)",
            (run_id, ctx.tenant_id, ctx.user_id, project_id, direction or "plc", req_json, now),
        )
    return {
        "run_id": run_id,
        "tenant_id": ctx.tenant_id,
        "user_id": ctx.user_id,
        "project_id": project_id,
        "direction": direction or "plc",
        "status": "queued",
        "created_at": now,
    }


def update_status(run_id: str, status: str) -> None:
    if status not in ALL_STATUSES:
        raise ValueError(f"非法任务状态：{status!r}")
    I.init_db()
    now = time.time()
    with I._LOCK, I._db() as c:
        if status == "running":
            c.execute("UPDATE run_jobs SET status=?, started_at=? WHERE run_id=?", (status, now, run_id))
        elif status in TERMINAL_STATUSES:
            c.execute("UPDATE run_jobs SET status=?, finished_at=? WHERE run_id=?", (status, now, run_id))
        else:
            c.execute("UPDATE run_jobs SET status=? WHERE run_id=?", (status, run_id))


def get_job(ctx: I.Context, run_id: str) -> dict[str, Any] | None:
    """按租户读取任务状态（跨租户返回 None）。"""
    I.init_db()
    with I._db() as c:
        row = c.execute(
            "SELECT run_id,tenant_id,user_id,project_id,direction,status,created_at,started_at,finished_at"
            " FROM run_jobs WHERE run_id=? AND tenant_id=?",
            (run_id, ctx.tenant_id),
        ).fetchone()
    return dict(row) if row else None


def append_event(run_id: str, kind: str, payload: dict[str, Any]) -> int:
    """原子追加事件并返回单调递增 seq（从 1 开始）。"""
    I.init_db()
    now = time.time()
    blob = json.dumps(payload, ensure_ascii=False, default=str)
    with I._LOCK, I._db() as c:
        row = c.execute("SELECT COALESCE(MAX(seq), 0) AS max_seq FROM run_events WHERE run_id=?", (run_id,)).fetchone()
        next_seq = int(row["max_seq"]) + 1
        c.execute(
            "INSERT INTO run_events(run_id,seq,kind,payload,created_at) VALUES(?,?,?,?,?)",
            (run_id, next_seq, kind, blob, now),
        )
    return next_seq


def list_events_after(run_id: str, after_seq: int = 0, limit: int = 500) -> list[dict[str, Any]]:
    """按序号返回 after_seq 之后的事件（供断线重连补发，严格不重复）。"""
    I.init_db()
    with I._db() as c:
        rows = c.execute(
            "SELECT seq,kind,payload,created_at FROM run_events WHERE run_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
            (run_id, int(after_seq), int(limit)),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            data = json.loads(r["payload"])
        except json.JSONDecodeError:
            data = {"raw": r["payload"]}
        out.append({"seq": int(r["seq"]), "kind": r["kind"], "payload": data, "created_at": r["created_at"]})
    return out


def recover_interrupted_jobs() -> list[str]:
    """服务启动时将遗留的 queued/running 任务标记为 interrupted（阶段 2.6）。"""
    I.init_db()
    now = time.time()
    with I._LOCK, I._db() as c:
        rows = c.execute("SELECT run_id FROM run_jobs WHERE status IN ('queued','running')").fetchall()
        ids = [str(r["run_id"]) for r in rows]
        if ids:
            c.execute(
                "UPDATE run_jobs SET status='interrupted', finished_at=? WHERE status IN ('queued','running')",
                (now,),
            )
    return ids
