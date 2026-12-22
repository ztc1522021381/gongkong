"""方向包机制（directions.py）与按会话隔离的状态（webapp/state.py）。

不需要编译器。
"""

import json

import pytest

import agent
import directions as D
from webapp import state


@pytest.fixture(autouse=True)
def _reset_direction_cache():
    """前面的用例会把 DIRECTIONS_DIR 换成 tmp_path；每个用例结束后复位，避免顺序污染。"""
    yield
    D.DIRECTIONS_DIR = D.HERE / "directions"
    D._cache = None


# ------------------------------------------------------------- 方向加载 -----
def test_three_directions_loaded():
    dirs = D.load_all(refresh=True)
    assert set(dirs) == {"plc", "embedded", "chem"}
    assert dirs["plc"].available is True
    # 嵌入式已接入（有 judge.py + prompt.md + 工具适配器）
    assert dirs["embedded"].available is True
    assert dirs["embedded"].judge_path and dirs["embedded"].judge_path.exists()
    # 化工仍是占位
    assert dirs["chem"].available is False


def test_plc_is_default():
    assert D.default_id() == "plc"


def test_plc_has_prompt_and_judge():
    d = D.get("plc")
    assert d.prompt_path and d.prompt_path.exists()
    assert d.judge_path and d.judge_path.exists()
    assert "结论三态" in d.prompt_text() or "verdict" in d.prompt_text().lower()


def test_public_shape_for_frontend():
    p = D.get("plc").public()
    for k in (
        "id",
        "name",
        "icon",
        "theme",
        "welcome",
        "suggestions",
        "disclaimer",
        "status",
        "available",
        "models",
        "renderers",
        "views",
        "tools",
        "has_judge",
    ):
        assert k in p, k
    assert p["has_judge"] is True
    # 嵌入式同样有验收器，公共字段齐全
    e = D.get("embedded").public()
    for k in (
        "id",
        "name",
        "icon",
        "theme",
        "welcome",
        "suggestions",
        "disclaimer",
        "status",
        "available",
        "models",
        "renderers",
        "views",
        "tools",
        "has_judge",
    ):
        assert k in e, k
    assert e["has_judge"] is True and e["available"] is True
    # 建设中的方向：前端显示占位，不允许运行
    q = D.get("chem").public()
    assert q["available"] is False and q["has_judge"] is False
    assert q["unavailable_reason"]


def test_unknown_direction_raises():
    with pytest.raises(D.DirectionError):
        D.get("nope")


def _mk_pack(tmp_path, pid, manifest):
    d = tmp_path / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "direction.yaml").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return d


def test_available_without_judge_is_rejected(tmp_path, monkeypatch):
    """硬规则：没有验收器的方向不能上架 —— 结论只能由验证器给出。"""
    _mk_pack(tmp_path, "nojudge", {"id": "nojudge", "name": "无验收器", "status": "available", "prompt": "p.md"})
    (tmp_path / "nojudge" / "p.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    with pytest.raises(D.DirectionError) as e:
        D.load_all(refresh=True)
    assert "没有验收器" in str(e.value) or "judge" in str(e.value)


def test_available_without_prompt_is_rejected(tmp_path, monkeypatch):
    _mk_pack(tmp_path, "noprompt", {"id": "noprompt", "name": "无提示词", "status": "available", "judge": "j.py"})
    (tmp_path / "noprompt" / "j.py").write_text("def decide(**k): return {}", encoding="utf-8")
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    with pytest.raises(D.DirectionError):
        D.load_all(refresh=True)


def test_building_direction_needs_no_judge(tmp_path, monkeypatch):
    """建设中的方向是占位，不需要验收器。"""
    _mk_pack(tmp_path, "wip", {"id": "wip", "name": "建设中", "status": "building", "unavailable_reason": "尚未接入"})
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    dirs = D.load_all(refresh=True)
    assert dirs["wip"].available is False
    assert dirs["wip"].unavailable_reason == "尚未接入"


def test_id_must_match_dirname(tmp_path, monkeypatch):
    _mk_pack(tmp_path, "abc", {"id": "xyz", "name": "对不上", "status": "building"})
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    with pytest.raises(D.DirectionError) as e:
        D.load_all(refresh=True)
    assert "一致" in str(e.value)


def test_unknown_renderer_rejected(tmp_path, monkeypatch):
    """方向不能自带前端代码，只能声明平台已有的渲染器。"""
    _mk_pack(
        tmp_path,
        "bad",
        {"id": "bad", "name": "坏渲染器", "status": "building", "renderers": ["code", "my-custom-widget"]},
    )
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    with pytest.raises(D.DirectionError) as e:
        D.load_all(refresh=True)
    assert "渲染器" in str(e.value)


def test_broken_manifest_json(tmp_path, monkeypatch):
    d = tmp_path / "broken"
    d.mkdir()
    (d / "direction.yaml").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path)
    D._cache = None
    with pytest.raises(D.DirectionError):
        D.load_all(refresh=True)


def test_no_directions_dir_is_empty(tmp_path, monkeypatch):
    """老部署没有 directions/ 目录时返回空表，不报错。"""
    monkeypatch.setattr(D, "DIRECTIONS_DIR", tmp_path / "nope")
    D._cache = None
    assert D.load_all(refresh=True) == {}


# ------------------------------------------------- 提示词按方向取 ----------
def test_prompt_comes_from_direction_not_code():
    text = agent.system_prompt_for("plc")
    assert "结论三态" in text
    assert text.strip() != agent.FALLBACK_PROMPT.strip()


def test_prompt_for_unknown_direction_falls_back():
    assert agent.system_prompt_for("nope") == agent.FALLBACK_PROMPT
    assert agent.system_prompt_for(None) == agent.FALLBACK_PROMPT


def test_agent_prompt_not_hardcoded_anymore():
    """agent.py 里不该再有 PLC 专用提示词正文（已搬进 directions/plc/prompt.md）。"""
    src = open(agent.__file__, encoding="utf-8").read()
    assert "你是 PLC / 工业控制领域的编程助手" not in src
    assert "validate_st" not in src.split("FALLBACK_PROMPT")[1].split("def system_prompt_for")[0]


# ------------------------------------------------------- 会话隔离 ---------
def test_two_sessions_do_not_share_code():
    state.clear_code()
    state.set_code("s1", "q1", "A")
    state.set_code("s2", "q1", "B")
    assert state.get_code("s1", "q1") == "A"
    assert state.get_code("s2", "q1") == "B"
    state.pop_code("s1", "q1")
    assert state.get_code("s1", "q1") is None
    assert state.get_code("s2", "q1") == "B"


def test_empty_session_is_the_legacy_bucket():
    """session 为空（老前端 / CLI / MCP）时退化成一个桶，行为与以前一致。"""
    state.clear_code()
    state.set_code(None, "q1", "X")
    assert state.get_code("", "q1") == "X"
    assert state.get_code(None, "q1") == "X"


def test_view_base_is_per_session():
    state.add_view_base("s1", "q1")
    assert state.in_view_base("s1", "q1") is True
    assert state.in_view_base("s2", "q1") is False
    state.discard_view_base("s1", "q1")
    assert state.in_view_base("s1", "q1") is False


def test_jobs_are_per_session():
    state.set_job("s1", "q1", {"done": False, "t0": 1})
    state.set_job("s2", "q1", {"done": True, "t0": 2})
    assert state.get_job("s1", "q1")["done"] is False
    assert state.get_job("s2", "q1")["done"] is True
    assert state.get_job("s3", "q1") is None


def test_new_session_is_unique():
    a, b = state.new_session(), state.new_session()
    assert a and b and a != b
    assert len(a) >= 16
