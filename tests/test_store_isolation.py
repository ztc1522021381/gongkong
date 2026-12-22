"""租户隔离（webapp/store.py）—— 不需要编译器。

架构方案 6.5 的硬要求：跨租户越权测试必须全被拒。
"""

from __future__ import annotations


import pytest

from webapp import identity as I
from webapp import store as S


@pytest.fixture(autouse=True)
def _tmp(tmp_path, monkeypatch):
    """每个用例独立的库与租户目录。"""
    monkeypatch.setattr(I, "DB_PATH", tmp_path / "platform.db")
    monkeypatch.setattr(I, "PBKDF2_ROUNDS", 1000)
    monkeypatch.setattr(S, "ROOT", tmp_path)
    I.init_db()


def _ctx(tenant: str, user: str = "u", session: str = "s") -> I.Context:
    return I.Context(tenant, user, session)


# ------------------------------------------------------------ 路径安全 -----
def test_tenant_root_under_out_tenants():
    p = S.tenant_root(_ctx("t1"))
    assert p.parts[-2:] == ("tenants", "t1")
    assert "out" in p.parts


def test_tenant_path_rejects_traversal():
    c = _ctx("t1")
    for bad in ("..", "../..", "/etc/passwd", "a/b", "a\\b", "", ".", "..\\x"):
        with pytest.raises(S.TenantError):
            S.tenant_path(c, "runs", bad)


def test_bad_tenant_ids_rejected():
    for bad in ("../etc", "A" * 100, "UPPER", "", "a/b", "-lead", "_lead", "a b"):
        with pytest.raises(S.TenantError):
            S.tenant_root(_ctx(bad))


def test_good_tenant_ids_accepted():
    for good in ("default", "t1", "acme-corp", "a_b", "0abc", "x" * 64):
        S.tenant_root(_ctx(good))  # 不抛异常


def test_tenant_path_normal_use():
    p = S.tenant_path(_ctx("t1"), "runs", "run1", "artifacts")
    assert str(p).replace("\\", "/").endswith("out/tenants/t1/runs/run1/artifacts")


# ------------------------------------------------------------ 运行记录 -----
def test_record_and_list_runs():
    c = _ctx("t1")
    S.record_run(c, "r1", "q1", "plc", "pass", "ok")
    S.record_run(c, "r2", "q2", "plc", "fail", "bad")
    rows = S.list_runs(c)
    assert len(rows) == 2
    assert {r["run_id"] for r in rows} == {"r1", "r2"}


def test_runs_tenant_isolated():
    a, b = _ctx("ta"), _ctx("tb")
    S.record_run(a, "ra", "q1", "plc", "pass")
    S.record_run(b, "rb", "q2", "plc", "fail")
    assert [r["run_id"] for r in S.list_runs(a)] == ["ra"]
    assert [r["run_id"] for r in S.list_runs(b)] == ["rb"]


def test_get_run_cross_tenant_returns_none():
    """跨租户读 run_id 返回 None（不泄露「这条存在」）。"""
    a, b = _ctx("ta"), _ctx("tb")
    S.record_run(b, "secret-run", "q1", "plc", "pass")
    assert S.get_run(a, "secret-run") is None
    assert S.get_run(b, "secret-run") is not None


def test_get_run_parses_payload():
    c = _ctx("t1")
    S.record_run(c, "r1", "q1", "plc", "pass", payload={"turns": 5})
    r = S.get_run(c, "r1")
    assert r["payload"]["turns"] == 5


# ------------------------------------------------------------ 验收包 -------
def test_acceptance_write_read():
    c = _ctx("t1")
    S.write_acceptance(c, "r1", {"verdict": "pass", "n": 1})
    pkg = S.read_acceptance(c, "r1")
    assert pkg["verdict"] == "pass" and pkg["n"] == 1


def test_acceptance_cross_tenant_blocked():
    a, b = _ctx("ta"), _ctx("tb")
    S.write_acceptance(b, "rb", {"verdict": "pass", "secret": "B"})
    assert S.read_acceptance(a, "rb") is None


def test_acceptance_missing_returns_none():
    assert S.read_acceptance(_ctx("t1"), "no-such-run") is None


# -------------------------------------------------------------- 产物 -------
def test_artifact_write_list_read():
    c = _ctx("t1")
    meta = S.write_artifact(c, "r1", {"type": "code", "title": "ST", "data": {"content": "x"}})
    assert meta["object_key"] == "r1/artifacts/001-code.json"
    lst = S.list_artifacts(c, "r1")
    assert len(lst) == 1 and lst[0]["type"] == "code"
    got = S.read_artifact(c, meta["object_key"])
    assert got["data"]["content"] == "x"


def test_artifact_numbering_increments():
    c = _ctx("t1")
    S.write_artifact(c, "r1", {"type": "code", "data": {}})
    S.write_artifact(c, "r1", {"type": "verdict", "data": {}})
    keys = [a["object_key"] for a in S.list_artifacts(c, "r1")]
    assert keys == ["r1/artifacts/001-code.json", "r1/artifacts/002-verdict.json"]


def test_artifact_cross_tenant_blocked():
    a, b = _ctx("ta"), _ctx("tb")
    S.write_artifact(b, "rb", {"type": "code", "data": {"content": "B 的代码"}})
    assert S.list_artifacts(a, "rb") == []
    for key in ("rb/artifacts/001-code.json", "rb/../../etc/passwd", "rb"):
        with pytest.raises((FileNotFoundError, S.TenantError)):
            S.read_artifact(a, key)


def test_artifact_rejects_non_json():
    c = _ctx("t1")
    d = S.artifacts_dir(c, "r1")
    (d / "x.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        S.read_artifact(c, "r1/artifacts/x.txt")


# -------------------------------------------------------------- 历史 -------
def test_history_append_read():
    c = _ctx("t1")
    S.append_history(c, {"task": "q1", "verdict": "pass"})
    S.append_history(c, {"task": "q2", "verdict": "fail"})
    rows = S.read_history(c)
    assert len(rows) == 2
    assert all(r["tenant_id"] == "t1" for r in rows)


def test_history_tenant_isolated():
    a, b = _ctx("ta"), _ctx("tb")
    S.append_history(a, {"task": "q1"})
    S.append_history(b, {"task": "q2"})
    assert [r["task"] for r in S.read_history(a)] == ["q1"]
    assert [r["task"] for r in S.read_history(b)] == ["q2"]


def test_history_empty_returns_empty():
    assert S.read_history(_ctx("nobody")) == []


def test_history_skips_bad_json():
    c = _ctx("t1")
    S.append_history(c, {"task": "q1"})
    p = S.tenant_path(c, "history.jsonl")
    with p.open("a", encoding="utf-8") as f:
        f.write("not json\n")
    S.append_history(c, {"task": "q2"})
    rows = S.read_history(c)
    assert len(rows) == 2  # 坏行被跳过，好行都在


# ------------------------------------------------------------ 越权自检 -----
def test_isolation_self_check_passes():
    """跨租户越权测试必须全过 —— 架构方案 6.5 的硬要求。"""
    r = S.isolation_self_check()
    assert r["ok"], r
    for k in (
        "dir_isolated",
        "dir_under_own",
        "traversal_blocked",
        "bad_tenant_blocked",
        "runs_isolated",
        "cross_tenant_run_blocked",
        "cross_tenant_run_blocked_rev",
        "acceptance_own",
        "cross_tenant_acceptance_blocked",
        "artifacts_own",
        "cross_tenant_artifacts_empty",
        "cross_tenant_artifact_blocked",
        "history_isolated",
        "audit_isolated",
        "cleaned",
    ):
        assert r[k] is True, f"{k} = {r.get(k)}"


def test_isolation_self_check_cleans_up():
    """自检不能留下临时租户数据。"""
    S.isolation_self_check()
    with I._conn() as c:
        n = c.execute("SELECT COUNT(*) FROM tenants WHERE tenant_id LIKE 'iso-%'").fetchone()[0]
    assert n == 0


# ------------------------------------------------- 方向是第二标签 ----------
def test_direction_is_second_axis_not_isolation():
    """方向只是标签，不能当隔离轴 —— 同一租户的两个方向共享身份。"""
    c = _ctx("t1")
    S.record_run(c, "r-plc", "q1", "plc", "pass")
    S.record_run(c, "r-emb", "fw1", "embedded", "pass")
    rows = S.list_runs(c)
    assert len(rows) == 2
    assert {r["direction"] for r in rows} == {"plc", "embedded"}
    # 同租户能互相看到（方向不隔离数据）
    assert S.get_run(c, "r-emb") is not None
