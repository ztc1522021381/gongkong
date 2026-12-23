"""阶段 6.2 / 6.3 / 6.7 / 6.9 回归测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import directions  # noqa: E402
from webapp import errors as E  # noqa: E402


def test_62_bad_direction_manifest_does_not_break_other_directions(tmp_path, monkeypatch):
    bad = tmp_path / "broken_dir"
    bad.mkdir()
    (bad / "direction.yaml").write_text("{not valid json", encoding="utf-8")

    good = tmp_path / "good_dir"
    good.mkdir()
    (good / "direction.yaml").write_text(
        '{"id":"good_dir","name":"Good","status":"building","prompt":"p.md","tools":[]}',
        encoding="utf-8",
    )

    monkeypatch.setattr(directions, "DIRECTIONS_DIR", tmp_path)
    monkeypatch.setattr(directions, "_cache", None)
    loaded = directions.load_all(refresh=True, strict=False)
    assert "good_dir" in loaded
    assert "broken_dir" in loaded
    assert loaded["broken_dir"].available is False
    assert "配置有误" in loaded["broken_dir"].unavailable_reason
    # 恢复缓存避免影响其他测试
    directions._cache = None


def test_63_model_dropdown_is_honestly_disabled_until_wired():
    txt = (ROOT / "web" / "js" / "directions.js").read_text(encoding="utf-8")
    assert "ms.disabled = true" in txt
    assert "按全局配置" in txt


def test_67_structured_app_errors_payload():
    err = E.ConflictError("点表已被修改")
    p = err.to_payload("req-42")
    assert err.status == 409
    assert p == {"error": "点表已被修改", "code": "conflict", "message": "点表已被修改", "request_id": "req-42"}


def test_69_governance_docs_exist():
    for fn in ("CHANGELOG.md", "SECURITY.md", "CONTRIBUTING.md", "THIRD_PARTY_NOTICES.md"):
        assert (ROOT / fn).is_file(), f"缺少 {fn}"
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "RuSTy" in notices and "LGPL" in notices
