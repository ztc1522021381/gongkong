"""结果类型契约（results.py）——纯函数，不需要编译器。"""

import json

import pytest

import results as R


# ------------------------------------------------------------- 类型契约 ----
def test_all_types_have_required_fields():
    """每种类型都声明了必填字段，且这些字段能构造出合规结果。"""
    samples = {
        "markdown": {"text": "# 标题"},
        "code": {"language": "iecst", "content": "PROGRAM Main\nEND_PROGRAM"},
        "diff": {"base_sha256": "ab" * 32, "patch": "--- a\n+++ b"},
        "table": {"columns": ["a"], "rows": [[1]]},
        "timeseries": {"x": [1, 2], "series": [{"name": "s", "values": [0, 1]}]},
        "verdict": {"verdict": "pass"},
        "acceptance": {"acceptance_id": "r1"},
        "file": {"name": "a.st", "mime": "text/plain", "size": 10},
        "log": {"lines": ["ok"]},
        "diagram": {"format": "mermaid", "content": "graph TD;A-->B;"},
    }
    assert set(samples) == set(R.TYPES)
    for kind, fields in samples.items():
        r = R.make(kind, f"{kind} 标题", **fields)
        assert r["type"] == kind and r["title"] == f"{kind} 标题"
        assert "created_at" in r and "data" in r
        R.validate(r)


def test_unknown_type_rejected():
    with pytest.raises(R.ResultError) as e:
        R.make("my-widget", "x", foo=1)
    assert "未知结果类型" in str(e.value)


def test_missing_required_field_rejected():
    with pytest.raises(R.ResultError) as e:
        R.make("table", "x", columns=["a"])  # 缺 rows
    assert "rows" in str(e.value)
    with pytest.raises(R.ResultError) as e:
        R.make("verdict", "x")  # 缺 verdict
    assert "verdict" in str(e.value)


def test_code_gets_sha256_automatically():
    r = R.make("code", "src", language="iecst", content="PROGRAM Main\nEND_PROGRAM")
    assert r["data"]["sha256"] and len(r["data"]["sha256"]) == 64
    # 同内容同哈希
    r2 = R.make("code", "src", language="iecst", content="PROGRAM Main\nEND_PROGRAM")
    assert r["data"]["sha256"] == r2["data"]["sha256"]


def test_code_sha256_can_be_overridden():
    r = R.make("code", "src", language="iecst", content="x", sha256="ab" * 32)
    assert r["data"]["sha256"] == "ab" * 32


# ------------------------------------------------------------- SVG 净化 ---
def test_svg_script_stripped():
    dirty = '<svg><script>alert(1)</script><rect width="10"/></svg>'
    r = R.make("diagram", "d", format="svg", content=dirty)
    assert "script" not in r["data"]["content"].lower()
    assert "<rect" in r["data"]["content"]


def test_svg_event_handlers_stripped():
    dirty = '<svg><rect onclick="alert(1)" onload="x()" width="10"/></svg>'
    r = R.make("diagram", "d", format="svg", content=dirty)
    assert "onclick" not in r["data"]["content"]
    assert "onload" not in r["data"]["content"]


def test_svg_javascript_href_stripped():
    dirty = '<svg><a xlink:href="javascript:alert(1)">x</a></svg>'
    r = R.make("diagram", "d", format="svg", content=dirty)
    assert "javascript:" not in r["data"]["content"]


def test_svg_foreignobject_stripped():
    dirty = "<svg><foreignObject><body><script>alert(1)</script></body></foreignObject></svg>"
    r = R.make("diagram", "d", format="svg", content=dirty)
    assert "foreignobject" not in r["data"]["content"].lower()


def test_mermaid_not_sanitized():
    """mermaid 由前端渲染器处理，服务端不改内容。"""
    src = "graph TD;A-->B;"
    r = R.make("diagram", "d", format="mermaid", content=src)
    assert r["data"]["content"] == src


def test_bad_diagram_format_rejected():
    with pytest.raises(R.ResultError) as e:
        R.make("diagram", "d", format="png", content="x")
    assert "format" in str(e.value)


# ----------------------------------------------------------- validate ------
def test_validate_rejects_half_baked():
    with pytest.raises(R.ResultError):
        R.validate({"type": "table", "data": {"columns": ["a"]}})
    with pytest.raises(R.ResultError):
        R.validate({"type": "nope", "data": {}})
    with pytest.raises(R.ResultError):
        R.validate("not an object")
    with pytest.raises(R.ResultError):
        R.validate({"type": "table", "data": "not an object"})


# ------------------------------------------------------------ 产物落盘 ----
def test_write_and_read_artifact(tmp_path):
    r = R.make("code", "src", language="iecst", content="PROGRAM Main\nEND_PROGRAM")
    meta = R.write_artifact(tmp_path, "s1", "run1", r)
    assert meta["type"] == "code" and meta["object_key"].startswith("out/sessions/s1/runs/run1/artifacts/")
    back = R.read_artifact(tmp_path, meta["object_key"])
    assert back["data"]["content"] == "PROGRAM Main\nEND_PROGRAM"


def test_artifacts_are_per_session(tmp_path):
    R.write_artifact(tmp_path, "s1", "run1", R.make("log", "a", lines=["x"]))
    R.write_artifact(tmp_path, "s2", "run1", R.make("log", "b", lines=["y"]))
    a = R.list_artifacts(tmp_path, "s1", "run1")
    b = R.list_artifacts(tmp_path, "s2", "run1")
    assert len(a) == 1 and a[0]["title"] == "a"
    assert len(b) == 1 and b[0]["title"] == "b"


def test_list_artifacts_empty(tmp_path):
    assert R.list_artifacts(tmp_path, "nope", "nope") == []


def test_read_artifact_rejects_traversal(tmp_path):
    R.write_artifact(tmp_path, "s1", "r1", R.make("log", "a", lines=["x"]))
    for bad in ("../../etc/passwd", "out/sessions/s1/../../secret.json", "/etc/passwd"):
        with pytest.raises(FileNotFoundError):
            R.read_artifact(tmp_path, bad)


def test_read_artifact_rejects_non_json(tmp_path):
    (tmp_path / "x.txt").write_text("hi", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        R.read_artifact(tmp_path, "x.txt")


def test_write_artifact_validates(tmp_path):
    with pytest.raises(R.ResultError):
        R.write_artifact(tmp_path, "s1", "r1", {"type": "table", "data": {"columns": ["a"]}})


# ------------------------------------------------------ PLC 产物构造 ------
def _spec():
    return {
        "state_var": "state",
        "scan_ms": 10,
        "points": [
            {"tag": "Start", "addr": "I0.0", "dir": "DI", "type": "BOOL", "cn": "启动"},
            {"tag": "Motor", "addr": "Q0.0", "dir": "DO", "type": "BOOL", "cn": "电机"},
        ],
    }


def test_plc_artifacts_shape():
    trace = [
        {"cycle": 1, "state": {"Start": 1, "Motor": 1, "state": 0}},
        {"cycle": 2, "state": {"Start": 0, "Motor": 1, "state": 0}},
    ]
    acc = {
        "run_id": "r1",
        "verdict": "undetermined",
        "verdict_cn": "未判定",
        "verdict_reason": ["rule_uncovered:安全门"],
        "rules_summary": {"rules_total": 1},
        "rules_declared": 1,
        "content_sha256": "ab" * 32,
        "acceptance_version": 2,
    }
    arts = R.plc_artifacts(
        task_id="q1",
        source="PROGRAM Main\nEND_PROGRAM",
        spec=_spec(),
        trace=trace,
        acceptance=acc,
        verdict="undetermined",
        reasons=["rule_uncovered:安全门"],
        rules=[{"name": "安全门", "state": "uncovered"}],
    )
    kinds = [a["type"] for a in arts]
    assert kinds == ["code", "table", "timeseries", "verdict", "acceptance"]
    for a in arts:
        R.validate(a)
    # timeseries 必须写明时间基
    ts = next(a for a in arts if a["type"] == "timeseries")
    assert ts["data"]["time_base"]["kind"] == "scan_cycle"
    assert ts["data"]["time_base"]["scan_ms"] == 10
    assert "墙钟" in ts["data"]["time_base"]["note"]
    # verdict 必须带规则明细，不能只有结论
    v = next(a for a in arts if a["type"] == "verdict")
    assert v["data"]["rules"] and v["data"]["reasons"]


def test_plc_artifacts_without_source_or_trace():
    """没源码、没轨迹时只产出结论与验收包，不产出空 code/timeseries。"""
    acc = {"run_id": "r1", "verdict": "undetermined"}
    arts = R.plc_artifacts(
        task_id="q1",
        source="",
        spec={"points": []},
        trace=None,
        acceptance=acc,
        verdict="undetermined",
        reasons=["no_source"],
        rules=[],
    )
    assert [a["type"] for a in arts] == ["verdict", "acceptance"]


def test_plc_artifacts_all_serializable():
    """产物要能进 JSON（前端按类型渲染，不能有不可序列化的东西）。"""
    arts = R.plc_artifacts(
        task_id="q1",
        source="x",
        spec=_spec(),
        trace=[{"cycle": 1, "state": {"Start": 1}}],
        acceptance={"run_id": "r1"},
        verdict="fail",
        reasons=[],
        rules=[],
    )
    json.dumps(arts, ensure_ascii=False)
