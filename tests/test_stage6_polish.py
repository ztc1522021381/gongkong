"""阶段 6.5 / 6.8 / 6.10 回归测试。"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import registry  # noqa: E402


def test_610_save_test_results_hashes_actual_candidate_code(tmp_path, monkeypatch):
    proj = tmp_path / "demo"
    proj.mkdir()
    main_src = "PROGRAM Main\nEND_PROGRAM\n"
    cand_src = "PROGRAM Candidate\nEND_PROGRAM\n"
    (proj / "main.st").write_text(main_src, encoding="utf-8")
    (proj / "agent.st").write_text(cand_src, encoding="utf-8")
    monkeypatch.setattr(registry, "project_dir", lambda _pid: proj)

    rec = registry.save_test_results("demo", [], {}, code_source="agent", code_text=cand_src)
    assert rec["code_hash"] == hashlib.md5(cand_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    assert rec["code_hash"] != hashlib.md5(main_src.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]


def test_65_modals_have_dialog_role_and_aria_modal():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert html.count('role="dialog"') >= 4
    assert html.count('aria-modal="true"') >= 4


def test_68_nightly_workflow_exists_with_typecheck_and_coverage():
    wf = (ROOT / ".github" / "workflows" / "nightly.yml").read_text(encoding="utf-8")
    assert "schedule:" in wf
    assert "mypy" in wf
    assert "--cov=" in wf
