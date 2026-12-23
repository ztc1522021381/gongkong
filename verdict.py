"""结论模型：规则四态 + 整次三态 + 验收包。

为什么单独一个模块
------------------
「通过」在旧代码里是六环串联，每一环都在丢信息（见改进方案第 1 章）。
工具层（tools.py）、收尾层（webapp/runner.py）、统计层（webapp/history.py）
以前各写各的口径，结果是「调用过判定函数」被升级成「验证通过」。

这个模块把口径写死在一处，三层都调它：

规则级四态
    executed_pass  触发条件在轨迹中至少成立一次，期望检查全部满足
    executed_fail  条件成立后期望不满足
    unparseable    规则无法被判定器解析，或结构化校验失败（禁止再静默跳过）
    uncovered      能解析，但本次轨迹里触发条件从未成立（含持续时间未满足）

整次三态
    pass          每条规则都是 executed_pass；场景用例全部有效；变异每条 killed>=1；
                  校验通过；点表与代码一致；编译器是真实文件且哈希已记录
    fail          任一规则 executed_fail，或校验失败、点表不一致、场景用例失败
    undetermined  任一规则 unparseable / uncovered；或编译器缺失/为 LFS 指针；
                  或场景用例缺失；或运行超时录播；或点表读失败
    undetermined 不得计入通过率的分子，界面也不得显示绿色「通过」。

禁止再出现 bool(independent.ran) 作为「独立验证成立」的充分条件。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import time
from pathlib import Path

# --------------------------------------------------------------- 常量 -------
EXECUTED_PASS = "executed_pass"
EXECUTED_FAIL = "executed_fail"
UNPARSEABLE = "unparseable"
UNCOVERED = "uncovered"
RULE_STATES = (EXECUTED_PASS, EXECUTED_FAIL, UNPARSEABLE, UNCOVERED)
RULE_STATE_CN = {
    EXECUTED_PASS: "已执行且通过",
    EXECUTED_FAIL: "已执行但失败",
    UNPARSEABLE: "无法解析",
    UNCOVERED: "未覆盖（触发条件从未成立）",
}

PASS = "pass"
FAIL = "fail"
UNDETERMINED = "undetermined"
VERDICTS = (PASS, FAIL, UNDETERMINED)
VERDICT_CN = {PASS: "通过", FAIL: "未通过", UNDETERMINED: "未判定"}

OPS = ("=", "<>", ">", "<", ">=", "<=")
TIMINGS = ("next_cycle", "same_cycle", "within_ms")
SCOPE_TYPES = ("any", "state_eq", "state_range")
KINDS = ("interlock", "safety")

# 验收包版本：口径变了就 +1（v3 新增 AI 来源标记与 float32 容差口径）。
ACCEPTANCE_VERSION = 3

# 旧散文的解析正则（只用于把老规则迁移成结构化，判定本身只读结构化字段）
# 严格限定合法数值格式，支持负数，使用 (?!\d|\.) 拒绝 1.2.3 这类非法串（P2-18）
_LEGACY_COND = re.compile(r"([A-Za-z_]\w*)\s*(=|<>|>|<|>=|<=)\s*(-?\d+(?:\.\d+)?)(?![\d.])\s*(?:持续\s*(\d+)s?)?\s*→")
_LEGACY_EXPECT = re.compile(r"([A-Za-z_]\w*)\s*(=|<>|>|<|>=|<=)\s*(-?\d+(?:\.\d+)?)(?![\d.])")
_LEGACY_WHEN_EQ = re.compile(r"^state\s*=\s*(-?\d+)$", re.I)
_LEGACY_WHEN_RANGE = re.compile(r"^state\s+(-?\d+)\s*[–\-~]\s*(-?\d+)$", re.I)

REAL_TOL = 1e-6


def to_finite_num(v) -> float | None:
    """把数值/布尔转为有限 float；NaN / inf / 非数值返回 None。"""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        f = float(v)
        return f if math.isfinite(f) else None
    return None


def compare_value(actual, op: str | None, expected, *, tol: float = REAL_TOL) -> bool | None:
    """全仓唯一比较器（兼容 float32 REAL 精度与有限值检查）。变量缺失/非有限/操作符非法返回 None。"""
    a = to_finite_num(actual)
    b = to_finite_num(expected)
    if a is None or b is None or op not in OPS:
        return None
    close = math.isclose(a, b, rel_tol=tol, abs_tol=tol)
    if op == "=":
        return close
    if op == "<>":
        return not close
    if op == ">":
        return (a > b) and not close
    if op == "<":
        return (a < b) and not close
    if op == ">=":
        return (a > b) or close
    return (a < b) or close  # <=


# --------------------------------------------------------- 结构化校验 -------
def _bad_cond(c, tags: set[str], state_var: str, where: str, name: str) -> str | None:
    if not isinstance(c, dict):
        return f"「{name}」{where} 的条件不是对象"
    tag = c.get("tag")
    if not isinstance(tag, str) or not tag:
        return f"「{name}」{where} 缺少 tag"
    if tag not in tags and tag != state_var:
        return f"「{name}」{where} 的 tag「{tag}」不在本项目 points[]（或 state_var）里"
    if c.get("op") not in OPS:
        return f"「{name}」{where} 的比较符 {c.get('op')!r} 不在允许集合 {OPS}"
    val = c.get("value")
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
        return f"「{name}」{where} 的 value 必须是有限数字"
    return None


def validate_structured_rule(rule: dict, *, tags: set[str], state_var: str = "state") -> list[str]:
    """结构化规则保存前的校验。返回错误列表，空 = 可以落盘。

    拒绝规则（改进方案 5.4）：
      1. trigger 缺少 all_of / any_of，或比较符不在允许集合
      2. expect.all_of 为空
      3. tag 不在本项目 points[]（或 state_var）中
      4. hold_ms 非整数或为负
    """
    errs: list[str] = []
    if not isinstance(rule, dict):
        return ["规则不是对象"]
    name = rule.get("name") or rule.get("human") or "(未命名规则)"
    kind = rule.get("kind") or "interlock"
    if kind not in KINDS:
        errs.append(f"「{name}」kind 必须是 {KINDS} 之一，收到 {kind!r}")

    scope = rule.get("scope") or {"type": "any"}
    if not isinstance(scope, dict) or scope.get("type") not in SCOPE_TYPES:
        errs.append(f"「{name}」scope.type 必须是 {SCOPE_TYPES} 之一")
    else:
        st = scope.get("type")
        if st == "state_eq" and not isinstance(scope.get("state"), int):
            errs.append(f"「{name}」scope.state 必须是整数")
        if st == "state_range":
            lo, hi = scope.get("lo"), scope.get("hi")
            if not isinstance(lo, int) or not isinstance(hi, int) or lo > hi:
                errs.append(f"「{name}」scope 需要整数 lo <= hi")

    trig = rule.get("trigger")
    if not isinstance(trig, dict):
        errs.append(f"「{name}」缺少 trigger")
        return errs
    if "all_of" in trig and "any_of" in trig:
        errs.append(f"「{name}」trigger 不能同时有 all_of 和 any_of")
    conds = trig.get("all_of") if "all_of" in trig else trig.get("any_of")
    if not isinstance(conds, list) or not conds:
        errs.append(f"「{name}」trigger 必须有非空的 all_of 或 any_of")
    else:
        for c in conds:
            e = _bad_cond(c, tags, state_var, "trigger", name)
            if e:
                errs.append(e)
    hold = trig.get("hold_ms", 0)
    if isinstance(hold, bool) or not isinstance(hold, int) or hold < 0:
        errs.append(f"「{name}」hold_ms 必须是非负整数（毫秒）")

    if kind == "interlock":
        exp = rule.get("expect")
        if not isinstance(exp, dict):
            errs.append(f"「{name}」缺少 expect")
        else:
            timing = exp.get("timing")
            if timing not in TIMINGS:
                errs.append(f"「{name}」expect.timing 必须是 {TIMINGS} 之一")
            if timing == "within_ms":
                w = exp.get("within_ms")
                if isinstance(w, bool) or not isinstance(w, int) or w < 0:
                    errs.append(f"「{name}」expect.timing=within_ms 时 within_ms 必须是非负整数")
            all_of = exp.get("all_of")
            if not isinstance(all_of, list) or not all_of:
                errs.append(f"「{name}」expect.all_of 不能为空（期望语义残缺不允许落盘）")
            else:
                for c in all_of:
                    e = _bad_cond(c, tags, state_var, "expect", name)
                    if e:
                        errs.append(e)
    return errs


def validate_spec_rules(spec: dict, *, tags: set[str] | None = None) -> tuple[list[str], list[str]]:
    """校验整份 spec 的规则。返回 (errors, warnings)。

    errors   会让 save_spec 返回 400，拒绝落盘
    warnings 过渡期提示：仍是旧散文口径，建议迁移成结构化
    """
    errors: list[str] = []
    warnings: list[str] = []
    if tags is None:
        tags = {p.get("tag") for p in (spec.get("points") or []) if isinstance(p, dict) and p.get("tag")}
    sv = spec.get("state_var") or "state"
    for key, kind in (("interlocks", "interlock"), ("safety", "safety")):
        for r in spec.get(key) or []:
            if not isinstance(r, dict):
                errors.append(f"{key} 里有不是对象的规则")
                continue
            r = dict(r)
            r.setdefault("kind", kind)
            if not r.get("trigger"):
                legacy = legacy_to_structured(r)
                if legacy is None:
                    errors.append(
                        f"「{r.get('name') or r.get('rule')}」既没有结构化 trigger，也无法从旧 rule 文本解析"
                        "（保存时拒绝无法解析的规则）"
                    )
                else:
                    warnings.append(f"「{r.get('name')}」仍是旧散文口径，已按旧规则推导，建议改成结构化字段")
                continue
            errors.extend(validate_structured_rule(r, tags=tags, state_var=sv))
    return errors, warnings


# --------------------------------------------------- 旧散文 → 结构化 --------
def legacy_to_structured(rule: dict) -> dict | None:
    """把老式 `rule` 文本迁成结构化字段。解析不出来返回 None（调用方必须显式报 unparseable）。"""
    text = (rule.get("rule") or "").strip()
    m = _LEGACY_COND.search(text)
    if not m:
        return None
    try:
        cval = float(m.group(3))
    except ValueError:
        return None
    if not math.isfinite(cval):
        return None
    cvar, op, cdur = m.group(1), m.group(2), m.group(4)
    right = text.split("→", 1)[1] if "→" in text else ""
    exps_raw = _LEGACY_EXPECT.findall(right)
    if not exps_raw:
        return None
    exps = []
    for v, eop, xs in exps_raw:
        try:
            xv = float(xs)
        except ValueError:
            return None
        if not math.isfinite(xv):
            return None
        exps.append({"tag": v, "op": eop, "value": int(xv) if xv.is_integer() else xv})
    when = (rule.get("when") or "any").strip()
    scope: dict = {"type": "any"}
    m_eq = _LEGACY_WHEN_EQ.match(when)
    m_rg = _LEGACY_WHEN_RANGE.match(when)
    if m_eq:
        scope = {"type": "state_eq", "state": int(m_eq.group(1))}
    elif m_rg:
        scope = {"type": "state_range", "lo": int(m_rg.group(1)), "hi": int(m_rg.group(2))}
    out = {
        "name": rule.get("name") or text[:20],
        "kind": rule.get("kind") or "interlock",
        "human": rule.get("human") or text,
        "scope": scope,
        "trigger": {
            "all_of": [{"tag": cvar, "op": op, "value": cval}],
            "hold_ms": int(float(cdur) * 1000) if cdur else 0,
        },
        "expect": {
            "timing": "next_cycle",
            "all_of": exps,
        },
        "action_hint": rule.get("action") or "",
        "severity": rule.get("severity") or ("safety" if rule.get("kind") == "safety" else "interlock"),
        "legacy_derived": True,
    }
    return out


def render_rule(structured: dict) -> str:
    """结构化 → 给人看的中文渲染（写回只读字段 rule，兼容老界面）。"""

    def _c(c):
        v = c.get("value")
        if isinstance(v, float) and math.isfinite(v) and v.is_integer():
            vs = str(int(v))
        else:
            vs = str(v)
        return f"{c.get('tag')}{c.get('op')}{vs}"

    trig = structured.get("trigger") or {}
    conds = trig.get("all_of") or trig.get("any_of") or []
    joiner = " 且 " if "all_of" in trig else " 或 "
    cond = joiner.join(_c(c) for c in conds)
    hold = trig.get("hold_ms") or 0
    if hold:
        cond += f" 持续 {hold / 1000:g}s"
    exp = structured.get("expect") or {}
    timing = {"next_cycle": "下一周期", "same_cycle": "同一周期", "within_ms": f"{exp.get('within_ms', 0)}ms 内"}.get(
        exp.get("timing"), "下一周期"
    )
    right = "、".join(_c(c) for c in (exp.get("all_of") or []))
    scope = structured.get("scope") or {"type": "any"}
    when = ""
    if scope.get("type") == "state_eq":
        when = f"（state={scope.get('state')}）"
    elif scope.get("type") == "state_range":
        when = f"（state {scope.get('lo')}–{scope.get('hi')}）"
    if structured.get("kind") == "safety":
        return f"{cond}{when} 绝不允许出现"
    return f"{cond}{when} → {timing} {right}"


# ------------------------------------------------------------- 汇总 --------
def rule_counts(records: list[dict]) -> dict:
    c = {k: 0 for k in RULE_STATES}
    legacy = 0
    for r in records or []:
        st = r.get("state")
        if st in c:
            c[st] += 1
        if r.get("legacy_derived"):
            legacy += 1
    return {
        "rules_total": len(records or []),
        "rules_executed": c[EXECUTED_PASS] + c[EXECUTED_FAIL],
        "rules_passed": c[EXECUTED_PASS],
        "rules_failed": c[EXECUTED_FAIL],
        "rules_unparseable": c[UNPARSEABLE],
        "rules_uncovered": c[UNCOVERED],
        "rules_legacy": legacy,
    }


def rules_line(records: list[dict]) -> str:
    """给模型/人看的一句话规则摘要。禁止在有 unparseable/uncovered 时说「仿真通过」。"""
    c = rule_counts(records)
    parts = [
        f"共 {c['rules_total']} 条规则",
        f"已执行且通过 {c['rules_passed']}",
        f"已执行但失败 {c['rules_failed']}",
        f"无法解析 {c['rules_unparseable']}",
        f"未覆盖 {c['rules_uncovered']}",
    ]
    if c["rules_legacy"]:
        parts.append(f"旧散文口径 {c['rules_legacy']}（建议迁移结构化）")
    return "规则判定：" + "，".join(parts)


def has_blocking_rule_state(records: list[dict]) -> bool:
    return any(r.get("state") in (UNPARSEABLE, UNCOVERED) for r in records or [])


# --------------------------------------------------------- 整次结论 --------
def decide_verdict(
    *,
    rules: list[dict],
    scenes: dict,
    validate_ok: bool | None,
    consistency_ok: bool | None,
    consistency_error: str | None = None,
    compiler: dict | None = None,
    agent_ok: bool = True,
    degraded: bool = False,
    spec_error: str | None = None,
    expected_rule_count: int | None = None,
    subject_sha256: str | None = None,
    strength: str = "mutation",
) -> dict:
    """整次三态。返回 {"verdict", "reasons"}；reasons 是可读的原因列表。

    汇总规则（改进方案 3.3，写死在这里，工具层和收尾层共用）：
        if any(rule.state == executed_fail): FAIL
        elif any(rule.state in (unparseable, uncovered)): UNDETERMINED
        elif compiler_missing or tests_missing_for_safety_rules: UNDETERMINED
        elif all(executed_pass) and scenes_ok and mutants_ok and validate_ok and consistent: PASS
        else: UNDETERMINED

    expected_rule_count：规格里声明的规则条数。传了就必须与 rules 实际条数相等，
    否则未判定 —— 防止「空规则集得通过」这条漏洞（曾经 rules=[] 直接返回 pass）。
    """
    reasons: list[str] = []
    if degraded:
        return {"verdict": UNDETERMINED, "reasons": ["degraded_replay:运行超时，本次为录播回放，未验证"]}
    if spec_error:
        return {"verdict": UNDETERMINED, "reasons": [f"spec_unreadable:{spec_error}"]}

    # 规则条数对不上：判定器没把规格里的规则全交出来，不能得出任何结论
    if expected_rule_count is not None and len(rules or []) != int(expected_rule_count):
        return {
            "verdict": UNDETERMINED,
            "reasons": [
                f"rules_count_mismatch:规格声明 {int(expected_rule_count)} 条，判定器交回 {len(rules or [])} 条"
            ],
        }
    # 任何空规则集一律未判定（包括 expected_rule_count=0 的空真边界）
    if not rules:
        return {"verdict": UNDETERMINED, "reasons": ["rules_empty:空规则集不能判通过（至少需 1 条已执行通过的规则）"]}

    # 阶段 1.1：若指定 subject_sha256，所有规则记录和场景结果必须与被判对象哈希一致
    if subject_sha256:
        for r in rules or []:
            if isinstance(r, dict):
                r_sha = r.get("source_sha256")
                if r_sha and r_sha != subject_sha256:
                    return {
                        "verdict": UNDETERMINED,
                        "reasons": [f"evidence_mismatch:规则 {r.get('name')} 哈希与 Subject 不一致"],
                    }
        for sr in (scenes or {}).get("results") or []:
            if isinstance(sr, dict):
                sr_sha = sr.get("source_sha256")
                if sr_sha and sr_sha != subject_sha256:
                    return {
                        "verdict": UNDETERMINED,
                        "reasons": [f"evidence_mismatch:用例 {sr.get('name')} 哈希与 Subject 不一致"],
                    }

    for r in rules or []:
        if not isinstance(r, dict):
            reasons.append("rule_invalid_entry")
            continue
        if r.get("state") == EXECUTED_FAIL or r.get("fails"):
            reasons.append(f"rule_failed:{r.get('name')}")
    if reasons:
        return {"verdict": FAIL, "reasons": reasons}

    # 白名单好状态：除 executed_pass 以外的任何状态（unparseable/uncovered/None/未知字符串）一律未判定
    for r in rules or []:
        st = r.get("state")
        if st == UNPARSEABLE:
            reasons.append(f"rule_unparseable:{r.get('name')}")
        elif st == UNCOVERED:
            reasons.append(f"rule_uncovered:{r.get('name')}")
        elif st != EXECUTED_PASS:
            reasons.append(f"rule_unknown_state:{r.get('name')}:{st!r}")
    if reasons:
        return {"verdict": UNDETERMINED, "reasons": reasons}

    comp = compiler or {}
    if not comp.get("ok") or comp.get("pointer") or comp.get("compiler_lfs_pointer"):
        reasons.append(f"compiler_unavailable:{comp.get('reason') or 'missing'}")
    elif not comp.get("sha256"):
        reasons.append("compiler_hash_missing:编译器 sha256 未记录")

    sc = scenes or {}
    if not sc.get("ran"):
        reasons.append(f"tests_missing:{sc.get('reason') or '未执行场景用例'}")
    else:
        sc_results = sc.get("results")
        if not isinstance(sc_results, list) or not sc_results:
            reasons.append("tests_empty:场景用例结果为空")
        else:
            bad = [r for r in sc_results if r.get("verdict") != "pass"]
            for r in bad:
                reasons.append(f"scene_{r.get('verdict')}:{r.get('name')}")
            if strength == "mutation":
                weak = [r for r in sc_results if r.get("verdict") == "pass" and not (r.get("killed") or 0)]
                for r in weak:
                    reasons.append(f"mutant_weak:{r.get('name')}")
        if strength == "mutation":
            mut = sc.get("mutants") or {}
            tried_raw = mut.get("tried")
            killed_raw = mut.get("killed")
            valid_tried = isinstance(tried_raw, int) and not isinstance(tried_raw, bool)
            valid_killed = isinstance(killed_raw, int) and not isinstance(killed_raw, bool)
            if not valid_tried or not valid_killed:
                reasons.append("mutants_invalid:变异统计缺失或非整数（拒绝按 0 或假通过处理）")
            elif tried_raw <= 0:
                reasons.append("mutants_not_tried:无法生成变异，用例判别力未验证")
            elif killed_raw <= 0:
                reasons.append("mutants_all_survived:变异全灭")

    if validate_ok is not True:
        reasons.append("validate_failed" if validate_ok is False else "validate_missing")
    if consistency_ok is not True:
        reasons.append(
            f"consistency_failed:{consistency_error or '点表与代码不一致'}"
            if consistency_ok is False
            else "consistency_missing"
        )
    if agent_ok is not True:
        reasons.append("agent_not_finished")

    if reasons:
        return {"verdict": UNDETERMINED, "reasons": reasons}
    return {"verdict": PASS, "reasons": ["all_rules_executed_pass", "scenes_all_pass", "mutants_killed"]}


# ------------------------------------------------------------ 验收包 -------
def sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with Path(path).open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def new_run_id(project_id: str, started: float | None = None) -> str:
    t = time.gmtime(started if started is not None else time.time())
    tail = secrets.token_hex(6)
    return f"{time.strftime('%Y%m%dT%H%M%SZ', t)}-{project_id}-{tail}"


def build_acceptance(
    *,
    run_id: str,
    project_id: str,
    started_at: str,
    finished_at: str,
    verdict: str,
    verdict_reason: list[str],
    artifacts: dict,
    rules: list[dict],
    scenes: dict,
    consistency: dict,
    validate: dict,
    agent: dict,
    expected_rule_count: int | None = None,
    model: dict | None = None,
    vertical: dict | None = None,
) -> dict:
    """字段级结构照改进方案第 4 章；model/vertical 照平台化方案 4.11（验收包 v2）。"""
    pkg = {
        "acceptance_version": ACCEPTANCE_VERSION,
        "run_id": run_id,
        "project_id": project_id,
        "started_at": started_at,
        "finished_at": finished_at,
        "verdict": verdict,
        "verdict_cn": VERDICT_CN.get(verdict, verdict),
        "verdict_reason": list(verdict_reason),
        "artifacts": artifacts,
        "rules": rules,
        "rules_summary": rule_counts(rules),
        "rules_declared": expected_rule_count,
        "scenes": scenes,
        "mutants": scenes.get("mutants") or {"ran": False, "killed": 0, "tried": 0},
        "consistency": consistency,
        "validate": validate,
        "agent": agent,
    }
    if model is not None:
        pkg["model"] = model
    if vertical is not None:
        pkg["vertical"] = vertical
    # content_sha256：整包哈希（不含自身），写入后不可修改
    body = {k: v for k, v in pkg.items() if k != "content_sha256"}
    pkg["content_sha256"] = sha256_text(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str))
    return pkg


def write_acceptance(root: Path, pkg: dict) -> Path:
    """落盘 out/runs/<run_id>/acceptance.json（只追加，拒绝覆盖既有验收包）。"""
    d = Path(root) / "out" / "runs" / pkg["run_id"]
    d.mkdir(parents=True, exist_ok=True)
    p = d / "acceptance.json"
    text = json.dumps(pkg, ensure_ascii=False, indent=2)
    with p.open("x", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    return p


def load_acceptance(root: Path, run_id: str) -> dict | None:
    p = Path(root) / "out" / "runs" / run_id / "acceptance.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def latest_acceptance(root: Path, project_id: str | None = None) -> dict | None:
    base = Path(root) / "out" / "runs"
    if not base.is_dir():
        return None
    best: tuple[float, dict] | None = None
    for d in base.iterdir():
        if not d.is_dir():
            continue
        p = d / "acceptance.json"
        if not p.exists():
            continue
        try:
            pkg = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if project_id and pkg.get("project_id") != project_id:
            continue
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if best is None or mt > best[0]:
            best = (mt, pkg)
    return best[1] if best else None
