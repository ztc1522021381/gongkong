"""项目注册表的边界：项目名白名单、例题保护、写入不越界。"""

import json

import pytest

import registry

SRC = "PROGRAM Main\nVAR\n Start : BOOL;\nEND_VAR\n Start := TRUE;\nEND_PROGRAM\n"


@pytest.fixture()
def projects(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "PROJECTS_DIR", tmp_path)
    registry._draft_cache.clear()
    return tmp_path


def make_project(root, pid, *, builtin=False, source=SRC):
    d = root / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "main.st").write_text(source, encoding="utf-8")
    spec = {"id": pid, "title": pid, "points": [], "steps": [], "interlocks": [], "safety": []}
    if builtin:
        spec["builtin"] = True
    (d / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    return d


@pytest.mark.parametrize(
    "bad",
    ["..", "../q1", "q1/", "q1\\..", "C:\\Windows", "", ".", ".hidden", "_x", "a b", "a/b", "a\\b", "x" * 41],
)
def test_project_dir_rejects(projects, bad):
    with pytest.raises(ValueError):
        registry.project_dir(bad)


@pytest.mark.parametrize("ok", ["q1", "水罐液位控制", "abc_123", "A1"])
def test_project_dir_accepts(projects, ok):
    assert registry.project_dir(ok).parent == projects.resolve()


def test_delete_refuses_builtin(projects):
    make_project(projects, "q1", builtin=True)
    with pytest.raises(PermissionError):
        registry.delete_project("q1")
    assert (projects / "q1" / "main.st").exists()


def test_delete_protection_reads_spec_not_name(projects):
    """例题保护看 spec 里的 builtin，不是看名字像不像 q+数字。"""
    make_project(projects, "q9", builtin=True)
    with pytest.raises(PermissionError):
        registry.delete_project("q9")


def test_delete_refuses_traversal(projects):
    make_project(projects, "q1", builtin=True)
    victim = projects.parent / "victim.txt"
    victim.write_text("x", encoding="utf-8")
    for bad in ("..", "q1/", "../"):
        with pytest.raises(ValueError):
            registry.delete_project(bad)
    assert victim.exists()
    assert (projects / "q1" / "main.st").exists()


def test_delete_normal_then_missing(projects):
    make_project(projects, "mine")
    assert registry.delete_project("mine") is True
    assert not (projects / "mine").exists()
    assert registry.delete_project("mine") is False


def test_delete_refuses_broken_spec(projects):
    d = make_project(projects, "broken")
    (d / "spec.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(PermissionError):
        registry.delete_project("broken")


def test_writes_stay_inside_project(projects):
    make_project(projects, "mine")
    registry.save_source("mine", "PROGRAM Main\nEND_PROGRAM\n")
    registry.save_task_text("mine", "题面")
    registry.save_draft("mine", {"a": 1})
    assert (projects / "mine" / "main.st.bak").exists()
    assert (projects / "mine" / "task.md").exists()
    for bad in ("..", "mine/../..", "/etc"):
        with pytest.raises(ValueError):
            registry.save_task_text(bad, "x")


def test_accept_and_rollback_candidate(projects, tmp_path, monkeypatch):
    """接受候选版有闸门：无验收记录或伪造 gate 默认拒绝；真落盘且哈希匹配才放行。"""
    import verdict as V

    monkeypatch.setattr(registry, "HERE", tmp_path)
    make_project(projects, "mine")
    cand_src = "PROGRAM Main\nEND_PROGRAM\n"
    (projects / "mine" / "agent.st").write_text(cand_src, encoding="utf-8")
    assert registry.agent_source("mine")
    with pytest.raises(PermissionError):
        registry.accept_agent_code("mine")
    # 直接传入伪造 gate（未经落盘与哈希校验）必须被拒绝
    with pytest.raises(PermissionError):
        registry.accept_agent_code("mine", gate={"verdict": "pass", "run_id": "forged"})
    assert (projects / "mine" / "agent.st").exists()  # 未验收不动 main.st

    pkg = V.build_acceptance(
        run_id="r1",
        project_id="mine",
        started_at="2026-12-07T00:00:00Z",
        finished_at="2026-12-07T00:00:01Z",
        verdict=V.PASS,
        verdict_reason=["all_rules_executed_pass"],
        artifacts={"code_sha256": V.sha256_text(cand_src)},
        rules=[],
        scenes={"ran": True},
        consistency={"ok": True},
        validate={"ok": True},
        agent={"finished": True},
        expected_rule_count=0,
    )
    # 仅有内存包但未在服务端落盘 → 拒绝
    with pytest.raises(PermissionError):
        registry.accept_agent_code("mine", gate=pkg)

    V.write_acceptance(tmp_path, pkg)
    registry.accept_agent_code("mine", gate=pkg)
    assert not (projects / "mine" / "agent.st").exists()
    assert "END_PROGRAM" in registry.load_source("mine")
    assert (projects / "mine" / "main.st.bak").exists()


def test_accept_refuses_undetermined(projects):
    make_project(projects, "mine")
    (projects / "mine" / "agent.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    with pytest.raises(PermissionError):
        registry.accept_agent_code("mine", gate={"verdict": "undetermined", "run_id": "r2"})
    with pytest.raises(PermissionError):
        registry.accept_agent_code("mine", gate={"verdict": "fail", "run_id": "r3"})


def test_accept_force_writes_audit(projects, tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "HERE", tmp_path)
    make_project(projects, "mine")
    (projects / "mine" / "agent.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    r = registry.accept_agent_code("mine", force=True, gate={"verdict": "undetermined", "run_id": "r4"})
    assert r["forced"] is True and r["accepted_verdict"] == "undetermined"
    audit = (tmp_path / "out" / "accept.jsonl").read_text(encoding="utf-8")
    assert '"forced": true' in audit and '"verdict": "undetermined"' in audit


def test_save_spec_rejects_unparseable_rule(projects):
    d = make_project(projects, "mine")
    spec = {
        "id": "mine",
        "title": "mine",
        "points": [{"tag": "Start", "dir": "DI", "type": "BOOL"}],
        "steps": [],
        "safety": [],
        "interlocks": [{"name": "气缸未复位", "when": "state=0", "rule": "CylDown=0 时禁止启动"}],
    }
    with pytest.raises(registry.SpecRuleError):
        registry.save_spec("mine", spec)
    # 旧的 spec.json 没被动过
    assert "气缸未复位" not in (d / "spec.json").read_text(encoding="utf-8")


def test_save_spec_backfills_structured(projects):
    make_project(projects, "mine")
    spec = {
        "id": "mine",
        "title": "mine",
        "points": [
            {"tag": "SafetyDoor", "dir": "DI", "type": "BOOL"},
            {"tag": "BeltRun", "dir": "DO", "type": "BOOL"},
            {"tag": "LampRed", "dir": "DO", "type": "BOOL"},
        ],
        "steps": [],
        "safety": [],
        "interlocks": [{"name": "安全门", "when": "any", "rule": "SafetyDoor=0 → 下一周期 BeltRun=0、LampRed=1"}],
    }
    saved = registry.save_spec("mine", spec)
    r = saved["interlocks"][0]
    assert r["trigger"]["all_of"][0]["tag"] == "SafetyDoor"
    assert r["expect"]["timing"] == "next_cycle"
    assert len(r["expect"]["all_of"]) == 2
    assert r["legacy_derived"] is True


def test_save_spec_rejects_empty_expect(projects):
    make_project(projects, "mine")
    spec = {
        "id": "mine",
        "title": "mine",
        "points": [{"tag": "A", "dir": "DI", "type": "BOOL"}, {"tag": "B", "dir": "DO", "type": "BOOL"}],
        "steps": [],
        "safety": [],
        "interlocks": [
            {
                "name": "空期望",
                "trigger": {"all_of": [{"tag": "A", "op": "=", "value": 1}]},
                "expect": {"timing": "next_cycle", "all_of": []},
            }
        ],
    }
    with pytest.raises(registry.SpecRuleError):
        registry.save_spec("mine", spec)


def test_save_spec_rejects_unknown_tag(projects):
    make_project(projects, "mine")
    spec = {
        "id": "mine",
        "title": "mine",
        "points": [{"tag": "A", "dir": "DI", "type": "BOOL"}],
        "steps": [],
        "safety": [],
        "interlocks": [
            {
                "name": "幽灵",
                "trigger": {"all_of": [{"tag": "Ghost", "op": "=", "value": 1}]},
                "expect": {"timing": "next_cycle", "all_of": [{"tag": "A", "op": "=", "value": 0}]},
            }
        ],
    }
    with pytest.raises(registry.SpecRuleError):
        registry.save_spec("mine", spec)


def test_validate_st_rejects_non_st():
    assert registry.validate_st("hello world, this is not a program")["ok"] is False
    assert registry.validate_st(SRC)["ok"] is True
