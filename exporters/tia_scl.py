"""西门子博图 TIA Portal `.scl` 导出器（M3）。

安全与质量原则：
  1. 导出前必须通过 `run_plc.check_st_safety()` 词法安全审查（零危险外部/指针语法）。
  2. 默认保留明确的三态验收元数据头（`project_id` / `source_sha256` / `verdict` / `run_id`）。
  3. 当 `verdict != 'pass'` 时，若 `require_verified=True` 直接拒绝导出（fail-closed）；
     否则仅允许作为草稿导出，并在文件头与返回值中醒目标记 `DRAFT_ONLY_NOT_VERIFIED`。
"""
from __future__ import annotations

import hashlib
import time
from typing import Any

import run_plc


def export_to_scl(
    st_source: str,
    *,
    project_id: str,
    verdict: str | None = None,
    acceptance_run_id: str | None = None,
    require_verified: bool = False,
) -> dict[str, Any]:
    """将 IEC 61131-3 ST 源码导出为 TIA Portal 兼容的 `.scl` 文本与元数据。"""
    src = (st_source or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not src.strip():
        raise ValueError("源码为空，无法导出 .scl")
    run_plc.check_st_safety(src)

    v = (verdict or "undetermined").strip().lower()
    verified = (v == "pass")
    if require_verified and not verified:
        raise PermissionError(
            f"拒绝正式导出：项目 {project_id!r} 最近一次验收结论为 {v!r}（非 pass），"
            "仅允许在显式允许草稿模式下导出 DRAFT_ONLY_NOT_VERIFIED 文件。"
        )

    sha = hashlib.sha256(src.encode("utf-8")).hexdigest()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    status_line = "VERIFIED_PASS" if verified else "DRAFT_ONLY_NOT_VERIFIED"
    header_lines = [
        "(* =====================================================================",
        " * Exported by gongkong for Siemens TIA Portal External Source (.scl)",
        f" * Project        : {project_id}",
        f" * Status         : {status_line}",
        f" * Verdict        : {v}",
        f" * Acceptance Run : {acceptance_run_id or '(none)'}",
        f" * Source SHA-256 : {sha}",
        f" * Exported At    : {now_iso}",
    ]
    if not verified:
        header_lines.append(" * WARNING        : NOT OFFLINE-VERIFIED. Do NOT download to real PLC!")
    header_lines.extend([
        " * ===================================================================== *)",
        "",
    ])
    scl_text = "\n".join(header_lines) + src.rstrip() + "\n"
    safe_pid = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in project_id) or "program"
    suffix = "" if verified else "_DRAFT"
    filename = f"{safe_pid}{suffix}.scl"
    return {
        "ok": True,
        "filename": filename,
        "content": scl_text,
        "source_sha256": sha,
        "scl_sha256": hashlib.sha256(scl_text.encode("utf-8")).hexdigest(),
        "verdict": v,
        "verified": verified,
        "draft_only": not verified,
        "acceptance_run_id": acceptance_run_id,
    }
