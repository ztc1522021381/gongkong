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
import shutil
import time
from pathlib import Path

import points
from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
PROJECTS_DIR = gk_paths.projects_dir()
ST_EXTS = {".st", ".txt", ".iec", ".stl"}


class SpecRuleError(ValueError):
    """规格里的规则不合法（结构化字段缺失/非法），保存被拒绝。"""


# 项目 id 白名单：只允许字母/数字/下划线/中文，1–40 个字符；不允许点、斜杠、空格，
# 也不允许以 . 或 _ 开头（这类目录 list_projects 本来就不展示）。
PROJECT_ID_RE = re.compile(r"^[\w\u4e00-\u9fff]{1,40}$", re.U)


def project_dir(pid: str) -> Path:
    """把项目 id 解析成绝对路径，越界一律拒绝。

    这是所有项目读写接口的唯一入口：id 里带 .. / 斜杠 / 盘符都会在这里被拦掉，
    不再依赖每个调用方自觉。非法 id 抛 ValueError（接口层转 400）。
    """
    if not isinstance(pid, str) or not pid or pid[0] in "._" or not PROJECT_ID_RE.match(pid):
        raise ValueError(f"非法项目名：{pid!r}（只允许字母/数字/下划线/中文，1–40 个字符）")
    root = PROJECTS_DIR.resolve()
    d = (root / pid).resolve()
    if d.parent != root:
        raise ValueError(f"非法项目名：{pid!r}（解析后不在 projects/ 内）")
    return d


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
        out.append(
            {
                "id": d.name,
                "title": spec.get("title") or d.name,
                "builtin": bool(spec.get("builtin", False)),
                "inferred": not has_spec,
                "files": sorted(p.name for p in d.iterdir() if p.is_file()),
            }
        )
    return out


def load_spec(pid: str) -> dict:
    """取项目 spec；没有 spec.json 的返回推断草案（带 inferred=True，不落盘）。"""
    d = project_dir(pid)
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
    p = project_dir(pid) / "main.st"
    if not p.exists():
        raise FileNotFoundError(f"没有项目 {pid} 的源码: {p}")
    return _read(p)


def save_spec(pid: str, spec: dict) -> dict:
    """保存 spec。结构化规则非法时拒绝落盘（改进方案 5.4）。

    - errors 里有东西 → 抛 SpecRuleError（接口层转 400）
    - 只有 warnings → 落盘并把 warnings 挂在返回值上，界面提示迁移
    """
    import verdict

    d = project_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    spec = dict(spec)
    spec["id"] = pid
    spec["inferred"] = False  # 用户点了保存 = 整体已确认；单个点的 inferred 标记保留
    errors, warnings = verdict.validate_spec_rules(spec)
    if errors:
        raise SpecRuleError("规格里的规则不能保存：\n" + "\n".join("- " + e for e in errors))
    # 旧散文口径的规则：把推导出来的结构化字段一起写回，判定只读结构化字段
    spec = _backfill_structured(spec)
    p = d / "spec.json"
    if p.exists():  # 覆盖前留一份，和 main.st.bak 一样可来回切
        old = p.read_text(encoding="utf-8")
        if old != json.dumps(spec, ensure_ascii=False, indent=2):
            (d / "spec.json.bak").write_text(old, encoding="utf-8")
    p.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    _draft_cache.pop(pid, None)
    if warnings:
        spec["_warnings"] = warnings
    return spec


def _backfill_structured(spec: dict) -> dict:
    """把仍可解析的旧 rule 文本补成结构化字段，并回写只读的 rule 渲染。"""
    import verdict

    out = dict(spec)
    for key, kind in (("interlocks", "interlock"), ("safety", "safety")):
        rules = []
        for r in out.get(key) or []:
            if not isinstance(r, dict):
                rules.append(r)
                continue
            r = dict(r)
            r.setdefault("kind", kind)
            if not r.get("trigger"):
                st = verdict.legacy_to_structured(r)
                if st:
                    for k in ("scope", "trigger", "expect", "action_hint", "severity"):
                        r[k] = st[k]
                    r["legacy_derived"] = True
            else:
                r["rule"] = verdict.render_rule(r)
            rules.append(r)
        if key in out:
            out[key] = rules
    return out


def check_rules(pid: str, spec: dict) -> dict:
    """保存前预检，不落盘。返回 {"errors": [...], "warnings": [...]}。"""
    import verdict

    return dict(zip(("errors", "warnings"), verdict.validate_spec_rules(spec), strict=False))


def restore_spec(pid: str) -> dict:
    """应用错了：用 spec.json.bak 换回去（当前版进 .bak，可再切回来）。"""
    d = project_dir(pid)
    bak = d / "spec.json.bak"
    if not bak.exists():
        raise FileNotFoundError("没有 spec.json.bak")
    p = d / "spec.json"
    cur = p.read_text(encoding="utf-8") if p.exists() else ""
    old = json.loads(bak.read_text(encoding="utf-8"))
    p.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
    bak.write_text(cur, encoding="utf-8")
    _draft_cache.pop(pid, None)
    return old


def save_source(pid: str, source: str) -> None:
    d = project_dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "main.st.bak").write_text(load_source(pid), encoding="utf-8")
    (d / "main.st").write_text(source, encoding="utf-8")
    # 代码变了，推断草案可能过期
    _draft_cache.pop(pid, None)


# ---- agent 候选版：agent.st 由 agent 写，人点「接受」才成为 main.st ----
def agent_source(pid: str) -> str | None:
    p = project_dir(pid) / "agent.st"
    return _read(p) if p.exists() else None


def verify_acceptance_gate(
    pid: str,
    cand: str,
    pkg: dict | None,
    *,
    tenant_id: str | None = None,
) -> None:
    """公共验收闸门（供接受候选版与正式导出共用，P0-1 / A2）。"""
    _verify_acceptance_gate(pid, cand, pkg, tenant_id=tenant_id)


def _verify_acceptance_gate(
    pid: str,
    cand: str,
    pkg: dict | None,
    *,
    tenant_id: str | None = None,
) -> None:
    """校验接受候选版的验收包：必须真实落盘、结论 pass、项目一致、整包哈希与代码哈希匹配。"""
    import verdict

    if not isinstance(pkg, dict):
        raise PermissionError(
            "候选版未验收：最近一次验收结论是「无验收记录」，不接受。"
            "接受只会把 agent.st 写入 main.st，不会把未判定改成通过。"
        )
    v = pkg.get("verdict")
    if v != verdict.PASS:
        raise PermissionError(
            "候选版未验收：最近一次验收结论是「"
            + verdict.VERDICT_CN.get(v, "无验收记录")
            + "」，不接受。接受只会把 agent.st 写入 main.st，不会把未判定改成通过。"
        )
    if pkg.get("project_id") != pid:
        raise PermissionError(f"验收包项目不匹配：期望 {pid!r}，实际 {pkg.get('project_id')!r}，拒绝接受。")
    run_id = pkg.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", run_id):
        raise PermissionError("验收包缺少合法 run_id，拒绝接受。")
    want_sha = pkg.get("content_sha256")
    if not isinstance(want_sha, str) or len(want_sha) != 64:
        raise PermissionError("验收包缺少整包哈希 content_sha256（拒绝未经校验或伪造的 gate）。")
    body = {k: val for k, val in pkg.items() if k != "content_sha256" and not str(k).startswith("_")}
    calc_sha = verdict.sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str))
    if want_sha != calc_sha:
        raise PermissionError("验收包整包哈希校验失败，可能已被篡改，拒绝接受。")
    code_sha = (pkg.get("artifacts") or {}).get("code_sha256")
    cand_sha = verdict.sha256_text(cand)
    if not code_sha or code_sha != cand_sha:
        raise PermissionError("候选版与验收包不是同一份代码（code_sha256 不匹配），拒绝接受。")
    # 阶段 1.3：若验收包记录了 spec_sha256，则必须与当前规范化规格全文哈希一致
    pkg_spec_sha = (pkg.get("artifacts") or {}).get("spec_sha256")
    if pkg_spec_sha:
        from webapp import evidence as _evidence

        try:
            cur_spec = load_spec(pid)
            cur_spec_sha = verdict.sha256_text(_evidence.canonical_spec_text(cur_spec))
        except Exception as e:  # noqa: BLE001
            raise PermissionError(f"无法读取当前规格校验 spec_sha256：{e}") from e
        if pkg_spec_sha != cur_spec_sha:
            raise PermissionError(
                f"规格已变更（spec_sha256 不匹配：验收包={str(pkg_spec_sha)[:16]}…，当前={cur_spec_sha[:16]}…），拒绝接受。"
            )

    # 必须在服务端落盘目录找到同一份验收包（严格限定当前租户，禁止跨租户扫目录）
    disk_roots = [HERE]
    try:
        from webapp import store as _store

        if Path(_store.ROOT) not in disk_roots:
            disk_roots.append(Path(_store.ROOT))
    except ImportError:
        pass
    found_disk: Path | None = None
    tid = (tenant_id or "default").strip() or "default"
    for root in disk_roots:
        cands = [
            Path(root) / "out" / "tenants" / tid / "acceptance" / run_id / "acceptance.json",
            Path(root) / "out" / "tenants" / tid / "runs" / run_id / "acceptance.json",
            Path(root) / "out" / "runs" / run_id / "acceptance.json",
        ]
        for cand_p in cands:
            if cand_p.is_file():
                found_disk = cand_p
                break
        if found_disk is not None:
            break
    if found_disk is None:
        raise PermissionError(f"验收包 {run_id} 未在服务端落盘（拒绝未经 store 校验的 gate）。")
    try:
        disk_pkg = json.loads(found_disk.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise PermissionError(f"服务端验收包不可读：{e}") from e
    if disk_pkg.get("content_sha256") != want_sha or disk_pkg.get("verdict") != verdict.PASS:
        raise PermissionError("调用方传入的验收包与服务端落盘记录不一致，拒绝接受。")


def accept_agent_code(
    pid: str,
    *,
    force: bool = False,
    gate: dict | None = None,
    tenant_id: str | None = None,
) -> dict:
    """接受候选版：main.st → main.st.bak，agent.st → main.st。

    闸门（改进方案 4.3）：最近一次 acceptance.verdict ≠ pass 时默认拒绝；
    force=True 需要调用方已在界面上做过二次确认，并且必须写审计。
    gate 是调用方传进来的「最近一次验收包」；不传就自己去 out/runs 找。
    即使调用方传入 gate，也必须校验整包哈希、代码哈希与服务端落盘记录一致。
    """
    import verdict
    from io_util import path_lock

    proj_dir = project_dir(pid)
    with path_lock(proj_dir / "agent.st"):
        cand = agent_source(pid)
        if cand is None:
            raise FileNotFoundError("没有候选版 agent.st")
        pkg = gate if gate is not None else verdict.latest_acceptance(HERE, pid)
        v = (pkg or {}).get("verdict")
        if not force:
            _verify_acceptance_gate(pid, cand, pkg, tenant_id=tenant_id)
        save_source(pid, cand)
        (proj_dir / "agent.st").unlink(missing_ok=True)
        _append_accept_audit(pid, pkg, force)
    return {"ok": True, "id": pid, "source": cand, "accepted_verdict": v, "forced": bool(force)}


def _append_accept_audit(pid: str, pkg: dict | None, forced: bool, *, reason: str = "") -> None:
    """接受候选版一律留痕（只追加，带 SHA-256 哈希链，path_lock 串行化防并发断链，阶段 1.3）。"""
    import hashlib
    import verdict
    from io_util import path_lock

    d = HERE / "out"
    d.mkdir(parents=True, exist_ok=True)
    log_path = d / "accept.jsonl"
    with path_lock(log_path):
        prev_hash = ""
        if log_path.exists():
            try:
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                for ln in reversed(lines):
                    ln = ln.strip()
                    if not ln:
                        continue
                    obj = json.loads(ln)
                    if isinstance(obj, dict) and obj.get("row_hash"):
                        prev_hash = str(obj["row_hash"])
                    break
            except (OSError, json.JSONDecodeError):
                prev_hash = ""
        row = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "event": "accept_candidate",
            "project": pid,
            "forced": bool(forced),
            "run_id": (pkg or {}).get("run_id"),
            "verdict": (pkg or {}).get("verdict"),
            "verdict_reason": (pkg or {}).get("verdict_reason"),
            "acceptance_version": (pkg or {}).get("acceptance_version") or verdict.ACCEPTANCE_VERSION,
            "prev_hash": prev_hash,
        }
        if reason:
            row["reason"] = str(reason)[:500]
        canon = json.dumps(row, ensure_ascii=False, sort_keys=True)
        row["row_hash"] = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def rollback_agent_code(pid: str) -> dict:
    """回滚候选版：删 agent.st，恢复 main.st（若 main.st.bak 存在则不动，由人决定）。"""
    (project_dir(pid) / "agent.st").unlink(missing_ok=True)
    return {"ok": True, "id": pid, "source": load_source(pid)}


def restore_backup(pid: str) -> dict:
    """接受之后后悔：用 main.st.bak 覆盖回去（再把当前版存进 .bak，可来回切）。"""
    d = project_dir(pid)
    bak = d / "main.st.bak"
    if not bak.exists():
        raise FileNotFoundError("没有 main.st.bak")
    cur = load_source(pid)
    old = _read(bak)
    (d / "main.st").write_text(old, encoding="utf-8")
    bak.write_text(cur, encoding="utf-8")
    _draft_cache.pop(pid, None)
    return {"ok": True, "id": pid, "source": old, "backup_now": cur}


def create_project(name: str | None = None, filename: str | None = None, content: str = "") -> dict:
    """拖拽导入：建 projects/<slug>/main.st，返回项目信息。"""
    base = Path(filename).stem if filename else (name or "proj")
    pid = _slug(base)
    if project_dir(pid).exists():
        pid = f"{pid[:31]}_{time.strftime('%m%d%H%M%S')}"  # 截断后再加时间戳，保证仍在 40 字符白名单内
    d = project_dir(pid)
    d.mkdir(parents=True)
    (d / "main.st").write_text(content, encoding="utf-8")
    title = (name or "").strip() or base
    (d / "meta.json").write_text(
        json.dumps(
            {"title": title, "imported": time.strftime("%Y-%m-%d %H:%M:%S"), "file": filename or ""}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    _draft_cache.pop(pid, None)
    spec = load_spec(pid)  # 生成草案并缓存
    return {"id": pid, "title": spec["title"], "inferred": bool(spec.get("inferred"))}


def delete_project(pid: str) -> bool:
    """删一个项目目录。例题（spec.json 里 builtin=true）一律拒绝。

    项目名先过 project_dir() 白名单：.. / q1/ / 绝对路径都会在这里被拦掉，
    不会再出现"删到仓库根目录那一层"或"绕过例题保护"的情况。
    例题保护读 spec 里的 builtin，和保存代码的接口是同一个口径。
    """
    d = project_dir(pid)
    if not d.is_dir():
        return False
    sp = d / "spec.json"
    if sp.exists():
        try:
            spec = json.loads(_read(sp))
        except json.JSONDecodeError as e:
            raise PermissionError(f"spec.json 解析失败，拒绝删除（请先修好或手工删）：{e}") from e
        if isinstance(spec, dict) and spec.get("builtin"):
            raise PermissionError("例题不允许删除")
    shutil.rmtree(d)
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
    p = project_dir(pid) / "task.md"
    return _read(p) if p.exists() else ""


def save_task_text(pid: str, text: str) -> None:
    (project_dir(pid) / "task.md").write_text(text.strip() + "\n", encoding="utf-8")
    _draft_cache.pop(pid, None)  # 题面变了，草案 prompt 也要跟着变


def load_draft(pid: str) -> dict | None:
    p = project_dir(pid) / "spec.draft.json"
    if not p.exists():
        return None
    try:
        return json.loads(_read(p))
    except json.JSONDecodeError:
        return None


def save_draft(pid: str, draft: dict) -> None:
    (project_dir(pid) / "spec.draft.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")


def clear_draft(pid: str) -> None:
    (project_dir(pid) / "spec.draft.json").unlink(missing_ok=True)


# ---- 阶段 C：用例执行结果留档（tests.last.json，和 spec 分开放，不触发 spec 的备份） ----
def spec_hash(spec: dict) -> str:
    """点表/步序/联锁/安全规则/用例 的指纹：spec 改了，旧的用例结果就该标过期。"""
    key = {k: spec.get(k) for k in ("points", "steps", "interlocks", "safety", "tests", "state_var")}
    return hashlib.md5(
        json.dumps(key, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()[:10]


def save_test_results(
    pid: str,
    results: list[dict],
    coverage: dict,
    code_source: str = "project",
    spec: dict | None = None,
    *,
    code_text: str | None = None,
) -> dict:
    # 阶段 6.10：记录实际被测代码的哈希，不再把候选版结果记成正式版 main.st 的哈希
    if code_text is not None:
        actual_src = code_text
    elif code_source == "agent":
        actual_src = agent_source(pid) or load_source(pid)
    else:
        actual_src = load_source(pid)
    rec = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "code_source": code_source,
        "code_hash": hashlib.md5(actual_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:10],
        "code_is_candidate": code_source == "agent",
        "spec_hash": spec_hash(spec) if spec else None,
        "results": results,
        "coverage": coverage,
    }
    (project_dir(pid) / "tests.last.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    return rec


def load_test_results(pid: str) -> dict | None:
    p = project_dir(pid) / "tests.last.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


if __name__ == "__main__":
    for p in list_projects():
        print(p["id"], "|", p["title"], "| builtin" if p["builtin"] else "", "| 推断" if p["inferred"] else "")
