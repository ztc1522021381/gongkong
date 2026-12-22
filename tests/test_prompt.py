"""首页输入的题面优先；没有就用项目题面；再没有用 task.md；最后兜底。"""

import json

import pytest

import registry
from webapp.runner import _NO_PROMPT, resolve_prompt

SRC = "PROGRAM Main\nVAR\n Start : BOOL;\nEND_VAR\n Start := TRUE;\nEND_PROGRAM\n"


@pytest.fixture()
def projects(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "PROJECTS_DIR", tmp_path)
    registry._draft_cache.clear()
    return tmp_path


def _mk(root, pid, spec):
    d = root / pid
    d.mkdir(parents=True)
    (d / "main.st").write_text(SRC, encoding="utf-8")
    (d / "spec.json").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")


def test_user_prompt_wins(projects):
    _mk(projects, "p1", {"title": "p1", "points": [], "steps": [], "prompt": "项目题面"})
    assert resolve_prompt("p1", "  写个启停保  ") == "写个启停保"


def test_falls_back_to_spec_prompt(projects):
    _mk(projects, "p1", {"title": "p1", "points": [], "steps": [], "prompt": "项目题面"})
    assert resolve_prompt("p1", None) == "项目题面"
    assert resolve_prompt("p1", "   ") == "项目题面"


def test_falls_back_to_task_md(projects):
    _mk(projects, "p1", {"title": "p1", "points": [], "steps": []})
    (projects / "p1" / "task.md").write_text("题面文件", encoding="utf-8")
    assert resolve_prompt("p1", None) == "题面文件"


def test_final_fallback(projects):
    _mk(projects, "p1", {"title": "p1", "points": [], "steps": []})
    assert resolve_prompt("p1", None) == _NO_PROMPT


def test_prompt_is_capped(projects):
    _mk(projects, "p1", {"title": "p1", "points": [], "steps": []})
    assert len(resolve_prompt("p1", "x" * 9000)) == 4000
