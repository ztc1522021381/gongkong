"""工具层治理：路径越界、候选版只落项目内、周期数上限、点表读失败要报错、审计落盘。

不需要 plc.exe：plc_exe 传一个假路径，被测的分支都在碰编译器之前就返回。
"""
import json

import pytest

from tools import MAX_SIM_CYCLES, SpecError, build_toolbox


@pytest.fixture()
def box(tmp_path):
    return build_toolbox(tmp_path, None, plc_exe=tmp_path / "plc.exe")


def test_read_file_traversal_rejected(box):
    r = box.call("read_file", {"name": "../../evil.st"})
    assert not r.ok and "拒绝" in r.content


def test_save_file_stays_inside_project(box, tmp_path):
    r = box.call("save_file", {"name": "../../evil.st", "source": "PROGRAM Main\nEND_PROGRAM\n"})
    assert r.ok and r.data["candidate"] is True
    assert (tmp_path / "agent.st").exists()
    assert not (tmp_path.parent / "evil.st").exists()


@pytest.mark.parametrize("bad", [0, -1, MAX_SIM_CYCLES + 1, 10 ** 9])
def test_cycles_out_of_range_rejected(box, bad):
    r = box.call("simulate_st", {"source": "PROGRAM Main\nEND_PROGRAM\n", "cycles": bad})
    assert not r.ok and "cycles" in r.content


def test_cycles_not_integer_rejected(box):
    r = box.call("simulate_st", {"source": "PROGRAM Main\nEND_PROGRAM\n", "cycles": "abc"})
    assert not r.ok and "整数" in r.content


def test_resolve_spec_none(box):
    spec, src = box.resolve_spec()
    assert spec is None and src == "none"


def test_resolve_spec_broken_raises(box, tmp_path):
    (tmp_path / "spec.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(SpecError):
        box.resolve_spec()


def test_resolve_spec_ok(box, tmp_path):
    (tmp_path / "spec.json").write_text(json.dumps({"points": []}), encoding="utf-8")
    spec, src = box.resolve_spec()
    assert src == "spec.json" and spec == {"points": []}


def test_unknown_tool(box):
    r = box.call("shell", {})
    assert not r.ok and "未知工具" in r.content


def test_dump_audit_writes_once(box, tmp_path):
    box.call("read_file", {"name": "nope.st"})
    out = tmp_path / "audit.jsonl"
    assert box.dump_audit(out) == 1
    assert out.exists()
    assert box.dump_audit(out) == 0  # 已经落盘的不重复写
