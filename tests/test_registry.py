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


def test_accept_and_rollback_candidate(projects):
    make_project(projects, "mine")
    (projects / "mine" / "agent.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    assert registry.agent_source("mine")
    registry.accept_agent_code("mine")
    assert not (projects / "mine" / "agent.st").exists()
    assert "END_PROGRAM" in registry.load_source("mine")
    assert (projects / "mine" / "main.st.bak").exists()


def test_validate_st_rejects_non_st():
    assert registry.validate_st("hello world, this is not a program")["ok"] is False
    assert registry.validate_st(SRC)["ok"] is True
