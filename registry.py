"""项目注册表：工业智能体初级不再写死"三道题"，而是扫描 projects/ 目录。

一个项目 = projects/<id>/
    main.st     ST 源码（必需）
    spec.json   点表 + 步序 + 联锁 + 用例（可选；没有就从 main.st 推断一份草案）
    task.md     题面（可选，阶段 B 给模型读）
    tests.json  批量用例（可选，阶段 C）

设计原则
- 注册表只做"找到 + 读写"，不做推断；推断在 points.spec_from_st。
- 任何新建项目都先落盘再返回，网页刷新后仍在。
- 推断出来的 spec 不写回磁盘，直到用户点「保存到项目」；这样例题不会被误覆盖。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

import points

HERE = Path(__file__).resolve().parent
PROJECTS_DIR = HERE / "projects"
ST_EXTS = {".st", ".txt", ".iec", ".stl"}

# 推断结果缓存：{id: spec}，只对"没有 spec.json 的项目"生效，保存后失效
_draft_cache: dict[str, dict] = {}


def _read(p: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return p.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return p.read_text(encoding="utf-8", errors="replace")


def _slug(name: str) -> str:
    """项目 id：英文/数字/下划线照用，中文保留（Windows 目录与 URL 都没问题），其它字符折成 _。"""
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "_", name, flags=re.U).strip("_")
    return (s or "proj")[:40]


def list_projects() -> list[dict]:
    """返回 [{id,title,builtin,inferred,files}]，按 id 排序。"""
    out = []
    if not PROJECTS_DIR.exists():
        return out
    for d in sorted(PROJECTS_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        if not (d / "main.st").exists():
            continue
        has_spec = (d / "spec.json").exists()
        spec = {}
        if has_spec:
            try:
                spec = json.loads(_read(d / "spec.json"))
            except json.JSONDecodeError:
                spec = {}
        else:
            # 推断项目：标题在 meta.json 里（点表草案在内存缓存）
            spec = dict(_draft_cache.get(d.name) or {})
            if (d / "meta.json").exists():
                try:
                    spec.update(json.loads(_read(d / "meta.json")))
                except json.JSONDecodeError:
                    pass
        out.append({
            "id": d.name,
            "title": spec.get("title") or d.name,
            "builtin": bool(spec.get("builtin", False)),
            "inferred": not has_spec,
            "files": sorted(p.name for p in d.iterdir() if p.is_file()),
        })
    return out


def load_spec(pid: str) -> dict:
    """取项目 spec；没有 spec.json 的返回推断草案（带 inferred=True，不落盘）。"""
    d = PROJECTS_DIR / pid
    if not (d / "main.st").exists():
        raise FileNotFoundError(f"没有项目 {pid}（缺少 projects/{pid}/main.st）")
    sp = d / "spec.json"
    if sp.exists():
        return json.loads(_read(sp))
    if pid not in _draft_cache:
        title = pid
        if (d / "meta.json").exists():
            try:
                title = json.loads(_read(d / "meta.json")).get("title") or pid
            except json.JSONDecodeError:
                pass
        draft = points.spec_from_st(pid, title, load_source(pid))
        if (d / "task.md").exists():
            draft["prompt"] = _read(d / "task.md").strip()
        _draft_cache[pid] = draft
    return _draft_cache[pid]


def load_source(pid: str) -> str:
    p = PROJECTS_DIR / pid / "main.st"
    if not p.exists():
        raise FileNotFoundError(f"没有项目 {pid} 的源码: {p}")
    return _read(p)


def save_spec(pid: str, spec: dict) -> dict:
    d = PROJECTS_DIR / pid
    d.mkdir(parents=True, exist_ok=True)
    spec = dict(spec)
    spec["id"] = pid
    spec["inferred"] = False  # 用户点了保存 = 整体已确认；单个点的 inferred 标记保留
    p = d / "spec.json"
    if p.exists():  # 覆盖前留一份，和 main.st.bak 一样可来回切
        old = p.read_text(encoding="utf-8")
        if old != json.dumps(spec, ensure_ascii=False, indent=2):
            (d / "spec.json.bak").write_text(old, encoding="utf-8")
    p.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    _draft_cache.pop(pid, None)
    return spec


def restore_spec(pid: str) -> dict:
    """应用错了：用 spec.json.bak 换回去（当前版进 .bak，可再切回来）。"""
    bak = PROJECTS_DIR / pid / "spec.json.bak"
    if not bak.exists():
        raise FileNotFoundError("没有 spec.json.bak")
    p = PROJECTS_DIR / pid / "spec.json"
    cur = p.read_text(encoding="utf-8") if p.exists() else ""
    old = json.loads(bak.read_text(encoding="utf-8"))
    p.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    bak.write_text(cur, encoding="utf-8")
    _draft_cache.pop(pid, None)
    return old


def save_source(pid: str, source: str) -> None:
    d = PROJECTS_DIR / pid
    d.mkdir(parents=True, exist_ok=True)
    (d / "main.st.bak").write_text(load_source(pid), encoding="utf-8")
    (d / "main.st").write_text(source, encoding="utf-8")
    # 代码变了，推断草案可能过期
    _draft_cache.pop(pid, None)


# ---- agent 候选版：agent.st 由 agent 写，人点「接受」才成为 main.st ----
def agent_source(pid: str) -> str | None:
    p = PROJECTS_DIR / pid / "agent.st"
    return _read(p) if p.exists() else None


def accept_agent_code(pid: str) -> dict:
    """接受候选版：main.st → main.st.bak，agent.st → main.st。"""
    cand = agent_source(pid)
    if cand is None:
        raise FileNotFoundError("没有候选版 agent.st")
    save_source(pid, cand)
    (PROJECTS_DIR / pid / "agent.st").unlink(missing_ok=True)
    return {"ok": True, "id": pid, "source": cand}


def rollback_agent_code(pid: str) -> dict:
    """回滚候选版：删 agent.st，恢复 main.st（若 main.st.bak 存在则不动，由人决定）。"""
    (PROJECTS_DIR / pid / "agent.st").unlink(missing_ok=True)
    return {"ok": True, "id": pid, "source": load_source(pid)}


def restore_backup(pid: str) -> dict:
    """接受之后后悔：用 main.st.bak 覆盖回去（再把当前版存进 .bak，可来回切）。"""
    bak = PROJECTS_DIR / pid / "main.st.bak"
    if not bak.exists():
        raise FileNotFoundError("没有 main.st.bak")
    cur = load_source(pid)
    old = _read(bak)
    (PROJECTS_DIR / pid / "main.st").write_text(old, encoding="utf-8")
    bak.write_text(cur, encoding="utf-8")
    _draft_cache.pop(pid, None)
    return {"ok": True, "id": pid, "source": old, "backup_now": cur}


def create_project(name: str | None = None, filename: str | None = None, content: str = "") -> dict:
    """拖拽导入：建 projects/<slug>/main.st，返回项目信息。"""
    base = Path(filename).stem if filename else (name or "proj")
    pid = _slug(base)
    if (PROJECTS_DIR / pid).exists():
        pid = f"{pid}_{time.strftime('%m%d%H%M%S')}"
    d = PROJECTS_DIR / pid
    d.mkdir(parents=True)
    (d / "main.st").write_text(content, encoding="utf-8")
    title = (name or "").strip() or base
    (d / "meta.json").write_text(json.dumps({"title": title, "imported": time.strftime("%Y-%m-%d %H:%M:%S"), "file": filename or ""}, ensure_ascii=False), encoding="utf-8")
    _draft_cache.pop(pid, None)
    spec = load_spec(pid)  # 生成草案并缓存
    return {"id": pid, "title": spec["title"], "inferred": bool(spec.get("inferred"))}


def delete_project(pid: str) -> bool:
    """只允许删非例题、且必须显式传 id。"""
    d = PROJECTS_DIR / pid
    if not d.exists():
        return False
    spec_path = d / "main.st"
    if spec_path.exists() and pid.startswith("q") and pid[1:].isdigit():
        raise PermissionError("例题不允许删除")
    for f in d.iterdir():
        if f.is_file():
            f.unlink()
    d.rmdir()
    _draft_cache.pop(pid, None)
    return True


def validate_st(source: str) -> dict:
    """拖进来的文件先做最低限度检查，避免把 Word/Python 当代码跑。
    规则：去掉注释和空行后，第一行必须是声明关键字（PROGRAM/FUNCTION_BLOCK/FUNCTION/TYPE/VAR_GLOBAL），
    且正文里有 VAR…END_VAR 和至少一个 END_PROGRAM/END_FUNCTION…。
    """
    s = source.strip()
    issues = []
    body = re.sub(r"\(\*.*?\*\)", "", s, flags=re.S)
    body = re.sub(r"//[^\n]*", "", body)
    first = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    if len(s) < 40:
        issues.append("文件太短，不像 ST 程序")
    if not re.match(r"(PROGRAM|FUNCTION_BLOCK|FUNCTION|TYPE|VAR_GLOBAL)\b", first, re.I):
        issues.append(f"第一行不是 PROGRAM/FUNCTION 声明（实际是“{first[:30]}”）")
    if not re.search(r"\bVAR\b", body, re.I) or not re.search(r"\bEND_VAR\b", body, re.I):
        issues.append("没找到 VAR … END_VAR 段")
    if not re.search(r"\bEND_(PROGRAM|FUNCTION|FUNCTION_BLOCK)\b", body, re.I):
        issues.append("没找到 END_PROGRAM / END_FUNCTION")
    return {"ok": not issues, "issues": issues}


# ---- 阶段 B：题面 task.md 与 AI 草案 spec.draft.json ----
def load_task_text(pid: str) -> str:
    p = PROJECTS_DIR / pid / "task.md"
    return _read(p) if p.exists() else ""


def save_task_text(pid: str, text: str) -> None:
    (PROJECTS_DIR / pid / "task.md").write_text(text.strip() + "\n", encoding="utf-8")
    _draft_cache.pop(pid, None)  # 题面变了，草案 prompt 也要跟着变


def load_draft(pid: str) -> dict | None:
    p = PROJECTS_DIR / pid / "spec.draft.json"
    if not p.exists():
        return None
    try:
        return json.loads(_read(p))
    except json.JSONDecodeError:
        return None


def save_draft(pid: str, draft: dict) -> None:
    (PROJECTS_DIR / pid / "spec.draft.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")


def clear_draft(pid: str) -> None:
    (PROJECTS_DIR / pid / "spec.draft.json").unlink(missing_ok=True)


# ---- 阶段 C：用例执行结果留档（tests.last.json，和 spec 分开放，不触发 spec 的备份） ----
def spec_hash(spec: dict) -> str:
    """点表/步序/联锁/安全规则/用例 的指纹：spec 改了，旧的用例结果就该标过期。"""
    key = {k: spec.get(k) for k in ("points", "steps", "interlocks", "safety", "tests", "state_var")}
    return hashlib.md5(json.dumps(key, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:10]


def save_test_results(pid: str, results: list[dict], coverage: dict, code_source: str = "project", spec: dict | None = None) -> dict:
    rec = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "code_source": code_source,
           "code_hash": hashlib.md5(load_source(pid).encode("utf-8")).hexdigest()[:10],
           "code_is_candidate": code_source == "agent",
           "spec_hash": spec_hash(spec) if spec else None,
           "results": results, "coverage": coverage}
    (PROJECTS_DIR / pid / "tests.last.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec


def load_test_results(pid: str) -> dict | None:
    p = PROJECTS_DIR / pid / "tests.last.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


if __name__ == "__main__":
    for p in list_projects():
        print(p["id"], "|", p["title"], "| builtin" if p["builtin"] else "", "| 推断" if p["inferred"] else "")
