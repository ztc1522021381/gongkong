"""阶段 2.1 & 2.5 回归测试：
- 2.1：projects/candidates 表、按 run_id 保存候选版、取消的运行不写回、spec_save 乐观锁冲突返回 conflict=True（409）
- 2.5：history / stats 走 store.read_history，跨租户隔离，session_key(ctx) 强绑定登录上下文
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import verdict as V  # noqa: E402
from webapp import api as web_api  # noqa: E402
from webapp import evidence  # noqa: E402
from webapp import identity as I  # noqa: E402
from webapp import store  # noqa: E402


def test_21_candidates_saved_per_run_and_isolated_by_tenant(tmp_path, monkeypatch):
    db = tmp_path / "out" / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    monkeypatch.setattr(store, "ROOT", tmp_path)
    I.init_db()

    ctx_a = I.Context("tenant-a", "alice", "sess-a", is_anonymous=False, role=I.ROLE_ENGINEER)
    ctx_b = I.Context("tenant-b", "bob", "sess-b", is_anonymous=False, role=I.ROLE_ENGINEER)

    p1 = store.save_candidate(
        ctx_a, "run-1", "q1", content="PROGRAM A1\nEND_PROGRAM\n", base_sha256="0" * 64, spec_sha256="1" * 64
    )
    p2 = store.save_candidate(
        ctx_a, "run-2", "q1", content="PROGRAM A2\nEND_PROGRAM\n", base_sha256="0" * 64, spec_sha256="1" * 64
    )
    assert p1.is_file() and p2.is_file() and p1 != p2
    assert len(store.list_candidates(ctx_a, "q1")) == 2
    assert store.list_candidates(ctx_b, "q1") == []


def test_21_spec_save_returns_conflict_on_stale_spec_sha(tmp_path, monkeypatch):
    cur_spec = {"id": "demo", "points": [], "interlocks": [{"name": "R1"}], "safety": []}
    monkeypatch.setattr(web_api, "_pid", lambda v: "demo")
    monkeypatch.setattr(web_api.registry, "load_spec", lambda _pid: cur_spec)
    monkeypatch.setattr(web_api.registry, "load_source", lambda _pid: "")
    monkeypatch.setattr(web_api.points, "parse_st_vars", lambda _src: set())

    stale_sha = V.sha256_text(
        evidence.canonical_spec_text({"id": "demo", "points": [], "interlocks": [], "safety": []})
    )
    res = web_api.spec_save({"id": "demo", "spec": cur_spec, "expected_spec_sha256": stale_sha})
    assert res.get("conflict") is True


def test_25_history_and_stats_are_tenant_isolated(tmp_path, monkeypatch):
    db = tmp_path / "out" / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    monkeypatch.setattr(store, "ROOT", tmp_path)
    I.init_db()

    ctx_a = I.Context("tenant-a", "alice", "sess-a", is_anonymous=False, role=I.ROLE_USER)
    ctx_b = I.Context("tenant-b", "bob", "sess-b", is_anonymous=False, role=I.ROLE_USER)

    store.append_history(ctx_a, {"task": "q1", "verdict": "pass", "ok": True})
    res_a = web_api.history({"_ctx": ctx_a}, ctx_a)
    res_b = web_api.history({"_ctx": ctx_b}, ctx_b)
    assert len(res_a["rows"]) == 1
    assert res_b["rows"] == []

    # session_key(ctx) 登录后忽略客户端自报 session
    assert web_api.session_key(ctx_a, {"session": "evil-spoof"}) == "tenant-a:sess-a"
