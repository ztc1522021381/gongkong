"""Atomic filesystem writes, per-path thread locks & strict bool parsing (Layer 0: kernel)."""

from __future__ import annotations

import contextlib
import json
import os
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def path_lock(path: Path) -> threading.Lock:
    """Return a reusable per-path thread lock (case-folded on Windows), with bounded eviction."""
    try:
        raw_key = str(Path(path).resolve())
    except OSError:
        raw_key = str(path)
    key = raw_key.lower() if os.name == "nt" else raw_key
    with _LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            if len(_PATH_LOCKS) > 512:
                for old_k in [k for k, v in _PATH_LOCKS.items() if not v.locked()][:128]:
                    _PATH_LOCKS.pop(old_k, None)
            lk = threading.Lock()
            _PATH_LOCKS[key] = lk
        return lk


def atomic_write_text(
    path: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    mode: int | None = None,
) -> Path:
    """Atomically write text via temp file + fsync + os.replace (with Windows retry)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    orig_mode: int | None = None
    if mode is None and target.exists():
        try:
            orig_mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            orig_mode = None
    eff_mode = mode if mode is not None else orig_mode
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
            fh.flush()
            with contextlib.suppress(OSError):
                os.fsync(fh.fileno())
        if eff_mode is not None:
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, eff_mode)
        last_err: OSError | None = None
        for attempt in range(5):
            try:
                os.replace(tmp_path, target)
                return target
            except PermissionError as e:
                last_err = e
                if os.name == "nt" and attempt < 4:
                    time.sleep(0.02 * (attempt + 1))
                    continue
                raise
        assert last_err is not None
        raise last_err
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(
    path: Path,
    data: Any,
    *,
    mode: int | None = None,
    indent: int = 2,
) -> Path:
    return atomic_write_text(
        path,
        json.dumps(data, ensure_ascii=False, indent=indent),
        encoding="utf-8",
        mode=mode,
    )


def as_bool(value: Any, default: bool = False) -> bool:
    """Strict boolean parser: avoids ``bool("false")`` / ``bool("0")`` evaluating to True."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on", "y"):
            return True
        if s in ("0", "false", "no", "off", "n", ""):
            return False
        raise ValueError(f"非法的布尔值：{value!r}")
    raise ValueError(f"非法的布尔值：{value!r}")
