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


def _sanitize_scl_comment(value: Any, limit: int = 120) -> str:
    """转义 SCL 块注释定界符与换行，防止头部注释注入任意 SCL 语句（N14）。"""
    s = str(value or "").replace("\r", " ").replace("\n", " ")
    s = s.replace("*)", "* )").replace("(*", "( *")
    return s.strip()[:limit]


def export_to_scl(
    st_source: str,
    *,
    project_id: str,
    acceptance_pkg: dict[str, Any] | None = None,
    tenant_id: str | None = None,
    verdict: str | None = None,
    acceptance_run_id: str | None = None,
    acceptance_content_sha256: str | None = None,
    require_verified: bool = True,
) -> dict[str, Any]:
    """将 IEC 61131-3 ST 源码导出为 TIA Portal 兼容的 `.scl` 文本与元数据。

    A-2 安全下沉：正式导出（`require_verified=True`，默认）必须在导出器内部
    直接校验 `acceptance_pkg` 的 `content_sha256`、`verdict == 'pass'` 与
    `artifacts.code_sha256 == sha256(src)`；绝不信任调用方传入的裸 `verdict="pass"` 字符串。
    """
    src = (st_source or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if not src.strip():
        raise ValueError("源码为空，无法导出 .scl")
    run_plc.check_st_safety(src)

    verified = False
    eff_run_id = acceptance_run_id
    eff_acc_sha = acceptance_content_sha256
    if acceptance_pkg is not None:
        import registry

        try:
            registry.verify_acceptance_gate(project_id, src, acceptance_pkg, tenant_id=tenant_id)
            verified = True
            eff_run_id = str(acceptance_pkg.get("run_id") or eff_run_id or "") or None
            eff_acc_sha = str(acceptance_pkg.get("content_sha256") or eff_acc_sha or "") or None
            v = "pass"
        except PermissionError:
            if require_verified:
                raise
            v = str(acceptance_pkg.get("verdict") or verdict or "undetermined").strip().lower()
    else:
        if require_verified:
            raise PermissionError(
                f"拒绝正式导出：项目 {project_id!r} 未提供可校验的验收包（acceptance_pkg=None），"
                "导出器不信任裸 verdict 字符串。"
            )
        v = (verdict or "undetermined").strip().lower()
        # 草稿模式下即使调用方传了 verdict="pass"，无验收包也绝不标记为 verified
        if v == "pass":
            v = "undetermined"

    sha = hashlib.sha256(src.encode("utf-8")).hexdigest()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    status_line = "VERIFIED_PASS" if verified else "DRAFT_ONLY_NOT_VERIFIED"
    safe_proj_hdr = _sanitize_scl_comment(project_id, 80)
    safe_run_hdr = _sanitize_scl_comment(eff_run_id or "(none)", 96)
    safe_acc_sha = _sanitize_scl_comment(eff_acc_sha or "(none)", 64)
    header_lines = [
        "(* =====================================================================",
        " * Exported by gongkong for Siemens TIA Portal External Source (.scl)",
        f" * Project        : {safe_proj_hdr}",
        f" * Status         : {status_line}",
        f" * Verdict        : {_sanitize_scl_comment(v, 24)}",
        f" * Acceptance Run : {safe_run_hdr}",
        f" * Accept SHA-256 : {safe_acc_sha}",
        f" * Source SHA-256 : {sha}",
        f" * Exported At    : {now_iso}",
    ]
    if not verified:
        header_lines.append(" * WARNING        : NOT OFFLINE-VERIFIED. Do NOT download to real PLC!")
    header_lines.extend(
        [
            " * ===================================================================== *)",
            "",
        ]
    )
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
        "acceptance_content_sha256": eff_acc_sha,
        "verdict": v,
        "verified": verified,
        "draft_only": not verified,
        "acceptance_run_id": eff_run_id,
    }
