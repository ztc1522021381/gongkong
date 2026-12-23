"""Tests for A1: gk.kernel.paths centralized path resolution."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_repo_root_defaults_to_repository(monkeypatch):
    monkeypatch.delenv("GK_REPO_ROOT", raising=False)
    from gk.kernel import paths

    expected = Path(__file__).resolve().parent.parent
    assert paths.repo_root() == expected
    assert paths.out_dir() == expected / "out"
    assert paths.projects_dir() == expected / "projects"
    assert paths.packs_dir() == expected / "gk" / "packs"
    assert paths.db_path() == expected / "out" / "platform.db"


def test_repo_root_respects_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("GK_REPO_ROOT", str(tmp_path))
    from gk.kernel import paths

    assert paths.repo_root() == tmp_path.resolve()
    assert paths.out_dir() == tmp_path.resolve() / "out"
    assert paths.projects_dir() == tmp_path.resolve() / "projects"
    assert paths.tenant_dir("acme") == tmp_path.resolve() / "out" / "tenants" / "acme"
    assert paths.db_path() == tmp_path.resolve() / "out" / "platform.db"


def test_paths_independent_of_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv("GK_REPO_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    from gk.kernel import paths

    expected = Path(__file__).resolve().parent.parent
    assert paths.repo_root() == expected
    assert paths.out_dir() == expected / "out"


@pytest.mark.parametrize("bad_tid", ["", "../x", "a/b", "a\\b", "Bad", ".hidden", "x" * 65])
def test_tenant_dir_rejects_invalid_id(monkeypatch, tmp_path, bad_tid):
    monkeypatch.setenv("GK_REPO_ROOT", str(tmp_path))
    from gk.kernel import paths

    with pytest.raises(ValueError):
        paths.tenant_dir(bad_tid)
