"""点表：项目的 DI/DO/AI 定义与核对。

职责
1. load(task) 经注册表取 projects/<id>/spec.json（没写的由 spec_from_st 推断草案）
2. 解析 ST 源码的 VAR / VAR_INPUT / VAR_OUTPUT 段，与点表核对（缺/多都报）
3. 从点表生成 I/O 清单（避免 prompt、点表、代码三处各写一遍）
4. 从仿真 trace 提取：步序序列、联锁事件、点位跳变、联锁规则检查

所有函数都是纯函数，不碰文件系统（load 除外），方便单测。
"""

from __future__ import annotations

import json
import re

_VAR_BLOCK = re.compile(r"VAR(_INPUT|_OUTPUT|_GLOBAL|_TEMP)?\s*(.*?)END_VAR", re.S | re.I)
_DECL = re.compile(r"^\s*([A-Za-z_]\w*)\s*(?:,\s*[A-Za-z_]\w*)*\s*:\s*([A-Za-z_]\w*)", re.M)
_NAME_LIST = re.compile(r"^\s*((?:[A-Za-z_]\w*\s*,\s*)*[A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)", re.M)
_CASE_LABEL = re.compile(r"^\s*(\d+)\s*:", re.M)


def load(task: str) -> dict:
    """兼容旧调用：交给注册表按项目 id 取 spec。"""
    import registry  # 延迟导入，避免循环

    return registry.load_spec(task)


# ------------------------------------------------------------ 自动推断 ---
_DI_HINT = re.compile(
    r"Btn|Button|^Start|^Stop|EStop|Emergency|Sensor|Limit|Switch|Door|Level|Overload|Overheat|"
    r"Fault|Ready|Done|Locked|High$|Low$|Feedback|^Fb|At[A-Z]|Photo|Detect|Safe|Trip|Alarm$|"
    r"Pressed|Closed|Open$|Running$|Up$|Down$|In$|Out$",
    re.I,
)
_PULSE_HINT = re.compile(r"Btn|Button|^Start|^Stop|Reset", re.I)


def _addr(prefix: str, i: int) -> str:
    return f"{prefix}{i // 8}.{i % 8}" if prefix in ("I", "Q") else f"{prefix}{i}"


_ASSIGN = re.compile(r"^\s*([A-Za-z_]\w*)\s*:=\s*(.+?);\s*$")
_IF = re.compile(r"^\s*(IF|ELSIF)\s+(.+?)\s+THEN\s*$", re.I)


def _strip_comments(src: str) -> str:
    src = re.sub(r"\(\*.*?\*\)", "", src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def _statements(body: str) -> list[str]:
    """把 ST 正文切成语句列表：`;`、THEN、CASE 标签 `n:`、ELSE 都是切点。不建 AST，但单行多语句 / 单行 IF 都能切开。"""
    b = re.sub(r"\bTHEN\b", "THEN;", body, flags=re.I)
    b = re.sub(r"\bCASE\s+([A-Za-z_]\w*)\s+OF\b", r"CASE \1 OF;", b, flags=re.I)
    b = re.sub(r"\bPROGRAM\s+[A-Za-z_]\w*", lambda m: m.group(0) + ";", b, flags=re.I)
    b = re.sub(r"\bEND_PROGRAM\b", ";END_PROGRAM;", b, flags=re.I)
    b = re.sub(r"^(\s*\d+)\s*:", r"\1:;", b, flags=re.M)
    b = re.sub(r"^(\s*)ELSE\b", r"\1ELSE;", b, flags=re.M | re.I)
    b = re.sub(r"\bEND_IF\b", "END_IF;", b, flags=re.I)
    b = re.sub(r"\bEND_CASE\b", "END_CASE;", b, flags=re.I)
    out = []
    for s in b.split(";"):
        s = " ".join(s.split())
        if s:
            out.append(s)
    return out


_CASE_RE = re.compile(r"^CASE\s+([A-Za-z_]\w*)\s+OF$", re.I)
_LABEL_RE = re.compile(r"^(\d+):\s*(.*)$")
_IF_RE = re.compile(r"^(IF|ELSIF)\s+(.+?)\s*THEN$", re.I)
_ASSIGN_RE = re.compile(r"^([A-Za-z_]\w*)\s*:=\s*(.+)$")


def extract_logic(source: str, state_var: str, inputs: list[str], outputs: list[str]) -> dict:
    """静态抽取：最外层 CASE 每一步的动作 / 跳转条件，以及代码里隐含的联锁（IF 条件 → 停机/置报警）。

    只做语句级解析，不建 AST；抽不到的留空让人补。嵌套 CASE（子步）只归到父步的动作里。
    """
    body = _strip_comments(source)
    body_no_vars = re.sub(r"\bVAR\b.*?\bEND_VAR\b", "", body, flags=re.S | re.I)
    stmts = _statements(body_no_vars)
    out_set = set(outputs)
    state_var = state_var or "state"

    # ---- 最外层 CASE 分支（用栈跳过嵌套 CASE）----
    steps: dict[int, dict] = {}
    case_stack: list[dict] = []
    pending_if: str | None = None
    for st in stmts:
        mc = _CASE_RE.match(st)
        if mc:
            case_stack.append({"var": mc.group(1), "cur": None})
            pending_if = None
            continue
        if st.upper().startswith("END_CASE"):
            if case_stack:
                case_stack.pop()
            pending_if = None
            continue
        if not case_stack:
            continue
        top = case_stack[-1]
        outer = len(case_stack) == 1 and top["var"].lower() == state_var.lower()
        lab = _LABEL_RE.match(st)
        if lab:
            top["cur"] = int(lab.group(1))
            st = lab.group(2).strip()
            if outer and top["cur"] is not None:
                steps.setdefault(top["cur"], {"act": [], "cond": [], "goto": []})
            pending_if = None
            if not st:
                continue
        if st.upper() == "ELSE":
            top["cur"] = "ELSE"
            pending_if = None
            continue
        if not outer or not isinstance(top["cur"], int):
            continue
        sd = steps.setdefault(top["cur"], {"act": [], "cond": [], "goto": []})
        mi = _IF_RE.match(st)
        if mi:
            pending_if = mi.group(2).strip()
            continue
        if re.match(r"^(END_IF|ELSE)$", st, re.I):
            pending_if = None
            continue
        ma = _ASSIGN_RE.match(st)
        if ma:
            var, val = ma.group(1), ma.group(2).strip()
            if var.lower() == state_var.lower() and val.isdigit():
                sd["goto"].append(int(val))
                sd["cond"].append((f"{pending_if} → " if pending_if else "") + f"S{val}")
            elif var in out_set:
                v = {"TRUE": "1", "FALSE": "0"}.get(val.upper(), val)
                item = f"若 {pending_if}: {var}={v}" if pending_if else f"{var}={v}"
                if item not in sd["act"]:
                    sd["act"].append(item)
            pending_if = None

    # ---- 隐含联锁：IF 条件里出现输入点，随后几条语句把输出置 0 / 回 S0 / 置报警 ----
    interlocks: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for i, st in enumerate(stmts):
        mi = _IF_RE.match(st)
        if not mi:
            continue
        cond = mi.group(2).strip()
        refs = [t for t in inputs if re.search(r"\b" + re.escape(t) + r"\b", cond)]
        if not refs:
            continue
        effects: list[str] = []
        for nxt in stmts[i + 1 : i + 6]:
            if re.match(r"^(END_IF|ELSIF|ELSE)\b", nxt, re.I):
                break
            ma = _ASSIGN_RE.match(nxt)
            if ma:
                var, val = ma.group(1), ma.group(2).strip().upper()
                if var in out_set and val in ("FALSE", "0"):
                    effects.append(f"{var}→0")
                elif var.lower() == state_var.lower() and val.isdigit() and int(val) in (0, 9, 99):
                    effects.append(f"回 S{val}")
                elif re.match(r"Alarm|Trip|Lamp|Horn|Fault", var, re.I) and val in ("TRUE", "1"):
                    effects.append(f"{var}→1")
        if effects:
            key = (cond, ",".join(effects))
            if key not in seen:
                seen.add(key)
                interlocks.append(
                    {
                        "name": "、".join(refs) + " 触发",
                        "when": "any",
                        "points": refs,
                        "cond": cond,
                        "effect": "、".join(effects),
                        "rule": f"{cond} → " + "、".join(effects),
                        "action": "现场排查该输入后复位",
                        "inferred": True,
                    }
                )

    used = set(re.findall(r"\b[A-Za-z_]\w*\b", body_no_vars))
    return {"steps": steps, "interlocks": interlocks, "unused_inputs": [t for t in inputs if t not in used]}


_PULSE = re.compile(r"Btn|Button|Start|Reset", re.I)
_STOP = re.compile(r"^Stop|EStop|Emergency", re.I)
_HIGH = re.compile(r"High$|Done$|Ready$|Up$|Closed$|Locked$|Arrive|Detect", re.I)
_LOW = re.compile(r"Low$|Open$|Down$|Empty$|Leave", re.I)


def _demo_from_points(pts: list[dict], steps: list[dict], logic: dict) -> dict | None:
    """造一条默认注入表：启动按钮给个脉冲 → "到位/高位"类输入依次置 1 → "低位/离开"类置 1 → 停止脉冲。

    这只是让画面动起来的最朴素激励，不代表工艺正确；界面上会标"自动生成"。
    没有按钮类输入就返回 None，让前端把按钮改成「逐周期手动」。
    """
    di = [p["tag"] for p in pts if p["dir"] == "DI" and not p.get("unused")]
    pulses = [t for t in di if _PULSE.search(t) and not _STOP.search(t)]
    if not pulses:
        return None
    highs = [t for t in di if _HIGH.search(t)]
    lows = [t for t in di if _LOW.search(t)]
    stops = [t for t in di if _STOP.search(t)]
    n = max(len(steps), 2)
    total = 60 * n + 40
    inj: dict[str, dict] = {"3": {pulses[0]: 1}, "6": {pulses[0]: 0}}
    t = 25
    for h in highs:
        inj[str(t)] = {h: 1}
        t += max(20, total // (n + 2))
    for l in lows:
        inj[str(t)] = {l: 1}
        t += max(20, total // (n + 2))
    if stops:
        inj[str(total - 3)] = {stops[0]: 1}
        inj[str(total)] = {stops[0]: 0}
    return {"cycles": total, "injections": inj, "auto": True}


def spec_from_st(pid: str, title: str, source: str) -> dict:
    """没写点表时，从 ST 的 VAR 段自动生成一份「待确认」草案。

    规则：VAR_INPUT 的 BOOL→DI、VAR_OUTPUT 的 BOOL→DO、REAL→AI；
    没分段的 VAR 里，BOOL 按名字启发式分 DI/DO（拿不准的宁可放 DI，让用户在点表里改）。
    步序从 CASE 标签抓；联锁规则留空——这一项无法从代码推断，必须人写或模型从题面补。
    """
    stvars = parse_st_vars(source)
    # 谁被赋值：出现在 ":=" 左边的 BOOL 一定是输出（PumpOut := TRUE），比按名字猜可靠
    assigned = set(re.findall(r"(?<![:\w])([A-Za-z_]\w*)\s*:=", source))
    di, do, ai, internal = [], [], [], []
    for name, v in stvars.items():
        t = v["type"]
        sec = v["section"]
        if t in ("REAL", "LREAL", "FLOAT"):
            ai.append(name)
        elif t in ("BOOL", "BOOL;", "BOOLEAN"):
            if sec == "VAR_INPUT":
                di.append(name)
            elif sec == "VAR_OUTPUT" or (sec == "VAR" and name in assigned):
                do.append(name)
            elif sec == "VAR" and _DI_HINT.search(name):
                di.append(name)
            else:
                do.append(name)
        else:
            internal.append(name)
    if not di and not do and not ai:
        # 没有任何 BOOL/REAL：把所有变量都列出来让人分
        internal, do = [], list(stvars)

    pts = []
    for i, n in enumerate(di):
        pts.append(
            {"tag": n, "addr": _addr("I", i), "dir": "DI", "type": "BOOL", "cn": n, "normal": 0, "inferred": True}
        )
    for i, n in enumerate(do):
        pts.append({"tag": n, "addr": _addr("Q", i), "dir": "DO", "type": "BOOL", "cn": n, "inferred": True})
    for i, n in enumerate(ai):
        unit, lo, hi = ai_meta(n)  # 按名字猜量程/单位，猜不到留空
        pts.append(
            {
                "tag": n,
                "addr": _addr("AIW", i),
                "dir": "AI",
                "type": "REAL",
                "cn": n,
                "unit": unit,
                "min": lo,
                "max": hi,
                "normal": 0,
                "inferred": True,
            }
        )

    m = re.search(r"CASE\s+([A-Za-z_]\w*)\s+OF", source, re.I)
    state_var = m.group(1) if m else ("state" if "state" in stvars else None)
    labels = sorted({int(x) for x in re.findall(r"^\s*(\d+)\s*:", source, re.M)}) if m else []
    di_tags = [p["tag"] for p in pts if p["dir"] == "DI"]
    do_tags = [p["tag"] for p in pts if p["dir"] == "DO"]
    logic = (
        extract_logic(source, state_var or "state", di_tags, do_tags)
        if m
        else {"steps": {}, "interlocks": [], "unused_inputs": di_tags}
    )
    steps = []
    for n in labels:
        lg = logic["steps"].get(n, {})
        trues = [a.split("=")[0] for a in lg.get("act", []) if a.endswith("=1") and not a.startswith("若")]
        name = "、".join(trues[:2]) + "开" if trues else f"步骤 {n}"
        steps.append(
            {
                "n": n,
                "name": name,
                "inferred": True,
                "act": "；".join(lg.get("act", [])) or "（没抽到赋值，请补）",
                "cond": "；".join(lg.get("cond", [])) or "（没抽到跳转条件，请补）",
            }
        )
    if not steps:
        steps = [{"n": 0, "name": "运行", "act": "", "cond": "", "inferred": True}]
    for p in pts:
        if p["tag"] in logic["unused_inputs"]:
            p["unused"] = True

    # 一键演示：按点表造一条"能走起来"的注入表；造不出就不给（前端会改文案，不撒谎）
    demo = _demo_from_points(pts, steps, logic)

    manual = []
    for p in pts:
        if p["dir"] == "DI":
            manual.append(
                {
                    "tag": p["tag"],
                    "label": p["tag"],
                    "mode": "pulse" if _PULSE_HINT.search(p["tag"]) else "toggle",
                    "width": 3,
                    "inferred": True,
                }
            )
        elif p["dir"] == "AI":
            manual.append({"tag": p["tag"], "label": p["tag"], "mode": "analog", "inferred": True})

    io = io_lines({"points": pts})
    prompt = (
        f"用 ST 实现：{title}。\n"
        f"{io}\n"
        "要求：state 用 INT + CASE 做顺控；定时器自己写（按 10ms 扫描周期累加）；"
        "输入输出变量名必须与上面完全一致；写完用 simulate_st 验证关键动作。\n"
        "（本题没有点表与步序说明，以上 I/O 是从代码推断的，如有题面请补充到 task.md）"
    )
    return {
        "id": pid,
        "title": title,
        "pou_hint": "",
        "scan_ms": 10,
        "state_var": state_var or "state",
        "fault_vars": {},
        "points": pts,
        "manual": manual,
        "steps": steps,
        "interlocks": logic["interlocks"],
        "devices": [
            {"id": "PLC", "type": "PLC", "name": "PLC 主控", "sub": "扫描 10 ms", "role": "controller"},
            {"id": "DI", "type": "input", "name": "数字量输入", "sub": f"{len(di)} 点", "role": "input"},
            {"id": "DO", "type": "output", "name": "数字量输出", "sub": f"{len(do)} 点", "role": "output"},
        ],
        "demo": demo,
        "tests": [],
        "prompt": prompt,
        "inferred": True,
        "internal": internal,
    }


# ---------------------------------------------------------------- ST parse ---
def parse_st_vars(source: str) -> dict[str, dict]:
    """返回 {变量名: {type, section}}。section ∈ VAR / VAR_INPUT / VAR_OUTPUT。"""
    out: dict[str, dict] = {}
    for m in _VAR_BLOCK.finditer(source):
        section = "VAR" if not m.group(1) else m.group(1).upper()
        body = m.group(2)
        # 先剥注释
        body = re.sub(r"\(\*.*?\*\)", "", body, flags=re.S)
        body = body.replace(";", "\n")  # 一行写多个声明（PumpOut : BOOL; MotorRun : BOOL;）也能逐条解析
        for dm in _NAME_LIST.finditer(body):
            typ = dm.group(2)
            for name in dm.group(1).split(","):
                out[name.strip()] = {"type": typ.upper(), "section": section}
    return out


def parse_case_states(source: str) -> list[int]:
    """粗提 CASE 分支标签（只取顶格两空格缩进那种，够用）。"""
    return sorted({int(x) for x in _CASE_LABEL.findall(source)})


def check_consistency(points: dict, source: str) -> dict:
    """点表 vs ST VAR 段。

    ok=True 条件：点表每个点都在 ST 里，且类型一致。
    extra_in_st：ST 里有、点表没登记的（多半是内部变量，不算错，只提示）。
    """
    stvars = parse_st_vars(source) if source else {}
    missing: list[str] = []
    type_mismatch: list[dict] = []
    matched = 0
    for p in points["points"]:
        v = stvars.get(p["tag"])
        if v is None:
            missing.append(p["tag"])
            continue
        if p["type"].upper() != v["type"]:
            type_mismatch.append({"tag": p["tag"], "table": p["type"], "st": v["type"]})
            continue
        matched += 1
    point_tags = {p["tag"] for p in points["points"]}
    extra = sorted(k for k in stvars if k not in point_tags)
    case_states = parse_case_states(source) if source else []
    return {
        "ok": not missing and not type_mismatch,
        "matched": matched,
        "total": len(points["points"]),
        "missing": missing,
        "type_mismatch": type_mismatch,
        "extra_in_st": extra,
        "case_states": case_states,
    }


def io_lines(points: dict) -> str:
    """给 prompt 用的 I/O 清单，三行。"""
    by_dir: dict[str, list[str]] = {"DI": [], "DO": [], "AI": []}
    for p in points["points"]:
        by_dir.setdefault(p["dir"], []).append(p["tag"])
    out = []
    if by_dir["AI"]:
        out.append("AI(用 REAL): " + ", ".join(by_dir["AI"]))
    out.append("DI: " + ", ".join(by_dir["DI"]))
    out.append("DO: " + ", ".join(by_dir["DO"]))
    return "\n".join(out)


# ------------------------------------------------------------------ trace ---
def _get(state: dict, tag: str):
    v = state.get(tag)
    return v


def state_series(trace: list[dict], state_var: str) -> list[tuple[int, int]]:
    """[(cycle, state)] 只保留跳变点 + 最后一个周期。"""
    out: list[tuple[int, int]] = []
    prev = object()
    for t in trace:
        s = t["state"].get(state_var)
        if s is None:
            continue
        s = int(s) if isinstance(s, (int, float)) else s
        if s != prev:
            out.append((t["cycle"], s))
            prev = s
    if trace and (not out or out[-1][0] != trace[-1]["cycle"]):
        s = trace[-1]["state"].get(state_var)
        if s is not None:
            out.append((trace[-1]["cycle"], int(s)))
    return out


def point_changes(trace: list[dict], tags: list[str], limit: int = 40) -> list[dict]:
    """每个扫描周期比对上一周期，记录点位跳变。"""
    out: list[dict] = []
    prev: dict | None = None
    for t in trace:
        cur = {k: t["state"].get(k) for k in tags}
        if prev is not None:
            for k in tags:
                if cur[k] != prev[k]:
                    out.append({"cycle": t["cycle"], "tag": k, "from": prev[k], "to": cur[k]})
        prev = cur
    return out[-limit:]


def _num(v):
    import verdict as _v

    return _v.to_finite_num(v)


def _cmp_cond(state: dict, cond: dict):
    """返回 True/False；变量不在轨迹里或非有限返回 None（调用方必须显式处理，不能当 False）。"""
    import verdict as _v

    return _v.compare_value(state.get(cond.get("tag")), cond.get("op"), cond.get("value"))


def _trigger_hit(state: dict, trig: dict):
    """触发条件是否成立。任一 tag 不在轨迹里返回 None。"""
    mode = "all_of" if "all_of" in trig else "any_of"
    conds = trig.get(mode) or []
    if not conds:
        return None
    res = []
    for c in conds:
        r = _cmp_cond(state, c)
        if r is None:
            return None
        res.append(r)
    return all(res) if mode == "all_of" else any(res)


def _expect_fails(state: dict, exp: dict) -> list[dict]:
    """按期望条件自己的比较符 op 校验（复用 verdict.compare_value，支持所有 OPS 与 REAL 容差）。"""
    import verdict as _v

    fails = []
    for c in exp.get("all_of") or []:
        tag = c.get("tag")
        op = c.get("op", "=")
        got = state.get(tag)
        want = c.get("value")
        ok = _v.compare_value(got, op, want)
        if ok is not True:
            fails.append({"tag": tag, "op": op, "expected": want, "actual": got})
    return fails


def _scope_state(scope: dict | None, prev_state: dict | None, cur_state: dict, sv: str):
    """作用域是否成立。返回 (in_scope, error)。error 非空 = 无法判定（state 变量不在轨迹里或非有限）。"""
    import verdict as _v

    t = (scope or {}).get("type", "any")
    if t == "any":
        return True, None
    vals = []
    for s in (prev_state, cur_state):
        if not s:
            continue
        nv = _v.to_finite_num(s.get(sv))
        if nv is not None:
            vals.append(nv)
    if not vals:
        return False, f"scope 需要状态变量 {sv}，但轨迹里没有有效的有限值"
    if t == "state_eq":
        want = _v.to_finite_num(scope.get("state"))
        if want is None:
            return False, f"scope.state 非法：{scope.get('state')!r}"
        return any(abs(v - want) <= _v.REAL_TOL for v in vals), None
    if t == "state_range":
        lo = _v.to_finite_num(scope.get("lo"))
        hi = _v.to_finite_num(scope.get("hi"))
        if lo is None or hi is None:
            return False, f"scope range 非法：{scope.get('lo')!r}..{scope.get('hi')!r}"
        return any(lo - _v.REAL_TOL <= v <= hi + _v.REAL_TOL for v in vals), None
    return True, None


def _rule_trigger_desc(trig: dict, state: dict) -> dict:
    mode = "all_of" if "all_of" in trig else "any_of"
    conds = trig.get(mode) or []
    first = conds[0] if conds else {}
    return {
        "tag": first.get("tag"),
        "value": state.get(first.get("tag")),
        "op": first.get("op"),
        "ref": first.get("value"),
        "mode": mode,
        "conds": conds,
    }


def _rule_id(spec: dict, kind: str, name: str) -> str:
    return f"{spec.get('id') or spec.get('task') or 'project'}/{kind}/{name}"


def _evaluate_one(rule: dict, kind: str, trace: list[dict], spec: dict, up_to: int | None) -> dict:
    """单条规则 → 四态记录。禁止静默跳过：解析不了就是 unparseable。"""
    import verdict as _v

    sv = spec.get("state_var", "state")
    name = rule.get("name") or rule.get("human") or (rule.get("rule") or "")[:24] or "(未命名规则)"
    stim_ids = [str(x) for x in (rule.get("stimulus_test_ids") or []) if x]
    if not stim_ids and isinstance(spec.get("tests"), list):
        stim_ids = [
            str(t.get("id") or t.get("name"))
            for t in (spec.get("tests") or [])
            if isinstance(t, dict) and name in (t.get("targets") or []) and (t.get("id") or t.get("name"))
        ]
    rec = {
        "id": _rule_id(spec, kind, name),
        "kind": kind,
        "name": name,
        "when": rule.get("when") or "any",
        "source_rule": rule.get("rule") or rule.get("human") or "",
        "structured": None,
        "state": _v.UNPARSEABLE,
        "parse_error": None,
        "trigger_seen_cycles": [],
        "expect_checked": False,
        "fails": [],
        "checks": [],
        "stimulus_test_ids": stim_ids,
        "points": rule.get("points") or [],
        "action": rule.get("action") or rule.get("action_hint") or "",
        "severity": rule.get("severity") or ("safety" if kind == "safety" else "interlock"),
        "legacy_derived": False,
    }

    structured = None
    if isinstance(rule.get("trigger"), dict):
        structured = dict(rule)
        structured.setdefault("kind", kind)
        # 只写了旧 when、没写 scope 的结构化规则：把 when 折成 scope；非法 when 标 unparseable
        when_raw = (rule.get("when") or "any").strip()
        if not structured.get("scope") and when_raw.lower() != "any":
            m_eq = re.match(r"^state\s*=\s*(-?\d+)$", when_raw, re.I)
            m_rg = re.match(r"^state\s+(-?\d+)\s*[–\-~]\s*(-?\d+)$", when_raw, re.I)
            if m_eq:
                structured["scope"] = {"type": "state_eq", "state": int(m_eq.group(1))}
            elif m_rg:
                structured["scope"] = {"type": "state_range", "lo": int(m_rg.group(1)), "hi": int(m_rg.group(2))}
            else:
                rec["parse_error"] = f"无法解析 when 作用域：{when_raw!r}"
                return rec
    elif kind == "safety":
        parsed = parse_safety(rule.get("rule", ""))
        if parsed:
            pairs, when = parsed
            scope = {"type": "any"}
            m_eq = re.match(r"^state\s*=\s*(\d+)$", when.strip(), re.I)
            m_rg = re.match(r"^state\s+(\d+)\s*[–\-~]\s*(\d+)$", when.strip(), re.I)
            if m_eq:
                scope = {"type": "state_eq", "state": int(m_eq.group(1))}
            elif m_rg:
                scope = {"type": "state_range", "lo": int(m_rg.group(1)), "hi": int(m_rg.group(2))}
            structured = {
                "name": name,
                "kind": "safety",
                "human": rule.get("rule", ""),
                "scope": scope,
                "trigger": {"all_of": [{"tag": v, "op": "=", "value": int(x)} for v, x in pairs], "hold_ms": 0},
                "action_hint": rule.get("action", ""),
                "severity": "safety",
                "legacy_derived": True,
            }
    else:
        structured = _v.legacy_to_structured({**rule, "kind": kind})
        if structured:
            rec["legacy_derived"] = True

    if not structured:
        rec["parse_error"] = "expected trigger with comparator and arrow（规则既无结构化字段，旧文本也无法解析）"
        return rec

    tags = {p.get("tag") for p in (spec.get("points") or []) if isinstance(p, dict)}
    errs = _v.validate_structured_rule(structured, tags=tags | {sv}, state_var=sv)
    if errs:
        rec["structured"] = structured
        rec["parse_error"] = "；".join(errs)
        return rec
    rec["structured"] = structured

    trig = structured["trigger"]
    exp = structured.get("expect") or {}
    timing = exp.get("timing", "next_cycle") if kind == "interlock" else "same_cycle"
    scan_ms_raw = spec.get("scan_ms", 10)
    scan_ms = _v.to_finite_num(scan_ms_raw)
    if scan_ms is None or scan_ms <= 0:
        rec["parse_error"] = f"scan_ms 必须是大于 0 的有限数值，收到 {scan_ms_raw!r}"
        return rec
    min_monitor_cycles = int(spec.get("min_monitor_cycles") or 5)
    hold_ms = int(trig.get("hold_ms") or 0)
    within_ms = int(exp.get("within_ms") or 0) if timing == "within_ms" else 0

    ep_start: int | None = None
    fired = False
    window_truncated = False
    monitored_cycles = 0
    seen: list[int] = []
    for i, t in enumerate(trace):
        if up_to is not None and t["cycle"] > up_to:
            break
        st = t["state"]
        prev = trace[i - 1]["state"] if i > 0 else None
        in_scope, scope_err = _scope_state(structured.get("scope"), prev, st, sv)
        if scope_err:
            rec["parse_error"] = scope_err
            rec["state"] = _v.UNPARSEABLE
            return rec
        hit = _trigger_hit(st, trig) if in_scope else False
        if hit is None:
            missing = [
                c.get("tag") for c in (trig.get("all_of") or trig.get("any_of") or []) if st.get(c.get("tag")) is None
            ]
            rec["parse_error"] = f"变量 {', '.join(str(m) for m in missing)} 不在程序轨迹里，这条规则永远触发不到"
            rec["state"] = _v.UNPARSEABLE
            return rec
        if kind == "safety" and in_scope:
            # 安全不变量：在作用域内且所有变量都有效观测到的周期，计入监视覆盖
            monitored_cycles += 1
        if not hit:
            ep_start, fired = None, False
            continue
        if ep_start is None:
            ep_start = t["cycle"]
        if not fired and hold_ms and (t["cycle"] - ep_start + 1) * scan_ms < hold_ms:
            continue

        if kind == "safety":
            # 安全规则：条件成立本身就是违规（期望是「绝不允许出现」）
            if len(seen) < 20:
                seen.append(t["cycle"])
            actual = {c.get("tag"): st.get(c.get("tag")) for c in (trig.get("all_of") or trig.get("any_of") or [])}
            rec["checks"].append(
                {"cycle": t["cycle"], "trigger": _rule_trigger_desc(trig, st), "fails": [], "actual": actual}
            )
            rec["expect_checked"] = True
            rec["fails"].append(
                {
                    "tag": "/".join(actual.keys()),
                    "expected": "不允许出现",
                    "actual": "、".join(f"{k}={v}" for k, v in actual.items()),
                }
            )
            break

        if timing == "same_cycle":
            # 持续约束：条件成立的每个周期期望都要成立
            if len(seen) < 20:
                seen.append(t["cycle"])
            f = _expect_fails(st, exp)
            rec["expect_checked"] = True
            rec["checks"].append({"cycle": t["cycle"], "trigger": _rule_trigger_desc(trig, st), "fails": f})
            rec["fails"].extend(f)
            continue

        if timing == "within_ms":
            if fired:
                continue
            fired = True
            if len(seen) < 20:
                seen.append(t["cycle"])
            span = int(within_ms // scan_ms) if scan_ms else 0
            end_idx = i + span + 1
            truncated = end_idx > len(trace)
            window = [trace[j]["state"] for j in range(i, min(len(trace), end_idx))]
            ok_cycle = next((k for k, s in enumerate(window) if not _expect_fails(s, exp)), None)
            if ok_cycle is not None:
                rec["expect_checked"] = True
                rec["checks"].append({"cycle": t["cycle"], "trigger": _rule_trigger_desc(trig, st), "fails": []})
            elif truncated:
                # 窗口被轨迹末尾截断且尚未满足：记未覆盖，不误判为失败（除非之前已有失败）
                window_truncated = True
                rec["note"] = "within_ms 窗口被轨迹末尾截断，尚未完整观察到超时 → 记未覆盖"
            else:
                rec["expect_checked"] = True
                f = _expect_fails(window[-1], exp)
                rec["checks"].append({"cycle": t["cycle"], "trigger": _rule_trigger_desc(trig, st), "fails": f})
                rec["fails"].extend(f)
            continue

        # next_cycle（持续保持型断言）：触发成立且存在下一周期时，每周期都检查下一周期输出；
        # 绝不允许末尾周期触发把先前记录的 fails 洗成 UNCOVERED。
        if not fired:
            fired = True
        if len(seen) < 20:
            seen.append(t["cycle"])
        if i + 1 >= len(trace):
            if not rec["expect_checked"] and not rec["fails"]:
                rec["note"] = "触发条件在最后一个周期成立，没有下一周期可检查 → 记未覆盖"
            continue
        f = _expect_fails(trace[i + 1]["state"], exp)
        rec["expect_checked"] = True
        rec["checks"].append({"cycle": t["cycle"], "trigger": _rule_trigger_desc(trig, st), "fails": f})
        rec["fails"].extend(f)

    rec["trigger_seen_cycles"] = seen
    if kind == "safety" and not rec["fails"] and monitored_cycles >= min_monitor_cycles:
        rec["expect_checked"] = True
        rec["monitored_cycles"] = monitored_cycles
        rec["note"] = f"安全不变量在作用域内连续监视 {monitored_cycles} 个周期，未出现违规"
    elif kind == "safety" and not rec["fails"] and monitored_cycles > 0:
        rec["monitored_cycles"] = monitored_cycles
        rec["note"] = f"安全不变量仅监视 {monitored_cycles} 个周期（低于要求 {min_monitor_cycles} 周期）→ 记未覆盖"
    if rec["fails"]:
        rec["state"] = _v.EXECUTED_FAIL
    elif window_truncated and not rec["expect_checked"]:
        rec["state"] = _v.UNCOVERED
    elif rec["expect_checked"]:
        rec["state"] = _v.EXECUTED_PASS
    else:
        rec["state"] = _v.UNCOVERED
        if not rec.get("note"):
            rec["note"] = "规则可解析，但本次轨迹里触发条件从未成立（含持续时间未满足）"
    return rec


def rule_records(trace: list[dict], spec: dict, up_to: int | None = None) -> list[dict]:
    """全部联锁 + 安全规则的规则级四态记录。

    这是判定口径的唯一入口：tools / runner / history / 界面都读它。
    旧代码里「解析失败就 continue」已删除——解析不了就是 unparseable，整次未判定。
    """
    out: list[dict] = []
    for r in spec.get("interlocks") or []:
        if isinstance(r, dict):
            out.append(_evaluate_one(r, "interlock", trace, spec, up_to))
    for r in spec.get("safety") or []:
        if isinstance(r, dict):
            out.append(_evaluate_one(r, "safety", trace, spec, up_to))
    return out


def merge_stimulus_rules(
    base_records: list[dict],
    test_results: list[dict],
    *,
    source_sha256: str | None = None,
) -> list[dict]:
    """把 spec.tests（按 stimulus_test_ids / targets 对应）运行得到的规则四态融合进 base_records。

    规则优先级（同一份代码的多条轨迹）：
      unparseable > executed_fail > executed_pass > uncovered
    只有「匹配用例真实跑过且未失败（pass/weak）」且把规则打成 executed_pass 时，
    才把 uncovered 升级为 executed_pass；缺激励用例或用例失败/未建立场景时仍保持 uncovered。
    若传入 source_sha256（阶段 1.1），所有规则与用例必须绑定同一份代码哈希，否则拒绝合并。
    """
    import verdict as _v

    expected_sha = source_sha256
    for rec in base_records or []:
        if not isinstance(rec, dict):
            continue
        r_sha = rec.get("source_sha256")
        if r_sha:
            if expected_sha and r_sha != expected_sha:
                raise ValueError(f"evidence_mismatch: 规则 {rec.get('name')} 的 source_sha256 与 Subject 不一致")
            if not expected_sha:
                expected_sha = r_sha
    for t in test_results or []:
        if not isinstance(t, dict):
            continue
        t_sha = t.get("source_sha256")
        if t_sha and expected_sha and t_sha != expected_sha:
            raise ValueError(f"evidence_mismatch: 用例 {t.get('name')} 的 source_sha256 与 Subject 不一致")

    by_tid: dict[str, dict] = {}
    by_target: dict[str, list[dict]] = {}
    for t in test_results or []:
        if not isinstance(t, dict):
            continue
        tid = str(t.get("test_id") or t.get("id") or t.get("name") or "")
        if tid:
            by_tid[tid] = t
        for tg in t.get("targets") or []:
            by_target.setdefault(str(tg), []).append(t)

    merged: list[dict] = []
    for orig in base_records or []:
        rec = dict(orig)
        stim_ids = [str(x) for x in (rec.get("stimulus_test_ids") or []) if x]
        matched_tests = [by_tid[tid] for tid in stim_ids if tid in by_tid]
        if not matched_tests:
            matched_tests = list(by_target.get(rec.get("name") or "", []))

        # 安全规则必须并入**全部**场景轨迹（N9），绝不能因某条 targeted 用例存在就漏掉无关场景里的违约
        if rec.get("kind") == "safety":
            seen_tids = {id(t) for t in matched_tests}
            for t in test_results or []:
                if isinstance(t, dict) and t.get("rule_records") and id(t) not in seen_tids:
                    matched_tests.append(t)
                    seen_tids.add(id(t))

        if not matched_tests:
            merged.append(rec)
            continue

        matched_recs: list[tuple[str, str, dict]] = []
        for t in matched_tests:
            tid = str(t.get("test_id") or t.get("id") or t.get("name") or "")
            t_verdict = str(t.get("verdict") or "")
            for tr_rec in t.get("rule_records") or []:
                same_id = bool(rec.get("id") and tr_rec.get("id") == rec.get("id"))
                same_kn = tr_rec.get("kind") == rec.get("kind") and tr_rec.get("name") == rec.get("name")
                if same_id or same_kn:
                    matched_recs.append((tid, t_verdict, tr_rec))

        if not matched_recs:
            merged.append(rec)
            continue

        bad_parse = [x for x in matched_recs if x[2].get("state") == _v.UNPARSEABLE]
        if rec.get("state") == _v.UNPARSEABLE or bad_parse:
            if rec.get("state") != _v.UNPARSEABLE and bad_parse:
                rec["state"] = _v.UNPARSEABLE
                rec["parse_error"] = bad_parse[0][2].get("parse_error")
            merged.append(rec)
            continue

        bad_fail = [x for x in matched_recs if x[2].get("state") == _v.EXECUTED_FAIL or x[2].get("fails")]
        if rec.get("state") == _v.EXECUTED_FAIL or rec.get("fails") or bad_fail:
            rec["state"] = _v.EXECUTED_FAIL
            rec["expect_checked"] = True
            fails = list(rec.get("fails") or [])
            checks = list(rec.get("checks") or [])
            seen = list(rec.get("trigger_seen_cycles") or [])
            stim_by = list(rec.get("stimulated_by") or [])
            for tid, _, tr_rec in bad_fail:
                fails.extend(tr_rec.get("fails") or [])
                checks.extend(tr_rec.get("checks") or [])
                for c in tr_rec.get("trigger_seen_cycles") or []:
                    if len(seen) < 20:
                        seen.append(c)
                if tid and tid not in stim_by:
                    stim_by.append(tid)
            rec["fails"] = fails
            rec["checks"] = checks
            rec["trigger_seen_cycles"] = seen
            if stim_by:
                rec["stimulated_by"] = stim_by
            merged.append(rec)
            continue

        passed = [x for x in matched_recs if x[2].get("state") == _v.EXECUTED_PASS and x[1] in ("pass", "weak")]
        has_bad_scene = any(x[1] in ("fail", "noscn", "error", "invalid") for x in matched_recs)
        if rec.get("state") == _v.EXECUTED_PASS:
            if passed:
                rec["stimulated_by"] = [tid for tid, _, _ in passed if tid]
            merged.append(rec)
            continue

        if rec.get("state") == _v.UNCOVERED and not rec.get("fails") and passed and not has_bad_scene:
            rec["state"] = _v.EXECUTED_PASS
            rec["expect_checked"] = True
            checks = list(rec.get("checks") or [])
            seen = list(rec.get("trigger_seen_cycles") or [])
            stim_by: list[str] = []
            for tid, _, tr_rec in passed:
                checks.extend(tr_rec.get("checks") or [])
                for c in tr_rec.get("trigger_seen_cycles") or []:
                    if len(seen) < 20:
                        seen.append(c)
                if tid and tid not in stim_by:
                    stim_by.append(tid)
            rec["checks"] = checks
            rec["trigger_seen_cycles"] = seen
            rec["stimulated_by"] = stim_by
            rec["note"] = "已由场景激励用例覆盖：" + "、".join(stim_by)
        merged.append(rec)
    return merged


def _events_from_records(records: list[dict], kind: str) -> list[dict]:
    import verdict as _v

    events: list[dict] = []
    for rec in records:
        if rec["kind"] != kind:
            continue
        for chk in rec.get("checks") or []:
            ev = {
                "name": rec["name"],
                "cycle": chk["cycle"],
                "trigger": chk["trigger"],
                "points": rec.get("points") or [],
                "fails": chk.get("fails") or [],
                "action": rec.get("action") or "",
                "severity": "violation" if (chk.get("fails") or rec["state"] == _v.EXECUTED_FAIL) else "action",
                "state": rec["state"],
                "rule_id": rec["id"],
                "source_rule": rec.get("source_rule") or "",
            }
            if kind == "safety":
                ev["rule"] = rec.get("source_rule") or ""
                ev["actual"] = chk.get("actual") or {}
                ev["action"] = rec.get("action") or "立即排查：这是安全规则，不允许出现"
            events.append(ev)
        if not (rec.get("checks") or []):
            # 没产生任何检查点：把 unparseable / uncovered 明确吐出来，不能静默消失
            ev = {
                "name": rec["name"],
                "cycle": None,
                "trigger": {},
                "points": rec.get("points") or [],
                "fails": [],
                "action": rec.get("action") or "",
                "severity": rec["state"],  # unparseable | uncovered
                "state": rec["state"],
                "rule_id": rec["id"],
                "error": rec.get("parse_error") or rec.get("note") or "",
                "source_rule": rec.get("source_rule") or "",
            }
            if kind == "safety":
                ev["rule"] = rec.get("source_rule") or ""
                ev["actual"] = {}
            events.append(ev)
    events.sort(key=lambda e: (e["cycle"] is None, e["cycle"] or 0))
    return events


def interlock_events(trace: list[dict], spec: dict, up_to: int | None = None) -> list[dict]:
    """按点表里的 interlocks 规则扫 trace，返回所有触发点。

    现在由 rule_records() 派生，severity 取值：
      violation      条件成立后期望不满足（executed_fail）
      action         条件成立且期望满足（executed_pass）
      unparseable    规则无法解析（禁止再 continue 丢弃）
      uncovered      能解析但本次轨迹里触发条件从未成立
    """
    return _events_from_records(rule_records(trace, spec, up_to), "interlock")


def fault_inputs(trace: list[dict], points: dict, up_to: int | None = None) -> list[dict]:
    """哪些 DI 在 trace 里变成了告警态（normal 之外且标了 alarm）。"""
    out = []
    alarms = {p["tag"]: p for p in points["points"] if p.get("alarm")}
    prev: dict = {}
    for t in trace:
        if up_to is not None and t["cycle"] > up_to:
            break
        for tag, p in alarms.items():
            v = t["state"].get(tag)
            if v is None:
                continue
            v = int(v) if isinstance(v, (int, float)) else v
            if tag not in prev:
                prev[tag] = v
            if v != prev[tag]:
                prev[tag] = v
                if v != p.get("normal", 0):
                    out.append(
                        {
                            "tag": tag,
                            "addr": p["addr"],
                            "cn": p["cn"],
                            "cycle": t["cycle"],
                            "value": v,
                            "alarm": p.get("alarm", ""),
                            "action": next(
                                (r["action"] for r in points.get("interlocks", []) if tag in r.get("points", [])),
                                "现场排查后复位",
                            ),
                        }
                    )
    return out


def summarize(trace: list[dict], spec: dict, violations: list[dict] | None = None) -> dict:
    """一次仿真跑完后的汇总，前端一个接口拿全。"""
    import verdict as _v

    sv = spec.get("state_var", "state")
    tags = [p["tag"] for p in spec["points"]]
    series = state_series(trace, sv)
    recs = rule_records(trace, spec)
    il = _events_from_records(recs, "interlock")
    sf = _events_from_records(recs, "safety")
    fi = fault_inputs(trace, spec)
    return {
        "states": series,
        "current": series[-1][1] if series else None,
        "cycles": trace[-1]["cycle"] if trace else 0,
        "interlocks": il,
        "input_alarms": fi,
        "safety": sf,
        "changes": point_changes(trace, tags),
        "violations": violations or [],
        "has_violation": bool(violations) or bool([s for s in sf if s.get("severity") == "violation"]),
        # 规则级四态：界面和统计读这两项，不再用 len(spec.interlocks) 冒充「已判定条数」
        "rules": recs,
        "rules_summary": _v.rule_counts(recs),
        "rules_line": _v.rules_line(recs),
        "rules_blocking": _v.has_blocking_rule_state(recs),
    }


# ---- 安全规则：不看程序"有没有响应"，直接扫轨迹判有没有出现不允许的状态 ----


def parse_safety(rule: str):
    """两种写法：
      "FillValve=1 AND DrainValve=1"          互斥：这些输出不允许同时为该值（AND/且/和/+ 连接）
      "DrumFwd=1 when state=5"                禁止：某状态下该输出不允许为该值（when 可省，= 任何状态）
    返回 (pairs, when) ；写法不对返回 None。"""
    r = (rule or "").strip()
    when = "any"
    m = re.search(r"\bwhen\s+(.+)$", r, re.I)
    if m:
        when = m.group(1).strip()
        r = r[: m.start()].strip()
    pairs = [(v, int(x)) for v, x in re.findall(r"([A-Za-z_]\w*)\s*=\s*([01])\b", r)]
    if not pairs:
        return None
    return pairs, when


def safety_events(trace: list[dict], spec: dict, up_to: int | None = None) -> list[dict]:
    """安全规则事件。由 rule_records() 派生，解析失败返回 unparseable 条目而不是静默 continue。"""
    return _events_from_records(rule_records(trace, spec, up_to), "safety")


def ai_meta(name: str) -> tuple[str, float, float]:
    """按变量名猜模拟量的单位/量程（猜不出就留空、0–100），标 inferred 让人改。"""
    rules = [
        (r"Temp|温度", "°C", 0, 600),
        (r"Press|压力", "kPa", 0, 1000),
        (r"Level|液位|料位", "%", 0, 100),
        (r"Flow|流量", "m³/h", 0, 200),
        (r"Speed|Rpm|转速", "rpm", 0, 3000),
        (r"Current|Amp|电流", "A", 0, 100),
        (r"Volt|电压", "V", 0, 400),
        (r"Hum|湿度", "%RH", 0, 100),
        (r"Ph\b", "pH", 0, 14),
        (r"Weight|重量", "kg", 0, 5000),
    ]
    for pat, unit, lo, hi in rules:
        if re.search(pat, name, re.I):
            return unit, lo, hi
    return "", 0, 100


if __name__ == "__main__":
    import sys

    import registry

    for pid in sys.argv[1:] or ["q1", "q2", "q3"]:
        spec = registry.load_spec(pid)
        src = registry.load_source(pid)
        print(pid, json.dumps(check_consistency(spec, src), ensure_ascii=False))
        print(io_lines(spec))
