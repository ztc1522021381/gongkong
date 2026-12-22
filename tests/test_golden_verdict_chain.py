"""判定链金样例（平台化方案阶段 0）。

为什么需要
----------
平台化要搬代码、换框架、拆模块。每搬一次都可能悄悄改掉「通过」的含义。
金样例的作用是**把现有判定链的输出冻结下来**，之后任何阶段都必须让它们原样通过。

做法：不依赖编译器（纯 Python），对四个项目的每条规则喂三种轨迹
    满足（触发条件成立且期望满足）  → executed_pass
    违反（触发条件成立但期望不满足）→ executed_fail
    未触发（触发条件从未成立）      → uncovered
并冻结每种情形下的规则四态与整次三态。

更新金样例的唯一正当理由：判定口径**故意**改了（改 verdict.py / points.py 的语义），
而且必须同时改这里的期望值并在提交信息里写明原因。
「测试红了就改期望」等于把护栏拆掉。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import points
import registry
import verdict as V

HERE = Path(__file__).resolve().parent
GOLDEN_DIR = HERE / "golden"

# 四个项目的规则总数（interlocks + safety），金样例按这个数校验
EXPECTED_RULE_COUNTS = {"q1": 4, "q2": 4, "q3": 6, "水罐液位控制": 5}


def _minimal_spec(pid: str) -> dict:
    """取项目 spec 的规则部分，去掉与判定无关的字段，让金样例稳定。

    points 要带上 type：判定器对 REAL 与 BOOL 的取值做不同处理，
    只给 tag 会让 AI 类规则的轨迹构造算错。
    """
    spec = registry.load_spec(pid)
    return {
        "id": pid,
        "state_var": spec.get("state_var", "state"),
        "scan_ms": spec.get("scan_ms", 10),
        "points": [{"tag": p.get("tag"), "type": p.get("type")} for p in spec.get("points") or []],
        "interlocks": spec.get("interlocks") or [],
        "safety": spec.get("safety") or [],
    }


def _trace(rows: list[dict]) -> list[dict]:
    return [{"cycle": i + 1, "state": r} for i, r in enumerate(rows)]


def _stimulate(rule: dict, spec: dict, mode: str) -> list[dict]:
    """按规则的触发条件造一条轨迹。

    mode = satisfy  触发条件成立，期望满足
    mode = violate  触发条件成立，期望不满足
    mode = silent   触发条件从不成立

    构造方式：第 1 周期不触发（造出上升沿），之后每周期都触发并带上期望值。
    next_cycle 在上升沿的下一周期检查，same_cycle 每周期都检查 —— 两种都要求
    「触发期间的每个周期都带上期望值」，所以 hit 行必须自带期望。
    """
    sv = spec.get("state_var", "state")
    trig = rule.get("trigger") or {}
    conds = trig.get("all_of") or trig.get("any_of") or []
    exp = (rule.get("expect") or {}).get("all_of") or []
    hold_ms = int(trig.get("hold_ms") or 0)
    scan_ms = int(spec.get("scan_ms") or 10)
    need = max(3, (hold_ms // scan_ms) + 3) if hold_ms else 4

    scope = rule.get("scope") or {"type": "any"}
    state_val = 0
    if scope.get("type") == "state_eq":
        state_val = int(scope.get("state") or 0)
    elif scope.get("type") == "state_range":
        state_val = int(scope.get("lo") or 0)

    def _hit_value(op, val):
        """让单个条件刚好成立的取值。

        不能直接用规则里的 value：`> 530` 喂 530 并不成立，`>= 530` 喂 530 才成立。
        """
        if not isinstance(val, (int, float)):
            return 1
        if op == "=":
            return val
        if op == "<>":
            return val + 1
        if op == ">":
            return val + 1
        if op == ">=":
            return val
        if op == "<":
            return val - 1
        return val  # <=

    def _not_hit_value(op, val):
        """让单个条件不成立的取值。"""
        if not isinstance(val, (int, float)):
            return 1
        if op == "=":
            return val + 1
        if op == "<>":
            return val
        if op in (">", ">="):
            return val - 1
        return val + 1  # < 或 <=

    def _apply_expect(st: dict, satisfy: bool) -> None:
        for i, c in enumerate(exp):
            want = c.get("value")
            if not satisfy and i == 0 and isinstance(want, (int, float)):
                st[c["tag"]] = 1 - int(want)  # 只把第一个期望点置反，足以判违反
            else:
                st[c["tag"]] = want

    def base() -> dict:
        """触发条件不成立、期望也无所谓的周期。"""
        st: dict = {sv: state_val}
        for c in conds:
            st[c["tag"]] = _not_hit_value(c.get("op"), c.get("value"))
        for c in exp:
            st.setdefault(c["tag"], 0)
        return st

    def hit(satisfy: bool) -> dict:
        """触发条件成立，期望按 satisfy 决定满足还是违反。"""
        st = {sv: state_val}
        for c in conds:
            st[c["tag"]] = _hit_value(c.get("op"), c.get("value"))
        _apply_expect(st, satisfy)
        return st

    if mode == "silent":
        return _trace([base() for _ in range(3)])
    if mode == "satisfy":
        return _trace([base()] + [hit(True) for _ in range(need)])
    return _trace([base()] + [hit(False) for _ in range(need)])


def _expected_state(rule: dict, mode: str) -> str:
    if mode == "silent":
        return V.UNCOVERED
    if mode == "violate":
        return V.EXECUTED_FAIL
    if rule.get("kind") == "safety":
        return V.EXECUTED_FAIL  # 安全规则：条件成立本身即违规
    return V.EXECUTED_PASS


@pytest.mark.parametrize("pid", sorted(EXPECTED_RULE_COUNTS))
def test_rule_count_frozen(pid):
    """规则条数是金样例的一部分：少一条、多一条都说明规格或判定器变了。"""
    spec = _minimal_spec(pid)
    n = len(spec["interlocks"]) + len(spec["safety"])
    assert n == EXPECTED_RULE_COUNTS[pid], f"{pid} 规则条数从 {EXPECTED_RULE_COUNTS[pid]} 变成 {n}"


@pytest.mark.parametrize("pid", sorted(EXPECTED_RULE_COUNTS))
@pytest.mark.parametrize("mode", ["satisfy", "violate", "silent"])
def test_every_rule_three_trajectories(pid, mode):
    """每条规则喂三种轨迹，状态必须与冻结的期望一致。"""
    spec = _minimal_spec(pid)
    rules = [(r, "interlock") for r in spec["interlocks"]] + [(r, "safety") for r in spec["safety"]]
    assert rules, f"{pid} 没有规则"
    for rule, kind in rules:
        rule = dict(rule)
        rule.setdefault("kind", kind)
        trace = _stimulate(rule, spec, mode)
        recs = points.rule_records(trace, spec)
        rec = next((r for r in recs if r["name"] == rule.get("name")), None)
        assert rec is not None, f"{pid}/{rule.get('name')} 没有交回规则记录"
        want = _expected_state(rule, mode)
        assert rec["state"] == want, (
            f"{pid}/{rule.get('name')} mode={mode} 期望 {want} 实际 {rec['state']} "
            f"（parse_error={rec.get('parse_error')} note={rec.get('note')}）"
        )


@pytest.mark.parametrize("pid", sorted(EXPECTED_RULE_COUNTS))
def test_whole_verdict_three_trajectories(pid):
    """整次三态：全满足→pass（其它条件齐备时）；有违反→fail；未触发→undetermined。"""
    spec = _minimal_spec(pid)
    rules = [(r, "interlock") for r in spec["interlocks"]] + [(r, "safety") for r in spec["safety"]]
    n = len(rules)
    good_scenes = {
        "ran": True,
        "results": [{"name": "t", "verdict": "pass", "killed": 3}],
        "mutants": {"ran": True, "killed": 3, "tried": 5},
    }
    comp = {"ok": True, "sha256": "ab" * 32}

    # 全满足
    _trace([{}])
    recs_pass = []
    for rule, kind in rules:
        rule = dict(rule)
        rule.setdefault("kind", kind)
        t = _stimulate(rule, spec, "satisfy")
        recs_pass.append(next(r for r in points.rule_records(t, spec) if r["name"] == rule.get("name")))
    d = V.decide_verdict(
        rules=recs_pass, scenes=good_scenes, validate_ok=True, consistency_ok=True, compiler=comp, expected_rule_count=n
    )
    assert d["verdict"] == V.PASS, f"{pid} 全满足应 pass，实际 {d['verdict']} {d['reasons']}"

    # 任一违反 → fail
    for rule, kind in rules:
        rule = dict(rule)
        rule.setdefault("kind", kind)
        t = _stimulate(rule, spec, "violate")
        bad = next(r for r in points.rule_records(t, spec) if r["name"] == rule.get("name"))
        mixed = [r for r in recs_pass if r["name"] != rule.get("name")] + [bad]
        d = V.decide_verdict(
            rules=mixed, scenes=good_scenes, validate_ok=True, consistency_ok=True, compiler=comp, expected_rule_count=n
        )
        assert d["verdict"] == V.FAIL, f"{pid}/{rule.get('name')} 违反应 fail，实际 {d['verdict']}"

    # 任一未触发 → undetermined
    for rule, kind in rules:
        rule = dict(rule)
        rule.setdefault("kind", kind)
        t = _stimulate(rule, spec, "silent")
        silent = next(r for r in points.rule_records(t, spec) if r["name"] == rule.get("name"))
        mixed = [r for r in recs_pass if r["name"] != rule.get("name")] + [silent]
        d = V.decide_verdict(
            rules=mixed, scenes=good_scenes, validate_ok=True, consistency_ok=True, compiler=comp, expected_rule_count=n
        )
        assert d["verdict"] == V.UNDETERMINED, f"{pid}/{rule.get('name')} 未触发应 undetermined"


def test_no_stimulus_run_is_never_pass():
    """底线：一条规则都不激励，整次必须未判定，不能是 pass。"""
    for pid in sorted(EXPECTED_RULE_COUNTS):
        spec = _minimal_spec(pid)
        n = len(spec["interlocks"]) + len(spec["safety"])
        # 空轨迹：没有任何触发条件成立
        recs = points.rule_records(_trace([{}]), spec)
        d = V.decide_verdict(
            rules=recs,
            scenes={
                "ran": True,
                "results": [{"name": "t", "verdict": "pass", "killed": 3}],
                "mutants": {"ran": True, "killed": 3, "tried": 5},
            },
            validate_ok=True,
            consistency_ok=True,
            compiler={"ok": True, "sha256": "ab" * 32},
            expected_rule_count=n,
        )
        assert d["verdict"] == V.UNDETERMINED, f"{pid} 空轨迹必须未判定，实际 {d['verdict']}"


def test_rule_count_mismatch_is_undetermined():
    """判定器交回的条数与规格声明不符 → 未判定（防止「少交几条就得通过」）。"""
    d = V.decide_verdict(
        rules=[{"name": "r1", "state": V.EXECUTED_PASS}],
        scenes={
            "ran": True,
            "results": [{"name": "t", "verdict": "pass", "killed": 3}],
            "mutants": {"ran": True, "killed": 3, "tried": 5},
        },
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": True, "sha256": "ab" * 32},
        expected_rule_count=4,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("rules_count_mismatch" in r for r in d["reasons"])


def test_empty_rules_with_declared_rules_is_undetermined():
    """空规则集 + 规格声明有规则 → 未判定（这条曾经直接返回 pass）。"""
    d = V.decide_verdict(
        rules=[],
        scenes={
            "ran": True,
            "results": [{"name": "t", "verdict": "pass", "killed": 3}],
            "mutants": {"ran": True, "killed": 3, "tried": 5},
        },
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": True, "sha256": "ab" * 32},
        expected_rule_count=4,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("rules_empty" in r or "rules_count_mismatch" in r for r in d["reasons"])


def test_golden_snapshot_file_is_current():
    """金样例快照文件存在且与当前判定器/规格逐规则一致（R12：升级为完整规则快照比对）。"""
    import registry as _reg

    snap = GOLDEN_DIR / "verdict_chain.json"
    assert snap.exists(), "金样例快照不存在：跑 python tools/freeze_golden.py 生成"
    frozen = json.loads(snap.read_text(encoding="utf-8"))
    assert frozen["acceptance_version"] == V.ACCEPTANCE_VERSION, (
        f"金样例 acceptance_version 过期：{frozen['acceptance_version']} != {V.ACCEPTANCE_VERSION}"
    )
    assert frozen["rule_states"] == list(V.RULE_STATES)
    assert frozen["verdicts"] == list(V.VERDICTS)
    for pid, expect in EXPECTED_RULE_COUNTS.items():
        assert frozen["rule_counts"][pid] == expect, f"{pid} 快照里的规则条数与金样例不一致"
        spec = _reg.load_spec(pid)
        il = spec.get("interlocks") or []
        sf = spec.get("safety") or []
        cur_rules = [
            {
                "name": r.get("name"),
                "kind": "interlock",
                "scope": (r.get("scope") or {}).get("type", "any"),
                "timing": (r.get("expect") or {}).get("timing"),
                "hold_ms": (r.get("trigger") or {}).get("hold_ms", 0),
                "trigger_mode": "any_of" if "any_of" in (r.get("trigger") or {}) else "all_of",
                "structured": bool(r.get("trigger")),
            }
            for r in il
        ] + [{"name": r.get("name"), "kind": "safety", "structured": bool(r.get("trigger"))} for r in sf]
        assert frozen["rules"][pid] == cur_rules, f"{pid} 逐规则快照与当前 spec 不一致"


def test_single_source_of_pass_definition():
    """全仓只有一处「通过」定义：verdict.decide_verdict。

    检查其它入口不再自己算通过：
      - eval.py 读 simulate_st 返回的 verdict
      - dsh-plugin/engine/bridge.py 用 verdict.decide_verdict
    """
    import re

    root = HERE.parent
    bridge = (root / "dsh-plugin" / "engine" / "bridge.py").read_text(encoding="utf-8")
    assert "decide_verdict" in bridge, "dsh-plugin 必须调用统一判定"
    # 只看代码行，跳过 docstring（说明文字里会引用旧的写法）
    code = "\n".join(ln for ln in bridge.splitlines() if not ln.lstrip().startswith(("#", '"', "'")))
    assert not re.search(r'"passed"\s*:\s*not\s+violations', code), "dsh-plugin 不许再用 not violations 当通过"
    ev = (root / "eval.py").read_text(encoding="utf-8")
    assert "V.PASS" in ev and "verdict" in ev, "eval.py 必须读统一三态"
    ev_code = "\n".join(ln for ln in ev.splitlines() if not ln.lstrip().startswith(("#", '"', "'")))
    assert "passed = last_ok and not error" not in ev_code, "eval.py 不许自己算通过"
