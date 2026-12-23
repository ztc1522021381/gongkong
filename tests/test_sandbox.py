"""运行沙箱（webapp/sandbox.py）—— 不需要编译器。

单人自用也要沙箱：同一个人开两个标签页跑同一个项目会互相覆盖 agent.st。
"""

from __future__ import annotations

import time

import pytest

from webapp import sandbox as SB


@pytest.fixture(autouse=True)
def _tmp_root(tmp_path, monkeypatch):
    """每个用例独立的沙箱根与代码源。"""
    monkeypatch.setattr(SB, "SANDBOX_ROOT", tmp_path / "sandbox")
    monkeypatch.setattr(SB, "ROOT", tmp_path)
    src = tmp_path / "projects" / "q1"
    src.mkdir(parents=True)
    (src / "main.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
    (src / "spec.json").write_text('{"state_var": "state"}', encoding="utf-8")
    (src / "lib").mkdir()
    (src / "lib" / "app.c").write_text("int x;", encoding="utf-8")
    return src


# ------------------------------------------------------------ 创建 -------
def test_create_copies_sources(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert sb.path.is_dir()
    assert (sb.path / "main.st").read_text(encoding="utf-8") == "PROGRAM Main\nEND_PROGRAM\n"
    assert (sb.path / "spec.json").is_file()
    assert (sb.path / "lib" / "app.c").is_file()
    sb.destroy()


def test_sandbox_under_sandbox_root(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert sb.path.resolve().is_relative_to(SB.SANDBOX_ROOT.resolve())
    sb.destroy()


def test_source_not_modified(_tmp_root):
    before = (_tmp_root / "main.st").read_text(encoding="utf-8")
    sb = SB.Sandbox("r1", _tmp_root).create()
    (sb.path / "main.st").write_text("改了", encoding="utf-8")
    assert (_tmp_root / "main.st").read_text(encoding="utf-8") == before
    sb.destroy()


def test_missing_source_raises(tmp_path):
    with pytest.raises(SB.SandboxError):
        SB.Sandbox("r1", tmp_path / "nope").create()


def test_build_artifacts_not_copied(_tmp_root):
    """.pio / __pycache__ 不该复制（体积大、可再生）。"""
    (_tmp_root / "lib" / ".pio").mkdir()
    (_tmp_root / "lib" / ".pio" / "big.bin").write_bytes(b"x" * 1000)
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert not (sb.path / "lib" / ".pio").exists()
    sb.destroy()


# ------------------------------------------------------------ 隔离 -------
def test_two_sandboxes_do_not_share(_tmp_root):
    a = SB.Sandbox("ra", _tmp_root).create()
    b = SB.Sandbox("rb", _tmp_root).create()
    (a.path / "agent.st").write_text("A", encoding="utf-8")
    (b.path / "agent.st").write_text("B", encoding="utf-8")
    assert a.path != b.path
    assert a.read("agent.st") == "A"
    assert b.read("agent.st") == "B"
    a.destroy()
    b.destroy()


def test_same_run_id_still_gets_distinct_dirs(_tmp_root):
    """run_id 相同也必须拿到不同目录（mkdtemp 保证唯一）。"""
    a = SB.Sandbox("same", _tmp_root).create()
    b = SB.Sandbox("same", _tmp_root).create()
    assert a.path != b.path
    a.destroy()
    b.destroy()


# ------------------------------------------------------------ 越界 -------
def test_read_traversal_blocked(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    for bad in ("../../etc/passwd", "../x", "/etc/passwd", "..\\x", "a/../../b"):
        assert sb.read(bad) is None, bad
    sb.destroy()


def test_exists_traversal_blocked(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert not sb.exists("../../etc/passwd")
    assert not sb.exists("../x")
    sb.destroy()


def test_read_missing_returns_none(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert sb.read("no-such-file") is None
    sb.destroy()


# ------------------------------------------------------------ 归档 -------
def test_archive_moves_out_of_sandbox(_tmp_root, tmp_path):
    sb = SB.Sandbox("r1", _tmp_root).create()
    (sb.path / "agent.st").write_text("候选版", encoding="utf-8")
    arch_dir = tmp_path / "archive"
    dst = sb.archive("agent.st", arch_dir)
    assert dst is not None and dst.is_file()
    assert dst.read_text(encoding="utf-8") == "候选版"
    # 归档在沙箱外 —— 销毁后仍能读到
    assert not dst.resolve().is_relative_to(sb.path.resolve())
    sb.destroy()
    assert dst.is_file()


def test_archive_missing_returns_none(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert sb.archive("nope.st") is None
    sb.destroy()


def test_archive_traversal_rejected(_tmp_root):
    """越界检查必须在存在性检查之前 —— 否则不存在的越界路径会漏过去。"""
    sb = SB.Sandbox("r1", _tmp_root).create()
    # 不存在的越界路径也必须抛（不能靠 is_file 挡掉）
    for bad in ("../../etc/passwd", "../x", "/etc/passwd", "a/../../b"):
        with pytest.raises(SB.SandboxError):
            sb.archive(bad)
    sb.destroy()


def test_read_traversal_checked_before_existence(_tmp_root, tmp_path):
    """越界路径即使不存在也不能当普通缺失处理 —— 读不存在的正常路径返回 None，
    但越界必须同样返回 None（不泄露「这条路径在沙箱外」的信息）。"""
    sb = SB.Sandbox("r1", _tmp_root).create()
    # 沙箱外真的有个文件：读它必须返回 None（不能读到）
    outside = tmp_path / "secret.txt"
    outside.write_text("机密", encoding="utf-8")
    rel = "../" * 10 + str(outside).lstrip("/").replace("\\", "/")
    assert sb.read(rel) is None
    sb.destroy()


# ------------------------------------------------------------ 销毁 -------
def test_destroy_removes_everything(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    p = sb.path
    (sb.path / "sub").mkdir()
    (sb.path / "sub" / "x.txt").write_text("x", encoding="utf-8")
    assert sb.destroy() is True
    assert not p.exists()


def test_double_destroy_is_safe(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root).create()
    sb.destroy()
    assert sb.destroy() is False


def test_keep_true_does_not_delete(_tmp_root):
    sb = SB.Sandbox("r1", _tmp_root, keep=True).create()
    p = sb.path
    assert sb.destroy() is False
    assert p.exists()


def test_destroy_refuses_outside_sandbox_root(_tmp_root, tmp_path):
    """工作区被挪出沙箱根时绝不能删 —— 防止按拼出的路径乱删。"""
    sb = SB.Sandbox("r1", _tmp_root).create()
    outside = tmp_path / "not-sandbox"
    outside.mkdir()
    (outside / "precious.txt").write_text("别删我", encoding="utf-8")
    sb.path = outside
    with pytest.raises(SB.SandboxError):
        sb.destroy()
    assert (outside / "precious.txt").exists()


# ------------------------------------------------------ 上下文管理器 ------
def test_context_manager_destroys(_tmp_root):
    with SB.Sandbox("r1", _tmp_root) as sb:
        p = sb.path
        assert p.is_dir()
    assert not p.exists()


def test_context_manager_destroys_on_exception(_tmp_root):
    p = None
    with pytest.raises(RuntimeError):
        with SB.Sandbox("r1", _tmp_root) as sb:
            p = sb.path
            raise RuntimeError("故意抛")
    assert p is not None and not p.exists()


# ------------------------------------------------------------ 孤儿 -------
def test_cleanup_orphans_only_removes_old(_tmp_root):
    fresh = SB.Sandbox("fresh", _tmp_root).create()
    stale = SB.Sandbox("stale", _tmp_root).create()
    import os

    old = time.time() - 10 * 3600
    os.utime(stale.path, (old, old))
    r = SB.cleanup_orphans(max_age_s=6 * 3600)
    assert fresh.path.exists(), "新的工作区不能碰（可能正在跑）"
    assert not stale.path.exists(), "老的必须清掉"
    assert r["removed"] >= 1
    fresh.destroy()


def test_cleanup_orphans_empty_root(tmp_path, monkeypatch):
    monkeypatch.setattr(SB, "SANDBOX_ROOT", tmp_path / "nope")
    r = SB.cleanup_orphans()
    assert r["scanned"] == 0 and r["removed"] == 0


def test_list_active(_tmp_root):
    assert SB.list_active() == []
    sb = SB.Sandbox("r1", _tmp_root).create()
    lst = SB.list_active()
    assert len(lst) == 1 and "bytes" in lst[0] and "age_s" in lst[0]
    sb.destroy()
    assert SB.list_active() == []


# ------------------------------------------------- 源码复制清单完整性 -------
def test_source_files_include_runtime_state(_tmp_root):
    """阶段 1.1：spec.draft.json 仍在 SOURCE_FILES；旧候选版 agent.st 不再直接复制为 agent.st。"""
    assert "spec.draft.json" in SB.SOURCE_FILES
    assert "agent.st" not in SB.SOURCE_FILES
    assert "agent.prev.st.bak" not in SB.SOURCE_FILES


def test_runtime_state_is_copied(_tmp_root):
    """spec.draft.json 原样复制；旧 agent.st 复制为只读参考 agent.base.st（阶段 1.1）。"""
    for name in ("spec.draft.json", "agent.st"):
        (_tmp_root / name).write_text(f"{name} 的内容", encoding="utf-8")
    sb = SB.Sandbox("r1", _tmp_root).create()
    assert (sb.path / "spec.draft.json").is_file()
    assert sb.read("spec.draft.json") == "spec.draft.json 的内容"
    assert not (sb.path / "agent.st").exists()
    assert sb.read("agent.base.st") == "agent.st 的内容"
    sb.destroy()


def test_source_files_include_source_code(_tmp_root):
    """源码与点表必须在清单里（基本盘）。"""
    for name in ("main.st", "spec.json"):
        assert name in SB.SOURCE_FILES


# ------------------------------------------------------------ 自检 -------
def test_self_check_passes():
    r = SB.self_check()
    assert r["ok"], r
    for k in (
        "created",
        "under_sandbox_root",
        "main_copied",
        "spec_copied",
        "lib_copied",
        "source_untouched",
        "isolated",
        "traversal_blocked",
        "exists_traversal_blocked",
        "archived",
        "archive_outside_sandbox",
        "archive_missing_is_none",
        "destroyed",
        "double_destroy_safe",
        "ctx_entered",
        "ctx_destroyed",
        "ctx_destroys_on_exception",
        "keep_survives",
        "escape_blocked",
        "orphan_keeps_fresh",
        "orphan_removes_stale",
        "orphan_removed_count",
        "cleaned",
    ):
        assert r[k] is True, f"{k} = {r.get(k)}"


def test_self_check_leaves_no_residue(tmp_path, monkeypatch):
    monkeypatch.setattr(SB, "SANDBOX_ROOT", tmp_path / "sandbox")
    monkeypatch.setattr(SB, "ROOT", tmp_path)
    SB.self_check()
    if SB.SANDBOX_ROOT.is_dir():
        leftovers = [d.name for d in SB.SANDBOX_ROOT.iterdir() if d.name.startswith(("check-", "fresh-", "stale-"))]
        assert not leftovers, f"自检留下残留：{leftovers}"
