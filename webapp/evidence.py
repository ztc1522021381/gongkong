"""不可变验证对象与证据哈希绑定（阶段 1.1 & 1.2）。

为什么需要
----------
以前运行收尾时：
  - PLC 从 agent 循环里拿“最近一次仿真结果”，又从沙箱里读 agent.st，两者可能不是同一份代码；
  - 嵌入式只记最后一个文件的哈希，改完代码后旧的通过结论仍有效。

这个模块把“这一次到底在判哪份东西”冻结成一个不可变对象 `Subject`（或工程级 `bundle` 哈希），
让语法校验、仿真、规则四态、场景用例、变异与整次结论全都绑定同一份哈希。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from verdict import sha256_file, sha256_text

BUNDLE_DIRS = ("src", "lib", "include", "test")
BUNDLE_FILES = ("platformio.ini", "requirements.json")


@dataclass(frozen=True)
class Subject:
    source: str
    source_sha256: str
    spec_sha256: str
    compiler_sha256: str


def canonical_spec_text(spec: dict | None) -> str:
    """规范化规格 JSON 文本（用于计算稳定的 spec_sha256）。"""
    if not isinstance(spec, dict):
        return ""
    return json.dumps(spec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def freeze_plc(sandbox, spec_text: str, compiler: dict | None) -> Subject | None:
    """从沙箱冻结本次保存的 PLC 候选版（绝不退回内存记录或工程目录旧文件）。"""
    if sandbox is None:
        return None
    src = sandbox.read("agent.st")
    if not src:
        return None
    return Subject(
        source=src,
        source_sha256=sha256_text(src),
        spec_sha256=sha256_text(spec_text or ""),
        compiler_sha256=str((compiler or {}).get("sha256") or ""),
    )


def bundle(project: Path) -> tuple[list[dict[str, str]], str]:
    """计算嵌入式工程的完整文件列表与规范化 SHA-256（阶段 1.2 复用）。"""
    root = Path(project)
    paths = [root / f for f in BUNDLE_FILES if (root / f).is_file()]
    for d in BUNDLE_DIRS:
        sub = root / d
        if sub.is_dir():
            paths += [p for p in sub.rglob("*") if p.is_file() and not p.is_symlink()]
    files: list[dict[str, str]] = []
    for p in paths:
        digest = sha256_file(p)
        if digest:
            files.append({"path": p.relative_to(root).as_posix(), "sha256": digest})
    files.sort(key=lambda x: x["path"])
    return files, sha256_text(json.dumps(files, ensure_ascii=False, sort_keys=True))
