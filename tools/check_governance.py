"""全平台治理不变量自动化检查（供 CI 与本地复审前执行，R10 增强版）。

检查项：
  1. policy.ENTRY_POINTS 与预期 11 入口集合精确一致
  2. tools/mcp_tool_inventory.json 与 policy.py 决策一致，且 simulate_st/validate_st 标为 exec_host
  3. 生产代码零 shell=True、零 confirm_flash、零绕过 runtime.exec_cmd 的裸 subprocess.run/Popen
  4. webapp/settings.py 必须被 webapp/server.py 与 webapp/runner.py 真实引用（防死代码 R2）
  5. policy.RETENTION_DAYS_* / MAX_OUT_SNAPSHOTS 必须被生产代码真实引用（防文档空承诺 R4）
  6. identity.py 严禁明文会话兜底 OR session_id=?
  7. PROBE_SERIAL_RE 严格拒绝空白与命令行选项注入
  8. 验收包版本 >= 3 且 docs/COMPLIANCE-AND-SECURITY.md 存在
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import policy  # noqa: E402
import verdict  # noqa: E402

EXPECTED_ENTRY_POINTS = frozenset({
    "web_http_sse",
    "cli.py",
    "eval.py",
    "mcp_server.py",
    "dsh-plugin/engine/bridge.py",
    "dsh-plugin/engine/simulator.py",
    "proxy.py",
    "tools/comsol_mcp_server.py",
    "third_party_mcp",
    "tools/check_scripts",
    "embedded_desktop_bridge",
})

# 允许直接调用 subprocess.Popen/run 的基础设施文件（其余生产代码必须经 runtime.exec_cmd）
SUBPROCESS_ALLOWLIST = frozenset({
    "runtime.py",
    "mcp_client.py",  # 双向 stdio JSON-RPC，已接入 runtime.attach_job / kill_tree / start_new_session
})


def main() -> int:
    errors: list[str] = []

    # 1. 入口清单精确集合比对（不只是数量）
    actual_entries = frozenset(policy.ENTRY_POINTS)
    if actual_entries != EXPECTED_ENTRY_POINTS:
        missing = sorted(EXPECTED_ENTRY_POINTS - actual_entries)
        extra = sorted(actual_entries - EXPECTED_ENTRY_POINTS)
        errors.append(f"policy.ENTRY_POINTS 集合漂移: missing={missing} extra={extra}")

    # 2. MCP 工具清单一致性 & effects 事实核对
    inv_path = ROOT / "tools" / "mcp_tool_inventory.json"
    inv = {}
    if not inv_path.is_file():
        errors.append("缺少 tools/mcp_tool_inventory.json")
    else:
        inv = json.loads(inv_path.read_text(encoding="utf-8"))
        by_key: dict[tuple[str, str], dict] = {}
        for row in inv.get("tools") or []:
            name = str(row.get("name") or "")
            srv = str(row.get("server") or "")
            dec = str(row.get("decision") or "")
            by_key[(srv, name)] = row
            direction = "comsol_builtin" if srv == "comsol-stdio-mcp" else ""
            effects = policy.classify_tool_effects(name, direction=direction)
            if dec == "forbidden" and not policy.is_forbidden_tool(name):
                errors.append(f"清单标记 forbidden 但 policy 未禁用：{name}")
            if dec == "deny_by_default" and policy.is_effect_auto_allowed(effects):
                errors.append(f"高危/未知工具被 policy 自动放行：{name} -> {effects}")
            if dec == "allow_read" and srv != "builtin" and not policy.is_effect_auto_allowed(effects):
                errors.append(f"只读工具未获 policy 自动放行：{name} -> {effects}")
        for bname in ("validate_st", "simulate_st"):
            brow = by_key.get(("builtin", bname))
            if not brow or "exec_host" not in (brow.get("effects") or []):
                errors.append(f"清单中 {bname} 必须声明 exec_host effect（实际：{brow}）")

    # 3. 探针序列号注入拦截
    for bad in ("12345678 -ob RDP=0xCC", "-e all", "abc def", "12345/../../x"):
        if policy.PROBE_SERIAL_RE.fullmatch(bad):
            errors.append(f"PROBE_SERIAL_RE 放过了非法序列号：{bad!r}")
    if not policy.PROBE_SERIAL_RE.fullmatch("066EFF535252888367031637"):
        errors.append("PROBE_SERIAL_RE 误拒了合法 ST-Link 序列号")

    # 4. 源码 AST 静态红线检查（含裸 subprocess.run/Popen 检测）
    py_targets = [
        p for p in ROOT.rglob("*.py")
        if not any(part in (".venv", "__pycache__", "tests", ".git") for part in p.parts)
        and p.name != "check_governance.py"
    ]
    non_policy_sources: dict[str, str] = {}
    for p in py_targets:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        rel = p.relative_to(ROOT).as_posix()
        non_policy_sources[rel] = text
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            errors.append(f"{rel}: 语法错误 {exc}")
            continue
        is_prod = not (
            rel.startswith("tools/")
            or rel in ("test_bridge.py", "selftest.py")
            or rel.startswith("tests/")
        )
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        errors.append(f"{rel}:{node.lineno}: 检测到禁止的 shell=True 调用")
                    if rel.startswith(("directions/", "webapp/")) and kw.arg == "confirm_flash":
                        errors.append(f"{rel}:{node.lineno}: 检测到已废除的自审批参数 confirm_flash")
                if is_prod and rel not in SUBPROCESS_ALLOWLIST and isinstance(node.func, ast.Attribute):
                    if (
                        isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "subprocess"
                        and node.func.attr in ("run", "Popen", "call", "check_output", "check_call")
                    ):
                        errors.append(
                            f"{rel}:{node.lineno}: 生产代码禁止绕过 runtime.exec_cmd 直接调用 subprocess.{node.func.attr}"
                        )
            elif rel.startswith(("directions/", "webapp/")) and isinstance(node, ast.arg) and node.arg == "confirm_flash":
                errors.append(f"{rel}:{node.lineno}: 检测到已废除的自审批形参 confirm_flash")

    # 5. 文档—实现一致性防死代码断言（R2 / R4）
    for req_file in ("webapp/server.py", "webapp/runner.py"):
        if "settings" not in non_policy_sources.get(req_file, ""):
            errors.append(f"{req_file} 未接线 webapp/settings.py（死代码回归）")
    all_other = "\n".join(txt for rel, txt in non_policy_sources.items() if rel != "policy.py")
    for const_name in ("RETENTION_DAYS_RUNS", "RETENTION_DAYS_AUDIT", "MAX_OUT_SNAPSHOTS"):
        if const_name not in all_other:
            errors.append(f"policy.{const_name} 在生产代码中无任何调用点（保留期文档与实现不一致）")

    id_text = non_policy_sources.get("webapp/identity.py", "")
    if "OR session_id=?" in id_text:
        errors.append("webapp/identity.py: 仍存在明文/哈希双匹配漏洞 OR session_id=?")

    # 6. 版本与合规文档
    if verdict.ACCEPTANCE_VERSION < 3:
        errors.append(f"verdict.ACCEPTANCE_VERSION 应 >= 3，当前 {verdict.ACCEPTANCE_VERSION}")
    if not (ROOT / "docs" / "COMPLIANCE-AND-SECURITY.md").is_file():
        errors.append("缺少 docs/COMPLIANCE-AND-SECURITY.md")

    if errors:
        print("GOVERNANCE CHECK FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(
        f"GOVERNANCE CHECK OK: {len(policy.ENTRY_POINTS)} entry points, "
        f"{len(inv.get('tools') or [])} inventoried tools, "
        f"{len(py_targets)} python files scanned."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
