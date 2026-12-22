"""编译器可用性探针：识别 Git LFS 指针、缺失文件、过小文件。

为什么需要
----------
`tests/test_selftest_smoke.py` 以前用 `bin/plc.exe` 是否 exists() 判断是否跳过，
但 LFS 指针文件也是 exists()，于是指针被当成真编译器，测试跑起来 Permission denied。
CI 注释写「plc.exe 相关用例自动跳过」，实际没跳过 —— 这是文档与行为不一致。

现在统一走 compiler_status()：
  missing      文件不存在
  lfs_pointer  开头是 git-lfs 指针
  too_small    小于 1 MB（真文件约 122 MB）
  unreadable   读不了
  ok           真实文件 + sha256
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import verdict as V

LFS_MAGIC = b"version https://git-lfs.github.com/spec/v1"
MIN_REAL_BYTES = 1_000_000

# 进程内哈希缓存：按 (resolved_path, size, mtime_ns) 避免每次工具调用重算 122MB 文件
_HASH_CACHE: dict[tuple[str, int, int], str] = {}

# 编译器可执行文件名按平台选：Windows 用 plc.exe，Linux/macOS 用 plc。
# 环境变量 PLC_EXE 可以显式覆盖（部署时指向任意位置）。
COMPILER_NAMES = {
    "win32": ("plc.exe",),
    "linux": ("plc", "plc-linux-x86_64"),
    "darwin": ("plc",),
}


def compiler_name() -> tuple[str, ...]:
    """当前平台该找哪些文件名。"""
    import os

    env = (os.environ.get("PLC_EXE") or "").strip()
    if env:
        return (env,)
    return COMPILER_NAMES.get(sys.platform, ("plc", "plc.exe"))


def find_compiler(root: Path | None = None) -> Path:
    """找编译器：环境变量 PLC_EXE > 仓库根的 bin/<平台名>。

    不再回退到不可信的当前工作目录 ./bin/，避免本地目录二进制植入风险。
    找不到时返回仓库默认路径（不抛异常）—— 调用方用 compiler_status() 判断可用性。
    """
    import os

    base = Path(root) if root else Path(__file__).resolve().parent
    names = compiler_name()
    env = (os.environ.get("PLC_EXE") or "").strip()
    if env:
        return Path(env)
    cands = [base / "bin" / n for n in names]
    for c in cands:
        if c.exists():
            return c.resolve()
    return cands[0]


def _parse_pointer(head: bytes) -> dict:
    text = head.decode("utf-8", errors="replace")
    oid = size = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("oid "):
            oid = line[4:].strip()
        elif line.startswith("size "):
            size = line[5:].strip()
    return {"pointer_oid": oid, "pointer_declared_size": int(size) if size and size.isdigit() else None}


def compiler_status(path: Path) -> dict:
    p = Path(path)
    if not p.exists():
        return {"ok": False, "reason": "missing", "pointer": False, "sha256": None, "path": str(p)}
    try:
        with p.open("rb") as fh:
            head = fh.read(200)
    except OSError as e:
        return {
            "ok": False,
            "reason": "unreadable",
            "pointer": False,
            "sha256": None,
            "path": str(p),
            "error": str(e)[:200],
        }
    if head.startswith(LFS_MAGIC):
        return {
            "ok": False,
            "reason": "lfs_pointer",
            "pointer": True,
            "sha256": None,
            "path": str(p),
            **_parse_pointer(head),
        }
    try:
        st = p.stat()
        size = st.st_size
        mtime_ns = st.st_mtime_ns
    except OSError as e:
        return {
            "ok": False,
            "reason": "unreadable",
            "pointer": False,
            "sha256": None,
            "path": str(p),
            "error": str(e)[:200],
        }
    if size < MIN_REAL_BYTES:
        return {"ok": False, "reason": "too_small", "pointer": False, "sha256": None, "path": str(p), "size": size}
    # 缓存键纳入采样指纹（头/中/尾各 64KB），防同大小同 mtime 替换攻击
    sample_h = hashlib.sha256()
    try:
        with p.open("rb") as fh:
            sample_h.update(fh.read(65536))
            if size > 131072:
                fh.seek(size // 2)
                sample_h.update(fh.read(65536))
                fh.seek(max(0, size - 65536))
                sample_h.update(fh.read(65536))
    except OSError as e:
        return {
            "ok": False,
            "reason": "unreadable",
            "pointer": False,
            "sha256": None,
            "path": str(p),
            "error": str(e)[:200],
        }
    cache_key = (str(p.resolve()), size, mtime_ns, sample_h.hexdigest())
    digest = _HASH_CACHE.get(cache_key)
    if digest is None:
        h = hashlib.sha256()
        try:
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        except OSError as e:
            return {
                "ok": False,
                "reason": "unreadable",
                "pointer": False,
                "sha256": None,
                "path": str(p),
                "error": str(e)[:200],
            }
        digest = h.hexdigest()
        _HASH_CACHE[cache_key] = digest
    import os

    if sys.platform.startswith("linux"):
        expected = (os.environ.get("GK_LINUX_PLC_SHA256") or os.environ.get("GK_COMPILER_SHA256") or "").strip().lower()
    else:
        expected = (os.environ.get("GK_COMPILER_SHA256") or "").strip().lower()
    req_hash = (os.environ.get("GK_REQUIRE_COMPILER_HASH") or "").strip().lower() in ("1", "true", "yes")
    if req_hash and not expected:
        return {
            "ok": False,
            "reason": "hash_required_but_unset",
            "pointer": False,
            "sha256": digest,
            "path": str(p),
            "size": size,
        }
    if expected and digest.lower() != expected:
        return {
            "ok": False,
            "reason": "hash_mismatch",
            "pointer": False,
            "sha256": digest,
            "expected_sha256": expected,
            "path": str(p),
            "size": size,
        }
    return {"ok": True, "reason": None, "pointer": False, "sha256": digest, "path": str(p), "size": size}


def artifacts_block(
    project_id: str,
    spec: dict | None,
    src: str,
    compiler: dict,
    code_path: str | None = None,
    main_src: str | None = None,
) -> dict:
    """验收包 artifacts 字段（改进方案 4.1）。"""
    scan_ms = (spec or {}).get("scan_ms") or 10
    return {
        "spec_path": f"projects/{project_id}/spec.json",
        "spec_sha256": V.sha256_text(json.dumps(spec or {}, ensure_ascii=False, sort_keys=True, default=str)),
        "code_role": "agent_candidate" if (code_path or "").endswith("agent.st") else "project",
        "code_path": code_path or f"projects/{project_id}/main.st",
        "code_sha256": V.sha256_text(src or ""),
        "main_st_sha256": V.sha256_text(main_src) if main_src is not None else None,
        "compiler_path": compiler.get("path"),
        "compiler_sha256": compiler.get("sha256"),
        "compiler_lfs_pointer": bool(compiler.get("pointer")),
        "compiler_pointer_oid": compiler.get("pointer_oid"),
        "compiler_declared_size": compiler.get("pointer_declared_size") or compiler.get("size"),
        "compiler_reason": compiler.get("reason"),
        "scan_ms": scan_ms,
        "time_base": "scan_cycle",
        "wall_clock_note": "持续时间按 scan_ms×周期数换算，不是操作系统墙钟",
    }
