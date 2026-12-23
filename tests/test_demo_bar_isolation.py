"""Tests verifying built-in PLC examples (q1/q2/q3) are isolated into the Demo bar."""

from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_builtin_demo_projects_remain_intact_on_disk():
    import registry

    projs = {p["id"]: p for p in registry.list_projects()}
    for pid in ("q1", "q2", "q3"):
        assert pid in projs, f"demo project {pid} must stay available for regressions"
        assert projs[pid]["builtin"] is True


def test_index_html_has_isolated_collapsible_demo_bar():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="demoFold"' in html
    assert 'id="demoList"' in html
    assert 'id="nvDemo"' in html
    assert "<details" in html and 'id="demoFold"' in html
    # Must be collapsed by default (no "open" attribute on demoFold)
    for line in html.splitlines():
        if 'id="demoFold"' in line:
            assert " open" not in line, "demo bar should start collapsed"


def test_app_js_separates_user_projects_from_demo_projects():
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "S.projects.filter(p => !p.builtin)" in js
    assert "S.projects.filter(p => p.builtin)" in js
    assert '<optgroup label="我的项目">' in js
    assert '<optgroup label="演示示例">' in js
    assert "userProjects.map(projBtnHtml)" in js
    assert "demoProjects.map(projBtnHtml)" in js
