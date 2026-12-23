"""阶段 B：题面 → spec 草案（点表 / 步序 / 联锁 / 演示表 / 用例），再由人逐项确认。

为什么不让写代码的 agent 顺手做这件事：
  写代码的 agent 目标是"让仿真过"，它倾向于把点表写成对自己有利的形状；
  这里单独一次结构化调用，输入只有题面 + ST 的变量清单，输出必须能被后端校验。

输出不是最终真相：每一项都带 source=llm，界面逐项勾选后才写进 spec.json。

校验结果分级（_issues 里每项 {level, text}）：
  error 红字 = 这一项不能用（变量不在 ST / 规则写法不对 / 双条件），对应行默认不勾、后端拒绝应用
  warn  黄字 = 能用但有疑问（步序号对不上、演示表触发不到、alarm 被清掉）
  note  灰字 = 模型自己的备注
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import llm
import points
from gk.kernel import paths as gk_paths

HERE = gk_paths.repo_root()
TEST_DIR = gk_paths.out_dir() / "tests"

RULE_DOC = """联锁规则用这种固定写法（单条件，不要写 AND/OR/且）：
  "DoorLocked=0 → 下一周期 DrumFwd=0、DrumRev=0"
  "BedTemp>530 持续 10s → 下一周期 ESD_Trip=1、FeedValve=0"
  可选 when 字段：缺省=任何状态；"state=6"=只在第 6 步；"state 1-3"=第 1 到 3 步。
  条件左侧必须是 ST 里真实存在的变量名，右侧是数值；箭头右侧只写 TAG=0 或 TAG=1。
  题面要求的联锁若需要两个条件同时成立（AND），只写其中一个最关键的，并把另一个写进 issues。"""

SCHEMA_DOC = """只输出一个 JSON 对象，不要解释、不要 markdown 代码块。结构：
{
  "title": "题目标题（≤20字）",
  "points": [{"tag": "必须与 ST 变量名完全一致", "dir": "DI|DO|AI", "type": "BOOL|REAL",
              "addr": "I0.0 / Q0.0 / AIW0", "cn": "中文名", "unit": "", "min": 0, "max": 100,
              "normal": 0, "signal": "process|alarm", "alarm": "仅 alarm 类信号填告警文字，process 类留空串"}],
  "state_var": "state",
  "fault_vars": {"Fault": "故障说明"},
  "steps": [{"n": 0, "name": "待机", "act": "本步动作", "cond": "跳转条件"}],
  "interlocks": [{"name": "门开停滚筒", "rule": "DoorLocked=0 → 下一周期 DrumFwd=0、DrumRev=0",
                  "when": "any 或 state=6 或 state 1-3", "action": "现场处置"}],
  "demo": {"cycles": 300, "injections": {"1": {"DoorLocked": 1}, "3": {"StartBtn": 1}, "6": {"StartBtn": 0}}},
  "tests": [{"name": "用例名", "targets": ["针对的联锁名"], "injections": {"3": {"StartBtn": 1}}, "cycles": 200,
             "expect": {"10": {"InletValve": 1}}}],
  "safety": [{"name": "进水阀与排水阀互斥", "rule": "FillValve=1 AND DrainValve=1", "action": "立即排查"},
             {"name": "待机时不允许排水", "rule": "DrainValve=1 when state=0", "action": "立即排查"}],
  "issues": ["需确认：题面里某信号语义矛盾 / 题面提到但 ST 里没有的变量 / 被降级的双条件联锁 / 其他拿不准的点"]
}
说明：
- safety 是安全规则，和联锁不同：不要求程序"响应"，而是扫描整个运行过程，出现一次就算违规。写法只有两种：
  "A=1 AND B=1"（这些输出不允许同时为该值）或 "A=1 when state=N"（第 N 步不允许 A=1；when 可省）。只写题面明确要求的安全约束（互斥、禁止组合），不要把普通联锁搬进来。
- points 只列 I/O 点，不要把 state/计时器等内部变量列进来；ST 里已有但题面没提的 DI/DO 也要列上（它们是现成的点）。
- signal：按钮、到位开关、液位/限位/温度这类正常工艺信号 = process，alarm 必须为空串；只有故障类（Fault/Overload/EStop/超温…）才 signal=alarm 并填 alarm 文字。
- 题面提到的变量如果 ST 里没有（比如 Fault），不要编进点表和联锁，写进 issues。
- steps 的 n 与 ST 里 CASE 的标签一致；如果题面描述的步序和代码标签对不上，按题面写，并在 issues 里说明。
- demo.injections 要能让流程从头走到尾（启动按钮给脉冲，到位信号按时间给）。键是周期号(字符串)，值是 {tag: 值}；注入的值会一直保持到该变量再次被注入。有"持续 Ns"的联锁时，演示表周期数必须 ≥ N×100 + 20。
- tests 写 3-6 条，每条都要有判别力：先让目标输出处于"错误会显现"的状态（例如先让 FillValve=1），再注入触发条件，expect 写触发后的下一周期输出（例如 c20 FillValve=0）。每条联锁至少 1 条，targets 填它针对的联锁名；执行前会校验触发条件是否真的成立，没成立算"场景未建立"。再加 1 条正常流程。只引用 ST 里存在的变量。
- 不确定的项不要编：放进去但在 issues 里写"需确认：…"。"""

SYSTEM = "你是 IEC 61131-3 顺控程序的点表工程师。你只做一件事：把题面整理成结构化点表/步序/联锁/用例 JSON，严格遵守给定格式。"

PROCESS_RE = re.compile(
    r"Btn|Button|Start|Stop|Reset|Level|Limit|Switch|Sensor|High|Low|Ready|Done|Pos|Open|Close|Run|Enable", re.I
)
ALARM_RE = re.compile(r"Fault|Over|EStop|Emergency|Trip|Alarm|Err|Leak|Break|Protect|Safe", re.I)


def _vars(source: str) -> list[tuple[str, str, str]]:
    stvars = points.parse_st_vars(source)
    return [(n, v["type"], v["section"]) for n, v in stvars.items()]


def build_messages(task_text: str, source: str, current: dict) -> list[dict]:
    vars_lines = "\n".join(f"  {n} : {t}   ({sec})" for n, t, sec in _vars(source))
    cur = {
        "points": [{k: p.get(k) for k in ("tag", "dir", "addr", "cn", "type")} for p in current.get("points", [])],
        "steps": [{k: s.get(k) for k in ("n", "name", "act", "cond")} for s in current.get("steps", [])],
        "interlocks": [r.get("rule") for r in current.get("interlocks", [])],
    }
    user = f"""## 题面
{task_text.strip()}

## ST 变量清单（名字 : 类型 (段)）
{vars_lines}

## 当前从代码推断的点表草案（仅供参考，可能有错）
{json.dumps(cur, ensure_ascii=False)}

{RULE_DOC}

{SCHEMA_DOC}"""
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]


def _extract_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    m = re.search(r"\{.*\}", t, re.S)
    if not m:
        raise ValueError("模型没有返回 JSON")
    return json.loads(m.group(0))


def _iss(level: str, text: str, section: str | None = None, refs: list | None = None) -> dict:
    return {"level": level, "text": text, "section": section, "refs": refs or []}


RULE_RE = re.compile(r"([A-Za-z_]\w*)\s*(=|<>|>|<|>=|<=)\s*([\d.]+)\s*(?:持续\s*(\d+)s?)?\s*→")


def parse_rule(rule: str):
    """返回 (cond_var, op, val, hold_s, [(exp_var, exp_val)...])；格式不对返回 None。"""
    m = RULE_RE.search(rule or "")
    if not m:
        return None
    right = (rule or "").split("→", 1)[1] if "→" in rule else ""
    exps = [(v, int(x)) for v, x in re.findall(r"([A-Za-z_]\w*)\s*=\s*([01])\b", right)]
    return m.group(1), m.group(2), float(m.group(3)), (int(m.group(4)) if m.group(4) else 0), exps


def hold_cycles(hold_s: int, scan_ms: int) -> int:
    return int(hold_s * 1000 / max(1, scan_ms)) + 20


def validate(draft: dict, source: str) -> list[dict]:
    """后端能校验的都校验。错误项标到对应行（_invalid），应用时后端会拒绝；不静默修改。"""
    issues: list[dict] = []
    stvars = points.parse_st_vars(source)
    scan_ms = int(draft.get("scan_ms") or 10)

    # ---- 点表 ----
    tags = set()
    kept = []
    for p in draft.get("points", []):
        t = p.get("tag")
        if t not in stvars:
            issues.append(_iss("error", f"点表里的 {t} 不在 ST 变量里，已剔除", "points", [t]))
            continue
        tags.add(t)
        ty = stvars[t]["type"].upper()
        if ty in ("REAL", "LREAL") and p.get("dir") != "AI":
            issues.append(_iss("warn", f"{t} 是 REAL，已改为 AI", "points", [t]))
            p["dir"] = "AI"
            p["type"] = "REAL"
        if ty not in ("REAL", "LREAL") and p.get("dir") == "AI":
            p["dir"] = (
                "DI"
                if re.search(
                    r"Btn|Start|Stop|Level|Door|Sensor|Limit|Switch|High|Low|Fault|Ready|Done|Lock|Safe|EStop", t, re.I
                )
                else "DO"
            )
            p["type"] = "BOOL"
            issues.append(_iss("warn", f"{t} 不是 REAL，不能作 AI，已改为 {p['dir']}", "points", [t]))
        # 正常工艺信号不该带 alarm：带了就会在每次到位时往故障台账写一条
        if p.get("alarm") and ty not in ("REAL", "LREAL"):
            if p.get("signal") != "alarm" or (PROCESS_RE.search(t) and not ALARM_RE.search(t)):
                p["signal"] = "process"
                old = p["alarm"]
                p["alarm"] = ""
                issues.append(
                    _iss(
                        "warn",
                        f"{t}（{p.get('cn', t)}）是正常工艺信号，草案却给它填了告警「{old}」；已清掉，否则每次到位都会记成故障",
                        "points",
                        [t],
                    )
                )
        p.setdefault("signal", "alarm" if p.get("alarm") else "process")
        kept.append(p)
    draft["points"] = kept
    missing = [
        n
        for n, v in stvars.items()
        if v["type"].upper() in ("BOOL", "REAL", "LREAL")
        and n not in tags
        and n != draft.get("state_var")
        and not re.search(r"^(t[A-Z_]|Prev|Prev_|state|Fault$)", n)
    ]
    if missing:
        issues.append(
            _iss(
                "note",
                "ST 里有但草案没列的变量：" + "、".join(missing) + "（可能是内部变量，请确认）",
                "points",
                missing,
            )
        )

    # ---- 联锁 ----
    unknown_vars: dict[str, list[str]] = {}
    for i, r in enumerate(draft.get("interlocks", [])):
        r["_key"] = f"add:{i}"
        name = r.get("name") or f"联锁{i + 1}"
        rule = r.get("rule", "")
        parsed = parse_rule(rule)
        cond_part = rule.split("→", 1)[0] if "→" in rule else rule
        if parsed is None:
            r["_invalid"] = "规则写法不对"
            issues.append(_iss("error", f"联锁「{name}」规则格式不对：{rule}", "interlocks", [r["_key"]]))
            continue
        if re.search(r"\bAND\b|\bOR\b|&&|\|\||且|并且|同时", cond_part):
            r["_invalid"] = "双条件"
            issues.append(
                _iss(
                    "error",
                    f"联锁「{name}」写了两个条件（{cond_part.strip()}）；规则只支持单条件，请拆成两条或只留一个",
                    "interlocks",
                    [r["_key"]],
                )
            )
        cvar, _op, _val, hold_s, exps = parsed
        for v in [cvar] + [e[0] for e in exps]:
            if v not in stvars:
                unknown_vars.setdefault(v, []).append(name)
                r["_invalid"] = f"变量 {v} 不在 ST 里"
        if not exps:
            r["_invalid"] = r.get("_invalid") or "箭头右侧没有 TAG=0/1"
            issues.append(_iss("error", f"联锁「{name}」箭头右侧没有 TAG=0/1 形式的期望", "interlocks", [r["_key"]]))
        if cvar in stvars and cvar not in tags and parsed:
            issues.append(
                _iss("note", f"联锁「{name}」条件变量 {cvar} 不在点表（按 ST 变量仍可判定）", "interlocks", [r["_key"]])
            )
        r.setdefault("when", "any")
        r.setdefault("action", "现场排查后复位")
        # 持续型联锁在演示表里够不够时间触发
        demo = draft.get("demo") or {}
        if hold_s and demo.get("cycles") and int(demo["cycles"]) < hold_cycles(hold_s, scan_ms):
            r["_unreachable"] = f"需 ≥{hold_cycles(hold_s, scan_ms)} 周期，演示表只有 {demo['cycles']}"
            issues.append(
                _iss(
                    "warn",
                    f"联锁「{name}」要求持续 {hold_s}s（≥{hold_cycles(hold_s, scan_ms)} 周期），演示表只有 {demo['cycles']} 周期，回放里触发不到；应用时会自动把演示表拉长",
                    "interlocks",
                    [r["_key"]],
                )
            )
    for v, names in unknown_vars.items():
        issues.append(
            _iss(
                "error",
                f"{v} 点不在程序（ST）里：影响 {len(names)} 条联锁（{'、'.join(names)}）。要先在 ST 里新增 {v} 并让 agent 改代码，或不要勾这些联锁",
                "interlocks",
            )
        )

    # ---- 步序 ----
    case_labels = (
        {int(x) for x in re.findall(r"^\s*(\d+)\s*:", source, re.M)} if re.search(r"\bCASE\b", source, re.I) else set()
    )
    ns = []
    for s in draft.get("steps", []):
        try:
            s["n"] = int(s.get("n"))
            ns.append(s["n"])
        except (TypeError, ValueError):
            issues.append(_iss("error", f"步序里有非整数步序号：{s.get('n')}", "steps"))
    if case_labels and ns and set(ns) != case_labels:
        issues.append(
            _iss("warn", f"步序号 {sorted(ns)} 与代码 CASE 标签 {sorted(case_labels)} 不一致，请确认", "steps")
        )

    # ---- 演示表 ----
    demo = draft.get("demo") or {}
    inj = demo.get("injections") or {}
    if not inj:
        issues.append(_iss("warn", "演示注入表为空", "demo"))
    bad_inj = [k for k in inj if not str(k).strip().isdigit()]
    if bad_inj:
        issues.append(_iss("error", f"演示注入表周期号不是整数：{bad_inj}", "demo"))
    unknown = {v for cyc in inj.values() if isinstance(cyc, dict) for v in cyc if v not in stvars}
    if unknown:
        issues.append(
            _iss("error", f"演示注入表里有 ST 不存在的变量：{sorted(unknown)}，注入这些周期的仿真会直接报错", "demo")
        )

    # ---- 安全规则 ----
    for i, r in enumerate(draft.get("safety") or []):
        r["_key"] = f"add:{i}"
        parsed = points.parse_safety(r.get("rule", ""))
        if not parsed:
            r["_invalid"] = "写法不对"
            issues.append(
                _iss(
                    "error",
                    f"安全规则「{r.get('name', i + 1)}」写法不对：{r.get('rule')}（只能写 A=1 AND B=1 或 A=1 when state=N）",
                    "safety",
                    [r["_key"]],
                )
            )
            continue
        bad = [v for v, _ in parsed[0] if v not in stvars]
        if bad:
            r["_invalid"] = f"变量 {', '.join(bad)} 不在 ST 里"
            issues.append(
                _iss(
                    "error",
                    f"安全规则「{r.get('name', i + 1)}」引用了 ST 里不存在的变量 {', '.join(bad)}",
                    "safety",
                    [r["_key"]],
                )
            )
        r.setdefault("action", "立即排查")

    # ---- 用例 ----
    for i, t in enumerate(draft.get("tests", [])):
        t["_key"] = f"add:{i}"
        bad = set()
        for cyc in (t.get("injections") or {}).values():
            if isinstance(cyc, dict):
                bad |= {v for v in cyc if v not in stvars}
        for cyc in (t.get("expect") or {}).values():
            if isinstance(cyc, dict):
                bad |= {v for v in cyc if v not in stvars}
        if bad:
            t["_invalid"] = f"引用了不存在的变量 {', '.join(sorted(bad))}"
            issues.append(
                _iss(
                    "error",
                    f"用例「{t.get('name', i + 1)}」引用了 ST 里不存在的变量 {', '.join(sorted(bad))}，这条永远跑不对；已标为不可执行",
                    "tests",
                    [t["_key"]],
                )
            )
        elif not (t.get("expect") or {}):
            t["_invalid"] = "没有 expect"
            issues.append(_iss("error", f"用例「{t.get('name', i + 1)}」没有期望值", "tests", [t["_key"]]))
    return issues


def draft_from_task(task_text: str, source: str, current: dict, cfg=None) -> dict:
    cfg = cfg or llm.LlmConfig.load(str(HERE))
    t0 = time.time()
    text = llm.complete(cfg, build_messages(task_text, source, current), max_tokens=6000, timeout=240)
    raw_issues = re.findall(r"需确认[：:]\s*([^\n\";]+)", text)
    draft = _extract_json(text)
    model_issues = draft.pop("issues", None) or []
    issues = validate(draft, source)
    notes = [re.sub(r"^需确认[：:]\s*", "", str(x).strip()) for x in (raw_issues + [str(x) for x in model_issues])]
    notes = [n for n in dict.fromkeys(notes) if n and not n.startswith("{")]
    issues += [_iss("note", "模型备注：" + n, None) for n in notes]
    draft["_origin"] = "llm"
    draft["_model"] = cfg.model
    draft["_secs"] = round(time.time() - t0, 1)
    draft["_issues"] = issues
    draft.setdefault("tests", [])
    return draft


def diff_sections(cur: dict, draft: dict) -> dict:
    """给界面逐项确认用：按 tag / 步序号 / 规则名对齐，标出 新增 / 修改 / 相同 / 移除。每行带 key 供勾选。"""
    out: dict = {
        "points": [],
        "steps": [],
        "interlocks": [],
        "demo": None,
        "tests": [],
        "title": None,
        "fault_vars": None,
    }
    cmap = {p["tag"]: p for p in cur.get("points", [])}
    for i, p in enumerate(draft.get("points", [])):
        old = cmap.get(p["tag"])
        key = lambda x: (x.get("dir"), x.get("addr"), x.get("cn"), x.get("type"), x.get("unit"), x.get("alarm", ""))
        out["points"].append(
            {
                "key": f"add:{i}",
                "tag": p["tag"],
                "old": old,
                "new": p,
                "change": "same" if old and key(old) == key(p) else ("mod" if old else "add"),
            }
        )
    for j, t in enumerate(cmap):
        if t not in {p["tag"] for p in draft.get("points", [])}:
            out["points"].append({"key": f"del:{j}", "tag": t, "old": cmap[t], "new": None, "change": "del"})
    smap = {int(s["n"]): s for s in cur.get("steps", []) if str(s.get("n", "")).lstrip("-").isdigit()}
    for i, s in enumerate(draft.get("steps", [])):
        try:
            n = int(s.get("n"))
        except (TypeError, ValueError):
            continue
        old = smap.get(n)
        out["steps"].append(
            {
                "key": f"add:{i}",
                "n": n,
                "old": old,
                "new": s,
                "change": "same"
                if old
                and (old.get("name"), old.get("act"), old.get("cond")) == (s.get("name"), s.get("act"), s.get("cond"))
                else ("mod" if old else "add"),
            }
        )
    for j, (n, s) in enumerate(smap.items()):
        if n not in {x["n"] for x in out["steps"]}:
            out["steps"].append({"key": f"del:{j}", "n": n, "old": s, "new": None, "change": "del"})
    rmap = {r.get("rule"): r for r in cur.get("interlocks", [])}
    for i, r in enumerate(draft.get("interlocks", [])):
        old = rmap.get(r.get("rule"))
        row = {
            "key": r.get("_key") or f"add:{i}",
            "rule": r.get("rule"),
            "old": old,
            "new": r,
            "change": "same" if old else "add",
        }
        if r.get("_invalid"):
            row["invalid"] = r["_invalid"]
        if r.get("_unreachable"):
            row["unreachable"] = r["_unreachable"]
        out["interlocks"].append(row)
    for j, r in enumerate(cur.get("interlocks", [])):
        if r.get("rule") not in {x.get("rule") for x in draft.get("interlocks", [])}:
            out["interlocks"].append({"key": f"del:{j}", "rule": r.get("rule"), "old": r, "new": None, "change": "del"})
    out["demo"] = draft.get("demo")
    out["tests"] = [
        {**t, "key": t.get("_key") or f"add:{i}", "invalid": t.get("_invalid")}
        for i, t in enumerate(draft.get("tests", []))
    ]
    out["safety"] = []
    smap_ = {x.get("rule"): x for x in cur.get("safety", [])}
    for i, r in enumerate(draft.get("safety") or []):
        old = smap_.get(r.get("rule"))
        out["safety"].append(
            {
                "key": r.get("_key") or f"add:{i}",
                "rule": r.get("rule"),
                "old": old,
                "new": r,
                "change": "same" if old else "add",
                "invalid": r.get("_invalid"),
            }
        )
    for j, r in enumerate(cur.get("safety", [])):
        if r.get("rule") not in {x.get("rule") for x in draft.get("safety") or []}:
            out["safety"].append({"key": f"del:{j}", "rule": r.get("rule"), "old": r, "new": None, "change": "del"})
    out["title"] = draft.get("title")
    out["fault_vars"] = draft.get("fault_vars")
    return out


def _clean(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def _pick(accept: dict, sec: str, rows: list[dict]) -> set[str]:
    """段落勾选：True=所有新增/修改行（不含移除）；False=无；list=指定的 key。"""
    v = accept.get(sec, False)  # 没传 = 没勾
    if v is True:
        return {r["key"] for r in rows if r.get("change") != "del" and not r.get("invalid")}
    if not v:
        return set()
    return {str(x) for x in v}


def apply_sections(cur: dict, draft: dict, accept: dict) -> dict:
    """把勾选的行合并进当前 spec。

    - 新增/修改行：勾了才写入；移除行：单独勾了才真的删（默认不删）。
    - 带 _invalid 的联锁/用例即使被勾也不写入（调用方应先拦住并说明）。
    """
    new = json.loads(json.dumps(cur))
    d = diff_sections(cur, draft)
    # 草案里没有而当前有的 key 不在 diff 里 —— 用 draft 下标补齐
    if accept.get("title") and draft.get("title"):
        new["title"] = draft["title"]
    sel = _pick(accept, "points", d["points"])
    if sel:
        pts = []
        for row in d["points"]:
            if row["key"] in sel and row["change"] != "del":
                pts.append(_clean(row["new"]))
        keep_old = [p for p in new.get("points", []) if p["tag"] not in {x["tag"] for x in pts}]
        # 没勾"移除"的旧点保留
        removed = {row["tag"] for row in d["points"] if row["change"] == "del" and row["key"] in sel}
        keep_old = [p for p in keep_old if p["tag"] not in removed]
        new["points"] = pts + keep_old
        for p in pts:
            p.pop("inferred", None)
        new["manual"] = rebuild_manual(new["points"])
    sel = _pick(accept, "steps", d["steps"])
    if sel:
        steps = [_clean(row["new"]) for row in d["steps"] if row["key"] in sel and row["change"] != "del"]
        removed = {row["n"] for row in d["steps"] if row["change"] == "del" and row["key"] in sel}
        steps += [
            s
            for s in new.get("steps", [])
            if int(s.get("n", -1)) not in {x["n"] for x in steps} and int(s.get("n", -1)) not in removed
        ]
        new["steps"] = sorted(steps, key=lambda s: int(s.get("n", 0)))
    sel = _pick(accept, "interlocks", d["interlocks"])
    if sel:
        bad = [row for row in d["interlocks"] if row["key"] in sel and row.get("invalid")]
        if bad:
            raise ValueError(
                "勾选的联锁里有不能用的：" + "；".join(f"「{(r['new'] or {}).get('name')}」{r['invalid']}" for r in bad)
            )
        rules = [_clean(row["new"]) for row in d["interlocks"] if row["key"] in sel and row["change"] != "del"]
        removed = {row["rule"] for row in d["interlocks"] if row["change"] == "del" and row["key"] in sel}
        rules += [
            r
            for r in new.get("interlocks", [])
            if r.get("rule") not in {x["rule"] for x in rules} and r.get("rule") not in removed
        ]
        new["interlocks"] = rules
    if accept.get("demo") and draft.get("demo"):
        demo = json.loads(json.dumps(draft["demo"]))
        # 持续型联锁被应用时，演示表要够长才触发得到
        for r in new.get("interlocks", []):
            p = parse_rule(r.get("rule", ""))
            if p and p[3]:
                need = hold_cycles(p[3], int(draft.get("scan_ms") or new.get("scan_ms") or 10))
                demo["cycles"] = max(int(demo.get("cycles") or 0), need)
        new["demo"] = demo
    sel_s = _pick(accept, "safety", d["safety"])
    if sel_s:
        bad = [row for row in d["safety"] if row["key"] in sel_s and row.get("invalid")]
        if bad:
            raise ValueError(
                "勾选的安全规则里有不能用的："
                + "；".join(f"「{(r['new'] or {}).get('name')}」{r['invalid']}" for r in bad)
            )
        rules = [_clean(row["new"]) for row in d["safety"] if row["key"] in sel_s and row["change"] != "del"]
        removed = {row["rule"] for row in d["safety"] if row["change"] == "del" and row["key"] in sel_s}
        rules += [
            r
            for r in new.get("safety", [])
            if r.get("rule") not in {x["rule"] for x in rules} and r.get("rule") not in removed
        ]
        new["safety"] = rules
    if accept.get("tests"):
        sel_t = _pick(accept, "tests", d["tests"])
        new["tests"] = [_clean(t) for t in d["tests"] if t["key"] in sel_t and not t.get("invalid")]
    if accept.get("fault_vars") and draft.get("fault_vars") is not None:
        new["fault_vars"] = draft["fault_vars"]
    if draft.get("state_var"):
        new["state_var"] = draft["state_var"]
    return new


# ---- 用例执行 + 变异自检 ----


def _run(source: str, cycles: int, inj: dict) -> list[dict]:
    import tempfile

    import run_plc

    TEST_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="spec-", dir=str(TEST_DIR)) as tmp:
        st = Path(tmp) / "main.st"
        st.write_text(source, encoding="utf-8")
        r = run_plc.simulate_in_subprocess(st, int(cycles), inj or {}, None)
        return r.get("trace") or []


def _check(trace: list[dict], expect: dict) -> tuple[bool, str]:
    """用全仓唯一比较器 verdict.compare_value 校对期望值（阶段 1.4：禁止把模拟量截断成整数）。"""
    import verdict as _v

    by = {int(t["cycle"]): t["state"] for t in trace}
    bad = []
    for cyc, pairs in (expect or {}).items():
        st = by.get(int(cyc))
        if st is None:
            bad.append(f"c{cyc} 不在回放范围内")
            continue
        for var, want in pairs.items():
            got = st.get(var)
            if isinstance(want, dict):
                op = str(want.get("op") or "=")
                target = want.get("value")
                tol = float(want["tol"]) if want.get("tol") is not None else _v.REAL_TOL
                ok = _v.compare_value(got, op, target, tol=tol)
                if ok is not True:
                    bad.append(f"c{cyc} {var} 期望 {op} {target}（±{tol}）实际 {got}")
            else:
                ok = _v.compare_value(got, "=", want)
                if ok is not True:
                    bad.append(f"c{cyc} {var} 期望 {want} 实际 {got}")
    return (not bad), "；".join(bad)


def _targets_for(t: dict, spec: dict) -> list[str]:
    """用例声明了 targets 就用它；没声明就按名字找同名联锁（去掉"禁止/时/后"这类字后互为子串）。"""
    names = [r.get("name") for r in spec.get("interlocks") or [] if r.get("name")]
    tg = [x for x in (t.get("targets") or []) if x]
    if tg:
        return tg
    strip = lambda s: re.sub(r"禁止|禁|不允许|时|后|立即|的|并|且|须|必须", "", s or "")
    me = strip(t.get("name", ""))
    return [n for n in names if me and (strip(n) in me or me in strip(n))]


def scenario_ok(trace: list[dict], rule, *, scan_ms: float | None = None) -> bool:
    """联锁的触发条件在轨迹里有没有真的成立过（成立不了 = 用例没把场景造出来，不能算程序的账）。

    rule 可以是结构化规则 dict，也可以是旧文本（走 parse_rule）。
    """
    import verdict as _v

    eff_scan_ms = float(scan_ms if scan_ms is not None else 10)
    if isinstance(rule, dict) and rule.get("trigger"):
        if scan_ms is None and rule.get("scan_ms"):
            eff_scan_ms = float(rule["scan_ms"])
        trig = rule["trigger"]
        conds = trig.get("all_of") or trig.get("any_of") or []
        mode = "all_of" if "all_of" in trig else "any_of"
        hold_ms = int(trig.get("hold_ms") or 0)
        if not conds:
            return True
        run = 0
        for t in trace:
            st = t["state"]
            res = []
            for c in conds:
                ok = _v.compare_value(st.get(c.get("tag")), c.get("op"), c.get("value"))
                if ok is None:
                    return False
                res.append(ok)
            hit = all(res) if mode == "all_of" else any(res)
            run = run + 1 if hit else 0
            if hit and (not hold_ms or run * eff_scan_ms >= hold_ms):
                return True
        return False
    p = parse_rule(rule or "")
    if not p:
        return True
    cvar, op, cval, hold_s, _ = p
    run = 0
    for t in trace:
        ok = _v.compare_value(t["state"].get(cvar), op, cval)
        if ok is None:
            return False
        run = run + 1 if ok else 0
        if ok and (not hold_s or run * eff_scan_ms >= hold_s * 1000.0):
            return True
    return False


def _mutants(
    source: str, tags: list[str], limit: int = 10, extra_tags: list[str] | None = None
) -> list[tuple[str, str]]:
    """定向变异：每个变异只破坏一处，报 killed/total。
      IF <cond> THEN        → IF NOT (<cond>) THEN   改一个判断
      state := N            → (* state := N *)       删一条跳转
      Tag := TRUE/FALSE     → 取反（只对期望点）     把某步输出置反

    extra_tags：规则期望里出现的输出点。变异必须能破坏规则的期望实现，
    否则「一个都抓不住」只是变异选得不好，不是用例没有判别力。
    """
    want = list(dict.fromkeys(list(tags) + list(extra_tags or [])))
    out: list[tuple[str, str]] = []
    lines = source.split("\n")
    for i, ln in enumerate(lines):
        if re.match(r"^\s*\(\*", ln):
            continue
        m = re.search(r"\bIF\s+(.+?)\s+THEN\b", ln)
        if m and "NOT (" not in ln:
            new = lines[:]
            new[i] = ln[: m.start()] + f"IF NOT ({m.group(1)}) THEN" + ln[m.end() :]
            out.append(("改判断: " + m.group(1).strip()[:40], "\n".join(new)))
        for tg in want:
            m = re.search(rf"\b{re.escape(tg)}\s*:=\s*(TRUE|FALSE|1|0)\b", ln, re.I)
            if m:
                flip = "FALSE" if m.group(1).upper() in ("TRUE", "1") else "TRUE"
                new = lines[:]
                new[i] = ln[: m.start()] + f"{tg} := {flip}" + ln[m.end() :]
                out.append((f"置反输出: {tg}", "\n".join(new)))
            # 表达式赋值（AlarmHorn := (H2N2 < 2.0) OR ...）取反整个右值
            m = re.search(rf"\b{re.escape(tg)}\s*:=\s*(.+?);\s*$", ln)
            if m and not re.match(r"^(TRUE|FALSE|1|0)$", m.group(1).strip(), re.I):
                new = lines[:]
                new[i] = ln[: m.start()] + f"{tg} := NOT ({m.group(1)});" + ln[m.end() :]
                out.append((f"取反表达式: {tg}", "\n".join(new)))
        m = re.search(r"\bstate\s*:=\s*\d+\b", ln)
        if m:
            new = lines[:]
            new[i] = ln[: m.start()] + "(* " + m.group(0) + " *)" + ln[m.end() :]
            out.append(("删跳转: " + m.group(0), "\n".join(new)))
    # 期望点相关的排前面，保证 limit 截断时先留有用的
    out.sort(key=lambda x: 0 if any(t in x[0] for t in want) else 1)
    return out[:limit]


def run_tests(source: str, tests: list[dict], spec: dict | None = None) -> list[dict]:
    """每条用例：
      1) 原程序跑一遍判 expect；
      2) 场景校验：用例针对的联锁，触发条件在轨迹里真的成立过吗？没成立 = "场景未建立"，不算程序的账；
      3) 定向变异：只破坏一处的若干变异版，用例的 expect 能抓住几个（killed/total）；一个都抓不住 = 无判别力。
    有 spec 时顺带记录：走过的步、触发的联锁、安全违规——给覆盖率统计用。
    """
    stvars = points.parse_st_vars(source)
    spec = spec or {}
    il_by_name = {r.get("name"): r for r in spec.get("interlocks") or []}
    out = []
    for i, t in enumerate(tests or []):
        name = t.get("name") or f"用例{i + 1}"
        row = {
            "key": t.get("_key") or f"add:{i}",
            "test_id": t.get("id") or name,
            "name": name,
            "targets": list(t.get("targets") or []),
            "states": [],
            "interlocks": [],
            "safety": [],
        }
        bad = {
            v
            for d in list((t.get("injections") or {}).values()) + list((t.get("expect") or {}).values())
            if isinstance(d, dict)
            for v in d
            if v not in stvars
        }
        if bad or not (t.get("expect") or {}):
            row.update(
                verdict="invalid", detail="引用了 ST 里不存在的变量：" + "、".join(sorted(bad)) if bad else "没有期望值"
            )
            out.append(row)
            continue
        cycles = int(t.get("cycles") or 300)
        try:
            tr = _run(source, cycles, t.get("injections") or {})
            ok, detail = _check(tr, t.get("expect") or {})
            row.update(pass_=ok, detail=detail or "全部期望满足", cycles_run=tr[-1]["cycle"] if tr else 0)
            if spec:
                sv = spec.get("state_var", "state")
                seen = []
                for x in tr:
                    s = x["state"].get(sv)
                    if s is not None and s not in seen:
                        seen.append(s)
                row["states"] = seen
                recs = points.rule_records(tr, spec)
                row["rule_records"] = recs
                row["interlocks"] = [
                    e["name"]
                    for e in points._events_from_records(recs, "interlock")
                    if e.get("severity") in ("violation", "action")
                ]
                sf = points._events_from_records(recs, "safety")
                row["safety"] = [e["name"] for e in sf if e.get("severity") == "violation"]
                # 场景校验：针对的联锁触发条件没成立过 → 不算程序失败
                if not ok:
                    tg = _targets_for(t, spec)
                    unmet = [
                        n
                        for n in tg
                        if n in il_by_name and not scenario_ok(tr, il_by_name[n], scan_ms=spec.get("scan_ms"))
                    ]
                    if tg and unmet and len(unmet) == len(tg):
                        row["verdict"] = "noscn"
                        row["detail"] = (
                            f"场景未建立：用例针对「{'、'.join(unmet)}」，但轨迹里触发条件从未成立（没注入触发信号）——这是用例要改，不是程序错。原期望：{detail}"
                        )
                        out.append(row)
                        continue
            if not ok:
                row["verdict"] = "fail"
            else:
                tags = sorted({v for d in (t.get("expect") or {}).values() for v in d})
                # 变异必须能破坏规则期望里的输出点，否则 killed=0 只是变异选得不好
                extra: list[str] = []
                for n in _targets_for(t, spec):
                    r = il_by_name.get(n) or {}
                    for c in (r.get("expect") or {}).get("all_of") or []:
                        if c.get("tag"):
                            extra.append(c["tag"])
                muts = _mutants(source, tags, extra_tags=extra)
                killed = 0
                tried = 0
                for _label, msrc in muts:
                    try:
                        tr2 = _run(msrc, cycles, t.get("injections") or {})
                        ok2, _ = _check(tr2, t.get("expect") or {})
                    except Exception:  # noqa: BLE001 - 变异版编译不过也算"没抓住"
                        continue
                    tried += 1
                    if not ok2:
                        killed += 1
                row["killed"], row["mutants"] = killed, tried
                row["verdict"] = "pass" if killed else "weak"
                row["detail"] += f" · 变异自检：抓住 {killed}/{tried}" + (
                    "" if killed else "（一个都抓不住，这条用例没有判别力）"
                )
        except Exception as e:  # noqa: BLE001
            row.update(verdict="error", detail=str(e)[:200])
        out.append(row)
    return out


def coverage(results: list[dict], spec: dict) -> dict:
    """用例跑完后的覆盖率。

    联锁分母用「结构化规则」判定：没有结构化 trigger 且旧文本也解析不出的算 invalid
    （它「被覆盖」是假覆盖）。safety 的分母是规则条数，不再用 len(spec.safety) 冒充。
    """
    import verdict as _v

    all_il = [r for r in spec.get("interlocks") or []]
    sv = spec.get("state_var", "state")
    tags = {p.get("tag") for p in (spec.get("points") or []) if isinstance(p, dict)} | {sv}

    def _valid(r):
        rr = dict(r)
        rr.setdefault("kind", "interlock")
        if not rr.get("trigger"):
            st = _v.legacy_to_structured(rr)
            if not st:
                return False
            rr = st
        return not _v.validate_structured_rule(rr, tags=tags, state_var=sv)

    valid_il = [r.get("name") for r in all_il if _valid(r)]
    invalid_il = [r.get("name") for r in all_il if not _valid(r)]
    steps = [s.get("n") for s in spec.get("steps") or [] if not s.get("branch")]
    fired = {n for r in results for n in r.get("interlocks", []) if r.get("verdict") in ("pass", "fail", "weak")}
    seen = {s for r in results for s in r.get("states", []) if r.get("verdict") in ("pass", "fail", "weak")}
    cnt = lambda v: sum(1 for r in results if r.get("verdict") == v)
    # 每条规则被哪些用例激励到（stimulus_test_ids 优先，退回按名字匹配）
    tests_by_id = {(t.get("id") or t.get("name")): t for t in (spec.get("tests") or []) if isinstance(t, dict)}
    stim: dict[str, list[str]] = {}
    for t in spec.get("tests") or []:
        tid = t.get("id") or t.get("name")
        for tg in t.get("targets") or []:
            stim.setdefault(tg, []).append(tid)
    no_stim = []
    for r in all_il:
        if not _valid(r):
            continue
        rname = r.get("name")
        r_ids = [x for x in (r.get("stimulus_test_ids") or []) if x in tests_by_id]
        if not r_ids and not stim.get(rname):
            no_stim.append(rname)
    return {
        "interlocks": {
            "total": len(valid_il),
            "hit": len([n for n in valid_il if n in fired]),
            "missed": [n for n in valid_il if n not in fired],
            "invalid": invalid_il,
            "no_stimulus": no_stim,
        },
        "steps": {
            "total": len(steps),
            "hit": len([s for s in steps if s in seen]),
            "missed": [s for s in steps if s not in seen],
        },
        "safety": {"total": len(spec.get("safety") or []), "violated": sum(1 for r in results if r.get("safety"))},
        "pass": cnt("pass"),
        "fail": cnt("fail"),
        "weak": cnt("weak"),
        "invalid": cnt("invalid") + cnt("error"),
        "noscn": cnt("noscn"),
        "killed": sum(r.get("killed", 0) for r in results),
        "mutants": sum(r.get("mutants", 0) for r in results),
        "total": len(results),
    }


def rebuild_manual(pts: list[dict]) -> list[dict]:
    out = []
    for p in pts:
        if p["dir"] == "DI":
            out.append(
                {
                    "tag": p["tag"],
                    "label": p["cn"] or p["tag"],
                    "mode": "pulse" if re.search(r"Btn|Button|^Start|^Stop|Reset", p["tag"], re.I) else "toggle",
                    "width": 3,
                }
            )
        elif p["dir"] == "AI":
            out.append({"tag": p["tag"], "label": p["cn"] or p["tag"], "mode": "analog"})
    return out
