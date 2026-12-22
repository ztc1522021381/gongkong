"""单元测试：嵌入式方向工具与验收器（不需要真实工具链）。

覆盖：
  - 输出解析（pio test 的两种格式、gcc 诊断、cppcheck 发现）
  - 需求四态判定
  - 三态结论（编译失败/测试失败/无测试/缺外设/全通过）
  - 寄存器查询不编造地址
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import verdict as V  # noqa: E402


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    try:
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop(name, None)
    return m


T = _load("emb_tools_test", "directions/embedded/tools.py")
J = _load("emb_judge_test", "directions/embedded/judge.py")


# ------------------------------------------------------------ 输出解析 -----
def test_parse_pio_test_bracket_format():
    """PlatformIO 6.x 实际格式：file.c:15: test_name\t[PASSED]"""
    text = (
        "Testing...\n"
        "test/test_app.c:15: test_add_basic\t[PASSED]\n"
        "test/test_app.c:16: test_add_zero\t[PASSED]\n"
        "test/test_app.c:17: test_overflow\t[FAILED]\n"
        "test/test_app.c:18: test_skipped\t[SKIPPED]\n"
    )
    tests = T._parse_pio_test(text)
    assert len(tests) == 4
    assert [t["id"] for t in tests] == ["test_add_basic", "test_add_zero", "test_overflow", "test_skipped"]
    assert tests[0]["passed"] is True and tests[0]["skipped"] is False
    assert tests[2]["passed"] is False and tests[2]["skipped"] is False
    assert tests[3]["passed"] is False and tests[3]["skipped"] is True
    assert tests[0]["file"] == "test/test_app.c" and tests[0]["line"] == 15


def test_parse_pio_test_bare_format():
    """Unity 裸格式：file.c:15:test_name  PASS"""
    text = "test/a.c:9:test_x  PASS\ntest/a.c:10:test_y  FAIL\ntest/a.c:11:test_z  SKIP  no model\n"
    tests = T._parse_pio_test(text)
    assert len(tests) == 3
    assert tests[0]["passed"] is True
    assert tests[1]["passed"] is False and tests[1]["skipped"] is False
    assert tests[2]["skipped"] is True and "no model" in tests[2]["reason"]


def test_parse_pio_test_failure_with_assert_message():
    """失败时名字后带断言消息：file.c:6: test_bad: Expected 0 Was 1\t[FAILED]"""
    text = "test/test_fail.c:9: test_ok\t[PASSED]\ntest/test_fail.c:6: test_bad: Expected 0 Was 1\t[FAILED]\n"
    tests = T._parse_pio_test(text)
    assert len(tests) == 2
    assert tests[0]["passed"] is True
    assert tests[1]["passed"] is False
    assert tests[1]["raw_status"] == "FAILED"
    assert "Expected 0 Was 1" in tests[1]["reason"]


def test_requirement_aborted_run_missing_test_is_uncovered():
    """运行中途被杀时，没跑到的测试算「未执行」，不是「不存在」。

    否则会把「有测试失败」误判成「需求无法解析」，把未通过稀释成未判定。
    """
    reqs = [{"id": "R1", "text": "x", "test_ids": ["t_ran", "t_not_ran"]}]
    tests = [{"id": "t_ran", "passed": False, "skipped": False, "reason": "Expected 0 Was 1"}]
    recs = J.requirement_records(reqs, tests, run_aborted=True)
    # 已抓到的失败优先，不能被「没跑完」稀释
    assert recs[0]["state"] == V.EXECUTED_FAIL
    assert recs[0]["fails"][0]["tag"] == "t_ran"
    assert "t_not_ran" in (recs[0].get("note") or "")


def test_requirement_aborted_run_all_passed_missing_one():
    """跑到的都通过、但有测试没跑到 → 未覆盖（不是通过）。"""
    reqs = [{"id": "R1", "text": "x", "test_ids": ["t_ran", "t_not_ran"]}]
    tests = [{"id": "t_ran", "passed": True, "skipped": False}]
    recs = J.requirement_records(reqs, tests, run_aborted=True)
    assert recs[0]["state"] == V.UNCOVERED
    assert "t_not_ran" in (recs[0].get("note") or "")


def test_requirement_not_aborted_missing_test_is_unparseable():
    """正常运行但测试不存在 → 无法解析（配置错误要说清楚）。"""
    reqs = [{"id": "R1", "text": "x", "test_ids": ["t_ghost"]}]
    recs = J.requirement_records(reqs, [], run_aborted=False)
    assert recs[0]["state"] == V.UNPARSEABLE


def test_decide_failed_test_beats_zero_requirements():
    """已抓到测试失败时，不能被「零需求」稀释成未判定。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_FAIL,
            "parse_error": None,
            "fails": [{"tag": "t1", "expected": "通过", "actual": "失败"}],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    d = J.decide(
        rules=rules,
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=0,
    )
    assert d["verdict"] == V.FAIL
    assert any("test_failed" in r for r in d["reasons"])


def test_decide_failed_test_beats_missing_peripheral():
    """已抓到测试失败时，缺外设模型也不能稀释成未判定。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_FAIL,
            "parse_error": None,
            "fails": [{"tag": "t1", "expected": "通过", "actual": "失败"}],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    scenes = {
        "ran": True,
        "reason": "",
        "missing_peripherals": ["wifi"],
        "results": [{"id": "t1", "passed": False, "skipped": False}],
    }
    d = J.decide(
        rules=rules,
        scenes=scenes,
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=1,
    )
    assert d["verdict"] == V.FAIL


def test_parse_pio_test_no_duplicate():
    """两种格式同时出现时同一个测试只记一次。"""
    text = "test/a.c:9: test_x\t[PASSED]\ntest/a.c:9:test_x  PASS\n"
    assert len(T._parse_pio_test(text)) == 1


def test_parse_pio_test_empty():
    assert T._parse_pio_test("") == []
    assert T._parse_pio_test("no tests here") == []


def test_parse_gcc_diagnostics():
    text = (
        "src/main.c:12:5: error: undeclared identifier 'x'\n"
        "src/main.c:20:1: warning: unused variable 'y'\n"
        "src/app.h:3: note: previous declaration\n"
    )
    d = T._diagnostics(text)
    assert len(d) == 3
    assert d[0]["severity"] == "error" and d[0]["line"] == 12 and d[0]["col"] == 5
    assert d[1]["severity"] == "warning" and d[1]["line"] == 20 and d[1]["col"] == 1
    # 没有列号的行（note 常这样）col 必须是 None，不能瞎填 0
    assert d[2]["severity"] == "note" and d[2]["col"] is None
    assert "undeclared" in d[0]["message"]


def test_parse_gcc_diagnostics_does_not_span_lines():
    """re.M 下 .* 会跨行吞掉下一条 —— 消息必须用 [^\\n]*。"""
    text = "a.c:1:1: error: first\nb.c:2:2: error: second\n"
    d = T._diagnostics(text)
    assert len(d) == 2
    assert d[0]["message"] == "first" and d[1]["message"] == "second"


def test_parse_cppcheck_findings():
    text = (
        "src/main.c:12:5: error: Uninitialized variable [uninitvar]\n"
        "src/main.c:30:1: style: Variable 'z' is assigned a value never used [unusedVariable]\n"
    )
    f = T._parse_cppcheck(text)
    assert len(f) == 2
    assert f[0]["severity"] == "error" and f[0]["id"] == "uninitvar"
    assert f[1]["severity"] == "style" and f[1]["id"] == "unusedVariable"


# --------------------------------------------------------- 需求四态 --------
def test_requirement_pass_fail_uncovered():
    reqs = [
        {"id": "REQ-1", "text": "加法正确", "test_ids": ["t_ok"]},
        {"id": "REQ-2", "text": "溢出处理", "test_ids": ["t_bad"]},
        {"id": "REQ-3", "text": "没有测试", "test_ids": []},
    ]
    tests = [{"id": "t_ok", "passed": True, "skipped": False}, {"id": "t_bad", "passed": False, "skipped": False}]
    recs = J.requirement_records(reqs, tests)
    assert [r["state"] for r in recs] == [V.EXECUTED_PASS, V.EXECUTED_FAIL, V.UNCOVERED]
    assert recs[0]["expect_checked"] is True
    assert recs[1]["fails"] and recs[1]["fails"][0]["tag"] == "t_bad"
    assert "没有" in (recs[2].get("note") or "")


def test_requirement_skipped_test_is_uncovered_not_pass():
    """测试被跳过（模拟器缺外设模型）必须未覆盖，不能算通过。"""
    reqs = [{"id": "R1", "text": "SPI 传输", "test_ids": ["t_spi"]}]
    tests = [{"id": "t_spi", "passed": False, "skipped": True, "reason": "no peripheral model"}]
    recs = J.requirement_records(reqs, tests)
    assert recs[0]["state"] == V.UNCOVERED
    assert "no peripheral model" in (recs[0].get("note") or "")


def test_requirement_missing_test_file_is_unparseable():
    reqs = [{"id": "R1", "text": "引用了不存在的测试", "test_ids": ["t_ghost"]}]
    recs = J.requirement_records(reqs, [])
    assert recs[0]["state"] == V.UNPARSEABLE
    assert "t_ghost" in (recs[0]["parse_error"] or "")


def test_requirement_empty_text_is_unparseable():
    recs = J.requirement_records([{"id": "R1", "text": "", "test_ids": ["t"]}], [])
    assert recs[0]["state"] == V.UNPARSEABLE


def test_requirement_record_has_verdict_fields():
    """记录必须带 verdict.py 期望的字段，否则 decide_verdict 会漏判。"""
    recs = J.requirement_records(
        [{"id": "R1", "text": "x", "test_ids": ["t"]}], [{"id": "t", "passed": True, "skipped": False}]
    )
    for k in (
        "id",
        "kind",
        "name",
        "state",
        "parse_error",
        "fails",
        "checks",
        "trigger_seen_cycles",
        "expect_checked",
        "structured",
    ):
        assert k in recs[0], k


# ------------------------------------------------------------ 三态结论 ------
def _good_scenes():
    """嵌入式方向的 scenes：单元测试结果 + 外设覆盖。

    judge.decide 会把它映射成 decide_verdict 认识的 results/mutants 结构。
    """
    return {
        "ran": True,
        "reason": "",
        "missing_peripherals": [],
        "results": [{"id": "t1", "passed": True, "skipped": False}],
    }


def _compiler():
    return {"ok": True, "sha256": "ab" * 32, "reason": None}


def _pass_rule():
    return {
        "id": "r1",
        "kind": "requirement",
        "name": "R1",
        "state": V.EXECUTED_PASS,
        "parse_error": None,
        "fails": [],
        "checks": [],
        "trigger_seen_cycles": ["t1"],
        "expect_checked": True,
        "structured": {},
    }


def test_decide_zero_requirements_is_undetermined():
    """零需求不得判通过 —— 「每条需求都被覆盖」在零需求时是空真。

    与 PLC 侧「空规则集不得通过」是同一类漏洞。
    """
    d = J.decide(
        rules=[],
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=0,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("requirements_missing" in r for r in d["reasons"])


def test_decide_no_requirements_declared_param_is_undetermined():
    """requirements_declared 缺失（None）同样不得通过。"""
    d = J.decide(
        rules=[], scenes=_good_scenes(), validate_ok=True, consistency_ok=True, compiler=_compiler(), static_findings=[]
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("requirements_missing" in r for r in d["reasons"])


def test_decide_all_pass_with_declared_requirements():
    """声明了需求且都被测试覆盖通过 → 通过。"""
    d = J.decide(
        rules=[_pass_rule()],
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=1,
    )
    assert d["verdict"] == V.PASS


def test_decide_build_failed_is_fail():
    d = J.decide(
        rules=[],
        scenes=_good_scenes(),
        validate_ok=False,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=0,
    )
    assert d["verdict"] == V.FAIL
    assert any("build_failed" in r for r in d["reasons"])


def test_decide_static_blocking_is_fail():
    """静态检查有 error 级别问题 → 未通过（编译通过不等于代码安全）。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_PASS,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    findings = [
        {"file": "src/main.c", "line": 12, "severity": "error", "id": "uninitvar", "message": "Uninitialized variable"}
    ]
    d = J.decide(
        rules=rules,
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=findings,
        requirements_declared=1,
    )
    assert d["verdict"] == V.FAIL
    assert any("static_blocking" in r for r in d["reasons"])


def test_decide_static_warning_is_not_fail():
    """警告级别只记录，不影响结论。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_PASS,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    findings = [{"file": "src/main.c", "line": 3, "severity": "style", "id": "unusedVariable", "message": "unused"}]
    d = J.decide(
        rules=rules,
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=findings,
        requirements_declared=1,
    )
    assert d["verdict"] == V.PASS
    assert any("static_advisory" in r for r in d["reasons"])


def test_decide_uncovered_requirement_is_undetermined():
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.UNCOVERED,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": [],
            "expect_checked": False,
            "structured": {},
        }
    ]
    d = J.decide(
        rules=rules,
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=1,
    )
    assert d["verdict"] == V.UNDETERMINED


def test_decide_missing_peripheral_is_undetermined():
    """模拟器缺所需外设模型 → 未判定（不是通过）。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_PASS,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    scenes = {"ran": True, "reason": "", "missing_peripherals": ["wifi"], "results": []}
    d = J.decide(
        rules=rules,
        scenes=scenes,
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=1,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("peripheral_model_missing" in r for r in d["reasons"])


def test_decide_no_tests_run_is_undetermined():
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_PASS,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    d = J.decide(
        rules=rules,
        scenes={"ran": False, "reason": "没有跑测试", "results": []},
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=1,
    )
    assert d["verdict"] == V.UNDETERMINED


def test_decide_timeout_is_undetermined():
    d = J.decide(
        rules=[],
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=0,
        timeout=True,
    )
    assert d["verdict"] == V.UNDETERMINED
    assert any("run_timeout" in r for r in d["reasons"])


def test_decide_rule_count_mismatch_is_undetermined():
    """声明 3 条需求但只交回 1 条 → 未判定（防止少交就得通过）。"""
    rules = [
        {
            "id": "r1",
            "kind": "requirement",
            "name": "R1",
            "state": V.EXECUTED_PASS,
            "parse_error": None,
            "fails": [],
            "checks": [],
            "trigger_seen_cycles": ["t1"],
            "expect_checked": True,
            "structured": {},
        }
    ]
    d = J.decide(
        rules=rules,
        scenes=_good_scenes(),
        validate_ok=True,
        consistency_ok=True,
        compiler=_compiler(),
        static_findings=[],
        requirements_declared=3,
    )
    assert d["verdict"] == V.UNDETERMINED


# ---------------------------------------------------------- 寄存器查询 ------
def test_lookup_register_never_invents_address():
    """只确认寄存器名存在，不给地址 —— 避免编造。"""
    r = T.lookup_register("gpio", "MODER")
    assert r.ok is True
    assert r.data.get("address") is None
    assert "手册" in r.content or "SVD" in r.content


def test_lookup_register_unknown_peripheral():
    r = T.lookup_register("wifi", "X")
    assert r.ok is False
    assert "不确定" in r.content or "不要凭记忆" in r.content


def test_lookup_register_unknown_register_lists_available():
    r = T.lookup_register("gpio", "NOT_A_REG")
    assert r.ok is False
    assert "MODER" in r.content


def test_lookup_register_empty_name_lists_all():
    r = T.lookup_register("tim", "")
    assert r.ok is True
    assert "CR1" in r.content and "ARR" in r.content


# ------------------------------------------------------------ 工具契约 -----
def test_tool_result_is_plain_class():
    """ToolResult 不能是 dataclass —— 动态加载时会抛 AttributeError。"""
    import dataclasses

    assert not dataclasses.is_dataclass(T.ToolResult)
    r = T.ToolResult(True, "x", {"a": 1})
    assert r.ok and r.content == "x" and r.data == {"a": 1}
    r2 = T.ToolResult(False, "y")
    assert r2.data == {}


def test_toolchain_status_reports_missing_honestly():
    """工具链探测必须如实报告缺什么，不能假装有。"""
    st = T.toolchain_status()
    assert "available" in st and "blocking_missing" in st and "advisory_missing" in st
    assert st["ok"] == (not st["blocking_missing"])
    # renode/cppcheck 是建议项，不阻塞编译
    assert set(st["blocking_missing"]) <= {"pio", "gcc"}


def test_forbidden_tools_are_listed():
    """禁止直接操作真实硬件的工具必须在清单里。"""
    for name in ("flash_device", "write_register", "openocd", "jlink", "shell"):
        assert name in T.FORBIDDEN


def test_renode_peripherals_include_common_ones():
    for p in ("gpio", "uart", "tim", "spi", "i2c", "adc"):
        assert p in T.RENODE_PERIPHERALS
    assert "wifi" not in T.RENODE_PERIPHERALS  # 射频协议栈不支持
