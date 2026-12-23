"""阶段 1.2 回归测试：嵌入式结论绑定整个工程。

先确认在当前代码上失败，再实施修复并确认通过。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import verdict as V  # noqa: E402
from webapp import evidence  # noqa: E402
from webapp import runner as web_runner  # noqa: E402


def _load_embedded_judge():
    p = ROOT / "directions" / "embedded" / "judge.py"
    spec = importlib.util.spec_from_file_location("_test_emb_judge_12", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_test_emb_judge_12"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("_test_emb_judge_12", None)
    return mod


def test_evidence_bundle_changes_when_header_changes(tmp_path):
    (tmp_path / "include").mkdir()
    (tmp_path / "src").mkdir()
    hdr = tmp_path / "include" / "cfg.h"
    hdr.write_text("#define LIMIT 10\n", encoding="utf-8")
    (tmp_path / "src" / "main.c").write_text("int main(){return 0;}\n", encoding="utf-8")

    files1, sha1 = evidence.bundle(tmp_path)
    assert len(files1) == 2
    hdr.write_text("#define LIMIT 20\n", encoding="utf-8")
    files2, sha2 = evidence.bundle(tmp_path)
    assert sha1 != sha2
    assert files2 != files1


def test_embedded_judge_duplicate_test_pass_then_fail_must_fail():
    judge = _load_embedded_judge()
    reqs = [{"id": "REQ-1", "text": "LED toggles", "test_ids": ["test_led"]}]
    tests = [
        {"id": "test_led", "name": "test_led", "passed": True, "skipped": False},
        {"id": "test_led", "name": "test_led", "passed": False, "skipped": False, "reason": "assert failed"},
    ]
    recs = judge.requirement_records(reqs, tests)
    assert recs[0]["state"] == V.EXECUTED_FAIL
    assert "重复" in (recs[0].get("note") or "")


def test_embedded_judge_static_check_missing_is_undetermined():
    judge = _load_embedded_judge()
    reqs = [{"id": "REQ-1", "text": "LED toggles", "test_ids": ["test_led"]}]
    tests = [{"id": "test_led", "name": "test_led", "passed": True, "skipped": False}]
    recs = judge.requirement_records(reqs, tests)
    dec = judge.decide(
        rules=recs,
        scenes={"ran": True, "results": tests, "missing_peripherals": []},
        validate_ok=True,
        consistency_ok=True,
        compiler={"ok": True, "sha256": "a" * 64},
        static_findings=[],
        static_ran=False,
        requirements_declared=1,
    )
    assert dec["verdict"] == V.UNDETERMINED
    assert any("static_check_missing" in r for r in dec["reasons"])


def test_embedded_judge_uses_requirement_tests_strength_not_fake_mutants():
    judge = _load_embedded_judge()
    sc = judge._scenes_for_verdict({"ran": True, "results": [{"id": "t1", "passed": True}]})
    assert sc["mutants"]["ran"] is False
    assert sc["mutants"]["tried"] == 0
    assert sc["mutants"]["killed"] == 0


def test_finalize_embedded_run_invalidates_pass_if_header_changed_after_test(tmp_path):
    (tmp_path / "include").mkdir()
    hdr = tmp_path / "include" / "cfg.h"
    hdr.write_text("#define X 1\n", encoding="utf-8")
    _, sha_before = evidence.bundle(tmp_path)
    # 模拟测试通过后又改了一个头文件
    hdr.write_text("#define X 2\n", encoding="utf-8")

    emb_state = {
        "pio_data": {
            "verdict": V.PASS,
            "verdict_reason": ["all_requirements_covered_and_passed"],
            "rules": [{"id": "r1", "name": "REQ-1", "state": V.EXECUTED_PASS}],
            "tests": [{"id": "t1", "passed": True}],
            "bundle_sha256": sha_before,
        },
        "logs": [],
        "files": {},
        "tool_errors": [],
    }
    verdict, reasons, *_rest, pkg, _arts = web_runner._finalize_embedded_run(
        task_id="emb-demo",
        started=1700000000.0,
        started_iso="2026-12-23T00:00:00+0000",
        timed_out=False,
        text="done",
        ag=None,
        emb_state=emb_state,
        direction_id="embedded",
        work_dir=tmp_path,
    )
    assert verdict == V.UNDETERMINED
    assert any("bundle_changed" in r for r in reasons)
    assert "bundle_sha256" in pkg["artifacts"]
    assert "files" in pkg["artifacts"]
