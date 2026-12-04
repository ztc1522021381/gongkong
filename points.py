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
from pathlib import Path

HERE = Path(__file__).resolve().parent
POINTS_DIR = HERE / "points"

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
    in_set, out_set = set(inputs), set(outputs)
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
                interlocks.append({
                    "name": "、".join(refs) + " 触发",
                    "when": "any",
                    "points": refs,
                    "cond": cond,
                    "effect": "、".join(effects),
                    "rule": f"{cond} → " + "、".join(effects),
                    "action": "现场排查该输入后复位",
                    "inferred": True,
                })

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
        pts.append({"tag": n, "addr": _addr("I", i), "dir": "DI", "type": "BOOL", "cn": n, "normal": 0, "inferred": True})
    for i, n in enumerate(do):
        pts.append({"tag": n, "addr": _addr("Q", i), "dir": "DO", "type": "BOOL", "cn": n, "inferred": True})
    for i, n in enumerate(ai):
        unit, lo, hi = ai_meta(n)   # 按名字猜量程/单位，猜不到留空
        pts.append({"tag": n, "addr": _addr("AIW", i), "dir": "AI", "type": "REAL", "cn": n, "unit": unit, "min": lo, "max": hi, "normal": 0, "inferred": True})

    m = re.search(r"CASE\s+([A-Za-z_]\w*)\s+OF", source, re.I)
    state_var = m.group(1) if m else ("state" if "state" in stvars else None)
    labels = sorted({int(x) for x in re.findall(r"^\s*(\d+)\s*:", source, re.M)}) if m else []
    di_tags = [p["tag"] for p in pts if p["dir"] == "DI"]
    do_tags = [p["tag"] for p in pts if p["dir"] == "DO"]
    logic = extract_logic(source, state_var or "state", di_tags, do_tags) if m else {"steps": {}, "interlocks": [], "unused_inputs": di_tags}
    steps = []
    for n in labels:
        lg = logic["steps"].get(n, {})
        trues = [a.split("=")[0] for a in lg.get("act", []) if a.endswith("=1") and not a.startswith("若")]
        name = "、".join(trues[:2]) + "开" if trues else f"步骤 {n}"
        steps.append({
            "n": n, "name": name, "inferred": True,
            "act": "；".join(lg.get("act", [])) or "（没抽到赋值，请补）",
            "cond": "；".join(lg.get("cond", [])) or "（没抽到跳转条件，请补）",
        })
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
            manual.append({"tag": p["tag"], "label": p["tag"], "mode": "pulse" if _PULSE_HINT.search(p["tag"]) else "toggle", "width": 3, "inferred": True})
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
        "id": pid, "title": title, "pou_hint": "", "scan_ms": 10,
        "state_var": state_var or "state", "fault_vars": {},
        "points": pts, "manual": manual, "steps": steps, "interlocks": logic["interlocks"],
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
        body = body.replace(";", "\n")   # 一行写多个声明（PumpOut : BOOL; MotorRun : BOOL;）也能逐条解析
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


def interlock_events(trace: list[dict], spec: dict, up_to: int | None = None) -> list[dict]:
    """按点表里的 interlocks 规则扫 trace，返回所有触发点。

    规则用 mini-DSL，够用就行：
      "A=0 → 下一周期 B=0、C=1"   条件 + 多个期望
      "A>530 → 下一周期 B=1 且 C=0"
      "A=1 → 全停 + B=1"          只判 B=1（全停不解析）
    """
    events: list[dict] = []
    rules = spec.get("interlocks") or []
    sv = spec.get("state_var", "state")
    for r in rules:
        cond_m = re.search(r"([A-Za-z_]\w*)\s*(=|<>|>|<|>=|<=)\s*([\d.]+)\s*(?:持续\s*(\d+)s)?\s*→", r["rule"])
        if not cond_m:
            continue
        cvar, op, cval, cdur = cond_m.group(1), cond_m.group(2), float(cond_m.group(3)), cond_m.group(4)
        exp_pairs = re.findall(r"([A-Za-z_]\w*)\s*=\s*([01])", r["rule"].split("→", 1)[1] if "→" in r["rule"] else "")
        when = r.get("when", "any")
        prev_hit = False
        hold_from: int | None = None
        fired = False
        for i, t in enumerate(trace):
            if up_to is not None and t["cycle"] > up_to:
                break
            st = t["state"]
            # when 限定用「上一周期」的 state：PLC 对输入的响应和状态切换在同一周期完成，
            # 触发周期的 state 已经是响应后的值（例如 ESD 后立刻变 0）
            prev_state = trace[i - 1]["state"].get(sv) if i > 0 else None
            cur_state = prev_state if prev_state is not None else st.get(sv)
            in_scope = True
            if cur_state is not None and when.startswith("state="):
                in_scope = int(cur_state) == int(when.split("=")[1])
            elif cur_state is not None and when.startswith("state "):
                lo, hi = re.findall(r"\d+", when)
                in_scope = int(lo) <= int(cur_state) <= int(hi)
            if not in_scope:
                prev_hit, hold_from, fired = False, None, False
                continue
            v = st.get(cvar)
            if v is None:
                continue
            v = float(v) if isinstance(v, (int, float)) else v
            hit = {
                "=": v == cval, "<>": v != cval, ">": v > cval,
                "<": v < cval, ">=": v >= cval, "<=": v <= cval,
            }[op]
            if hit and not prev_hit:
                hold_from = t["cycle"]   # 上升沿开始计时
            if not hit:
                hold_from, fired = None, False   # 条件消失后允许再次触发
            prev_hit = hit
            if not hit:
                continue
            if cdur and hold_from is not None and (t["cycle"] - hold_from + 1) * spec.get("scan_ms", 10) < float(cdur) * 1000:
                continue                    # 持续型：还没满足持续时间
            if fired:
                continue
            fired = True
            # 条件成立后的下一周期检查期望
            nxt = trace[i + 1]["state"] if i + 1 < len(trace) else st
            fails = []
            for var, want_v in exp_pairs:
                got = nxt.get(var)
                got_i = int(got) if isinstance(got, (int, float)) else got
                if got_i != int(want_v):
                    fails.append({"tag": var, "expected": int(want_v), "actual": got})
            sev = "violation" if fails else "action"
            events.append(
                {
                    "name": r["name"],
                    "cycle": t["cycle"],
                    "trigger": {"tag": cvar, "value": v, "op": op, "ref": cval},
                    "points": r.get("points", []),
                    "fails": fails,
                    "action": r.get("action", ""),
                    "severity": sev,
                }
            )
    events.sort(key=lambda e: e["cycle"])
    return events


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
    sv = spec.get("state_var", "state")
    tags = [p["tag"] for p in spec["points"]]
    series = state_series(trace, sv)
    il = interlock_events(trace, spec)
    fi = fault_inputs(trace, spec)
    sf = safety_events(trace, spec)
    return {
        "states": series,
        "current": series[-1][1] if series else None,
        "cycles": trace[-1]["cycle"] if trace else 0,
        "interlocks": il,
        "input_alarms": fi,
        "safety": sf,
        "changes": point_changes(trace, tags),
        "violations": violations or [],
        "has_violation": bool(violations) or bool(sf),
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
    out = []
    sv = spec.get("state_var", "state")
    for r in spec.get("safety") or []:
        parsed = parse_safety(r.get("rule", ""))
        if not parsed:
            continue
        pairs, when = parsed
        fired = False
        for i, t in enumerate(trace):
            if up_to is not None and t["cycle"] > up_to:
                break
            if fired:
                break
            st = t["state"]
            missing = [v for v, _ in pairs if st.get(v) is None]
            if missing and not fired and i == 0:
                out.append({"name": r.get("name") or r.get("rule"), "rule": r.get("rule", ""), "cycle": t["cycle"],
                            "error": f"变量 {', '.join(missing)} 不在程序轨迹里，这条规则永远触发不到；请改规则或在 ST 里新增该变量",
                            "actual": {}, "action": "修正规则"})
                break
            # when 同时看本周期和上一周期的 state：PLC 对输入的响应和状态切换在同一周期完成，
            # 只看一个会在切换那一周期漏判
            states_here = {st.get(sv)}
            if i > 0:
                states_here.add(trace[i - 1]["state"].get(sv))
            if when.lower() != "any":
                ok_when = False
                for cs in states_here:
                    if cs is None:
                        continue
                    if when.lower().startswith("state="):
                        ok_when |= int(cs) == int(when.split("=")[1])
                    else:
                        nums = re.findall(r"\d+", when)
                        ok_when |= len(nums) == 2 and int(nums[0]) <= int(cs) <= int(nums[1])
                if not ok_when:
                    continue
            def _b(v):
                return int(v) if isinstance(v, (int, float)) else (1 if v else 0)
            hit = all(_b(st.get(v)) == want for v, want in pairs)
            if hit:
                fired = True
                out.append({
                    "name": r.get("name") or r.get("rule"),
                    "rule": r.get("rule", ""),
                    "cycle": t["cycle"],
                    "actual": {v: st.get(v) for v, _ in pairs},
                    "action": r.get("action", "立即排查：这是安全规则，不允许出现"),
                })
    out.sort(key=lambda e: e["cycle"])
    return out


def ai_meta(name: str) -> tuple[str, float, float]:
    """按变量名猜模拟量的单位/量程（猜不出就留空、0–100），标 inferred 让人改。"""
    rules = [
        (r"Temp|温度", "°C", 0, 600), (r"Press|压力", "kPa", 0, 1000), (r"Level|液位|料位", "%", 0, 100),
        (r"Flow|流量", "m³/h", 0, 200), (r"Speed|Rpm|转速", "rpm", 0, 3000), (r"Current|Amp|电流", "A", 0, 100),
        (r"Volt|电压", "V", 0, 400), (r"Hum|湿度", "%RH", 0, 100), (r"Ph\b", "pH", 0, 14), (r"Weight|重量", "kg", 0, 5000),
    ]
    for pat, unit, lo, hi in rules:
        if re.search(pat, name, re.I):
            return unit, lo, hi
    return "", 0, 100


if __name__ == "__main__":
    import sys

    import registry

    for pid in (sys.argv[1:] or ["q1", "q2", "q3"]):
        spec = registry.load_spec(pid)
        src = registry.load_source(pid)
        print(pid, json.dumps(check_consistency(spec, src), ensure_ascii=False))
        print(io_lines(spec))
