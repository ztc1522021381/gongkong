"""嵌入式方向验收器。

判据（架构方案 7.1）：
    编译失败 或 测试失败                      → 未通过
    需求没有对应测试 / 模拟器缺所需外设模型     → 未判定
    编译通过 + 静态检查无高危 + 每条需求对应的测试在模拟器里通过 → 通过

与 PLC 方向的关键差异
--------------------
PLC 的「规则」是联锁（条件 → 期望），触发条件由测试注入的激励决定；
嵌入式的「规则」是**需求**（一句话），每条需求必须有对应的单元测试。

所以规则四态在嵌入式方向的含义是：
    executed_pass  这条需求有测试，测试在模拟器里通过
    executed_fail  这条需求有测试，测试失败
    unparseable    需求文本无法解析，或引用的测试文件不存在
    uncovered      这条需求没有任何测试覆盖

平台硬规则：结论只能由本文件给出，任何入口（网页/API/MCP/评测）都只能读验收包。
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import verdict as V  # noqa: E402

ID = "embedded"

# 静态检查的高危级别：这些必须修，不修就是未通过
BLOCKING_STATIC = ("error",)
# 警告级别：只记录，不影响结论
ADVISORY_STATIC = ("warning", "style", "performance", "portability", "information")


def requirement_records(requirements: list[dict], tests: list[dict], run_aborted: bool = False) -> list[dict]:
    """需求 → 规则四态记录。

    requirements: [{"id": "REQ-1", "text": "PA5 每 500ms 翻转一次", "test_ids": ["test_blink"]}]
    tests: [{"id": "test_blink", "name": "...", "passed": True, "skipped": False,
             "reason": "", "peripheral": "gpio"}]
    run_aborted: 测试进程中途被杀（SIGHUP / 超时 / 崩溃）。这时输出里可能只有
        一部分测试 —— 没出现的测试算「未执行」而不是「不存在」，否则会把
        「有测试失败」误判成「需求无法解析」。
    """
    by_id_all: dict[str, list[dict]] = {}
    for t in tests or []:
        tid_k = t.get("id")
        by_id_all.setdefault(tid_k, []).append(t)
    dup_ids = {k for k, v in by_id_all.items() if k and len(v) > 1}
    out: list[dict] = []
    for req in requirements or []:
        rid = req.get("id") or req.get("text", "")[:24] or "(未命名需求)"
        text = req.get("text", "")
        tids = [t for t in (req.get("test_ids") or []) if t]
        rec = {
            "id": f"{ID}/requirement/{rid}",
            "kind": "requirement",
            "name": rid,
            "when": "any",
            "source_rule": text,
            "structured": {"requirement": text, "test_ids": tids},
            "state": V.UNPARSEABLE,
            "parse_error": None,
            "trigger_seen_cycles": [],
            "expect_checked": False,
            "fails": [],
            "checks": [],
            "stimulus_test_ids": list(tids),
            "points": [],
            "action": req.get("action", ""),
            "severity": "requirement",
            "legacy_derived": False,
        }
        if not text:
            rec["parse_error"] = "需求没有文本"
            out.append(rec)
            continue
        if not tids:
            rec["state"] = V.UNCOVERED
            rec["note"] = "这条需求没有任何单元测试覆盖"
            out.append(rec)
            continue
        missing = [t for t in tids if t not in by_id_all]
        if missing and not run_aborted:
            # 正常运行但测试不存在：配置错误，说清楚
            rec["state"] = V.UNPARSEABLE
            rec["parse_error"] = f"引用的测试不存在：{', '.join(missing)}"
            out.append(rec)
            continue

        linked = [item for t in tids if t in by_id_all for item in by_id_all[t]]
        linked_dups = sorted(t for t in tids if t in dup_ids)
        dup_note = f"重复测试 id：{', '.join(linked_dups)}" if linked_dups else ""
        skipped = [t for t in linked if t.get("skipped")]
        if skipped:
            # 测试被跳过：模拟器缺外设模型或条件不满足 → 未判定，不是通过
            rec["state"] = V.UNCOVERED
            rec["note"] = "测试被跳过：" + "；".join(f"{t.get('id')}（{t.get('reason') or '无原因'}）" for t in skipped)
            if dup_note:
                rec["note"] += f"；{dup_note}"
            rec["trigger_seen_cycles"] = [t.get("id") for t in linked]
            out.append(rec)
            continue
        failed = [t for t in linked if not t.get("passed")]
        rec["trigger_seen_cycles"] = [t.get("id") for t in linked]
        rec["expect_checked"] = True
        if failed:
            # 已抓到失败：优先记失败（同名测试有一次失败就算失败，阶段 1.2）。
            rec["state"] = V.EXECUTED_FAIL
            rec["fails"] = [
                {"tag": t.get("id"), "expected": "测试通过", "actual": t.get("reason") or "测试失败"} for t in failed
            ]
            rec["checks"] = [
                {"cycle": None, "trigger": {"tag": "test", "value": t.get("id")}, "fails": rec["fails"]} for t in failed
            ]
            notes: list[str] = []
            if dup_note:
                notes.append(dup_note)
            if missing:
                notes.append(f"另有测试因运行中途终止没有执行：{', '.join(missing)}")
            if notes:
                rec["note"] = "；".join(notes)
            out.append(rec)
            continue
        if missing:
            # 运行中途断了：这些测试没跑到 → 未覆盖（不是通过）
            rec["state"] = V.UNCOVERED
            rec["note"] = f"测试运行中途终止，这些测试没有执行：{', '.join(missing)}"
            if dup_note:
                rec["note"] += f"；{dup_note}"
            out.append(rec)
            continue
        rec["state"] = V.EXECUTED_PASS
        if dup_note:
            rec["note"] = dup_note
        rec["checks"] = [{"cycle": None, "trigger": {"tag": "test", "value": t.get("id")}, "fails": []} for t in linked]
        out.append(rec)
    return out


def _scenes_for_verdict(scenes: dict) -> dict:
    """把嵌入式的「单元测试结果」映射成 decide_verdict 认识的 scenes 结构。

    decide_verdict 的 scenes 语义是 PLC 的场景用例 + 变异自检：
        ran          跑过没有
        results[]    每条要有 verdict=='pass' 且 killed>0（否则判「判别力弱」）
        mutants      tried>0 且 killed>0（否则判「变异全灭 / 没试」）

    嵌入式没有「变异」这回事 —— 判别力由「需求必须有对应测试」保证。
    所以这里把每条需求的测试结果当作一条场景用例，
    killed 用「该需求关联的测试数」顶替（表示这条需求确实被测到了）。
    """
    sc = scenes or {}
    results = []
    for t in sc.get("results") or []:
        if not isinstance(t, dict):
            continue
        results.append(
            {
                "name": t.get("id") or t.get("name") or "?",
                "verdict": "pass" if t.get("passed") else "fail",
                "killed": 1 if t.get("passed") else 0,
            }
        )
    # 没给 results 时，从 requirements 记录里推（tools.test 会传 rules）
    if not results and sc.get("requirement_records"):
        for r in sc["requirement_records"]:
            if r.get("state") == V.EXECUTED_PASS:
                results.append({"name": r.get("name"), "verdict": "pass", "killed": 1})
            elif r.get("state") == V.EXECUTED_FAIL:
                results.append({"name": r.get("name"), "verdict": "fail", "killed": 0})
    # 阶段 1.2：不再用“通过的测试数”冒充变异数，如实标明判别力来自需求测试
    return {
        "ran": bool(sc.get("ran")),
        "reason": sc.get("reason") or "",
        "results": results,
        "strength": "requirement_tests",
        "mutants": {
            "ran": False,
            "killed": 0,
            "tried": 0,
            "note": "判别力来自需求测试，没有做变异",
        },
    }


def decide(
    *,
    rules: list[dict],
    scenes: dict,
    validate_ok: bool | None,
    consistency_ok: bool | None,
    compiler: dict,
    static_findings: list[dict] | None = None,
    static_ran: bool = True,
    requirements_declared: int | None = None,
    timeout: bool = False,
    **_: object,
) -> dict:
    """嵌入式方向的三态结论。

    scenes 在嵌入式方向是「单元测试结果 + 模拟器外设覆盖」：
    缺所需外设模型 → 未判定。
    static_findings 里的 error 级别问题直接判未通过（编译通过不等于代码安全）。
    """
    if timeout:
        return {"verdict": V.UNDETERMINED, "reasons": ["run_timeout:运行超时，本次没有结论"]}

    reasons: list[str] = []
    if validate_ok is False:
        reasons.append("build_failed:编译失败")

    blocking = [f for f in (static_findings or []) if f.get("severity") in BLOCKING_STATIC]
    for f in blocking[:10]:
        reasons.append(f"static_blocking:{f.get('file', '?')}:{f.get('line', '?')}:{f.get('id', '?')}")

    # 已经有测试明确失败：不管后面有没有跑完，结论就是未通过。
    # 这条必须放在「缺外设」「零需求」之前 —— 已经抓到违约时不能再被稀释成未判定。
    failed = [r for r in (rules or []) if r.get("state") == V.EXECUTED_FAIL]
    for r in failed[:10]:
        reasons.append(f"test_failed:{r.get('name')}")

    if reasons:
        return {"verdict": V.FAIL, "reasons": reasons}

    # 模拟器缺外设模型：必须未判定（不是通过）
    missing_periph = (scenes or {}).get("missing_peripherals") or []
    if missing_periph:
        return {
            "verdict": V.UNDETERMINED,
            "reasons": [f"peripheral_model_missing:模拟器缺少外设模型 {', '.join(missing_periph)}"],
        }

    # 没有声明需求：不能说「每条需求都被覆盖」—— 这是空真。
    # 与 PLC 侧「空规则集不得通过」是同一类漏洞，阶段 0 已修过，这里同样要堵。
    declared = int(requirements_declared or 0)
    if declared == 0:
        return {
            "verdict": V.UNDETERMINED,
            "reasons": [
                "requirements_missing:项目没有声明需求（requirements.json 缺或为空）。"
                "「每条需求都有通过的测试」在零需求时是空真，不能当成通过。"
                "请先写 requirements.json 声明需求与对应测试。"
            ],
        }

    if not static_ran:
        return {
            "verdict": V.UNDETERMINED,
            "reasons": ["static_check_missing:静态检查未执行，不能判通过"],
        }

    base = V.decide_verdict(
        rules=rules,
        scenes=_scenes_for_verdict(scenes),
        validate_ok=validate_ok,
        consistency_ok=consistency_ok,
        compiler=compiler,
        expected_rule_count=requirements_declared,
        strength="requirement_tests",
    )
    if base["verdict"] == V.FAIL:
        return base
    if base["verdict"] == V.UNDETERMINED:
        return base
    advisory = [f for f in (static_findings or []) if f.get("severity") in ADVISORY_STATIC]
    extra = ["all_requirements_covered_and_passed", "static_no_blocking"]
    if advisory:
        extra.append(f"static_advisory:{len(advisory)} 条警告（不影响结论）")
    return {"verdict": V.PASS, "reasons": extra}


def build_package(**kw) -> dict:
    kw.setdefault("vertical", {"id": ID, "pack_version": "1.0.0"})
    return V.build_acceptance(**kw)
