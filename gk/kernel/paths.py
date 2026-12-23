"""Centralized repository and data path resolution (Layer 0, stdlib-only).

All runtime path lookups should go through this module instead of computing
``Path(__file__).resolve().parent`` across 30+ files. Set ``GK_REPO_ROOT`` to
relocate the repository/data root (useful for tests and isolated deployments).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]
_TENANT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def repo_root() -> Path:
    """Return the resolved repository root (honors ``GK_REPO_ROOT``)."""
    env = (os.environ.get("GK_REPO_ROOT") or "").strip()
    if env:
        return Path(env).resolve()
    return _DEFAULT_ROOT


def out_dir() -> Path:
    """Return ``<repo_root>/out``."""
    return repo_root() / "out"


def projects_dir() -> Path:
    """Return ``<repo_root>/projects``."""
    return repo_root() / "projects"


def packs_dir() -> Path:
    """Return ``<repo_root>/gk/packs``."""
    return repo_root() / "gk" / "packs"


def db_path() -> Path:
    """Return ``<repo_root>/out/platform.db``."""
    return out_dir() / "platform.db"


def tenant_dir(tenant_id: str) -> Path:
    """Return ``<repo_root>/out/tenants/<tenant_id>`` with strict id validation."""
    if not isinstance(tenant_id, str) or not _TENANT_RE.match(tenant_id):
        raise ValueError(f"租户 id 不合法：{tenant_id!r}")
    base = (out_dir() / "tenants").resolve()
    target = (base / tenant_id).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"租户路径越界：{tenant_id!r}")
    return target
