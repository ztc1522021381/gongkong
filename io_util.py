"""通用文件系统原子写入、路径锁与严格布尔解析工具（零第三方依赖）。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def path_lock(path: Path) -> threading.Lock:
    """按解析后的绝对路径返回可复用线程锁（仅 Windows 折叠大小写），带容量淘汰。"""
    try:
        raw_key = str(Path(path).resolve())
    except OSError:
        raw_key = str(path)
    key = raw_key.lower() if os.name == "nt" else raw_key
    with _LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            if len(_PATH_LOCKS) > 512:
                # 仅淘汰当前未占用的锁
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
    """原子写文本：同目录临时文件 → flush + fsync → os.replace（Windows 占用短重试，保留既有权限）。"""
    import stat
    import time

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
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if eff_mode is not None:
            try:
                os.chmod(tmp_path, eff_mode)
            except OSError:
                pass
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
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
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
    """严格布尔解析：避免 bool("false") / bool("0") 为 True。"""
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
    return bool(value)
