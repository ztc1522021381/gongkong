"""全平台治理不变量自动化检查（供 CI 与本地复审前执行，A1/A2/N11/N12/N13 增强版）。

检查项：
  1. policy.ENTRY_POINTS 与预期 11 入口集合精确一致
  2. tools/mcp_tool_inventory.json 中**全部** decision 类型与 policy.py 决策一致（N11）
  3. 生产代码（含登记在 ENTRY_POINTS 的 tools/ 入口脚本，N12）零 shell=True / confirm_flash / 裸 subprocess
  4. policy.SAFETY_CRITICAL_FUNCTIONS 每个函数必须在非 test/tools 生产文件中有真实调用点（A1）
  5. policy.RISK_CONTROLS_MATRIX 覆盖全部高危动作类别（A2）
  6. webapp/settings.py 必须被 webapp/server.py 与 webapp/runner.py 真实引用
  7. policy.RETENTION_DAYS_* / MAX_OUT_SNAPSHOTS 必须被生产代码真实引用
  8. docs/COMPLIANCE-AND-SECURITY.md 版本号必须与 pyproject.toml 一致（N13）
  9. identity.py 严禁明文会话兜底 OR session_id=?
 10. PROBE_SERIAL_RE 严格拒绝空白与命令行选项注入
"""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import policy  # noqa: E402
import verdict  # noqa: E402

EXPECTED_ENTRY_POINTS = frozenset(
    {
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
    }
)

# 允许直接调用 subprocess.Popen/run 的基础设施文件（其余生产代码含入口 tools/ 必须经 runtime.exec_cmd）
SUBPROCESS_ALLOWLIST = frozenset(
    {
        "runtime.py",
        "gk/kernel/runtime.py",
        "mcp_client.py",  # 双向 stdio JSON-RPC，已接入 runtime.attach_job / kill_tree / start_new_session
    }
)

KNOWN_DECISIONS = frozenset(
    {
        "forbidden",
        "deny_by_default",
        "allow_read",
        "require_allowlist",
        "require_snapshot_approval",
        "allow_sandbox_only",
        "allow_sandbox_exec",
        "disabled_use_firmware_snapshot",
        "disabled_by_default",
    }
)


def _pyproject_version() -> str:
    txt = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', txt, re.M)
    return m.group(1) if m else ""


def main() -> int:
    errors: list[str] = []

    # 1. 入口清单精确集合比对
    actual_entries = frozenset(policy.ENTRY_POINTS)
    if actual_entries != EXPECTED_ENTRY_POINTS:
        missing = sorted(EXPECTED_ENTRY_POINTS - actual_entries)
        extra = sorted(actual_entries - EXPECTED_ENTRY_POINTS)
        errors.append(f"policy.ENTRY_POINTS 集合漂移: missing={missing} extra={extra}")

    # 2. MCP 工具清单全量 decision 类型一致性（N11）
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
            effs = list(row.get("effects") or [])
            by_key[(srv, name)] = row
            if dec not in KNOWN_DECISIONS:
                errors.append(f"清单存在未知 decision 类型：{srv}.{name} -> {dec!r}")
                continue
            direction = "comsol_builtin" if srv == "comsol-stdio-mcp" else ""
            effects = policy.classify_tool_effects(name, direction=direction)
            if dec == "forbidden" and not policy.is_forbidden_tool(name):
                errors.append(f"清单标记 forbidden 但 policy 未禁用：{name}")
            elif dec == "deny_by_default":
                if not effs:
                    errors.append(f"清单缺少 effects 声明：{srv}.{name}")
                if policy.is_effect_auto_allowed(effects) and "read_host" not in effs:
                    errors.append(f"高危/未知工具被 policy 自动放行：{srv}.{name} -> {effects}")
            elif dec == "allow_read" and srv != "builtin":
                if "read_host" not in effs:
                    errors.append(f"allow_read 工具必须声明 read_host：{srv}.{name} -> {effs}")
            elif dec == "require_snapshot_approval" and "write_device" not in effs:
                errors.append(f"require_snapshot_approval 工具必须声明 write_device：{srv}.{name} -> {effs}")
            elif dec == "allow_sandbox_only" and "write_host" not in effs:
                errors.append(f"allow_sandbox_only 工具必须声明 write_host：{srv}.{name} -> {effs}")
            elif dec == "allow_sandbox_exec" and "exec_host" not in effs:
                errors.append(f"allow_sandbox_exec 工具必须声明 exec_host：{srv}.{name} -> {effs}")
        for bname in ("validate_st", "simulate_st"):
            brow = by_key.get(("builtin", bname))
            if not brow or "exec_host" not in (brow.get("effects") or []):
                errors.append(f"清单中 {bname} 必须声明 exec_host effect（实际：{brow}）")

    # 3. 风险矩阵覆盖检查（A2）
    for key in ("export_plc", "flash_device", "mcp_write_device", "mcp_exec_host", "mcp_desktop"):
        if not policy.RISK_CONTROLS_MATRIX.get(key):
            errors.append(f"policy.RISK_CONTROLS_MATRIX 缺少必填项：{key}")

    # 4. 探针序列号注入拦截
    for bad in ("12345678 -ob RDP=0xCC", "-e all", "abc def", "12345/../../x"):
        if policy.PROBE_SERIAL_RE.fullmatch(bad):
            errors.append(f"PROBE_SERIAL_RE 放过了非法序列号：{bad!r}")
    if not policy.PROBE_SERIAL_RE.fullmatch("066EFF535252888367031637"):
        errors.append("PROBE_SERIAL_RE 误拒了合法 ST-Link 序列号")

    # 5. 源码 AST 静态红线检查（含登记在 ENTRY_POINTS 的 tools/ 入口脚本，N12）
    py_targets = [
        p
        for p in ROOT.rglob("*.py")
        if not any(part in (".venv", "__pycache__", "tests", ".git") for part in p.parts)
        and p.name != "check_governance.py"
    ]
    non_policy_sources: dict[str, str] = {}
    called_by_file: dict[str, set[str]] = {}
    for p in py_targets:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
        rel = p.relative_to(ROOT).as_posix()
        non_policy_sources[rel] = text
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as exc:
            errors.append(f"{rel}: 语法错误 {exc}")
            continue
        is_entry_tool = rel in EXPECTED_ENTRY_POINTS
        is_prod = is_entry_tool or not (
            rel.startswith("tools/") or rel in ("test_bridge.py", "selftest.py") or rel.startswith("tests/")
        )
        file_calls = called_by_file.setdefault(rel, set())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if is_prod:
                    if isinstance(node.func, ast.Name):
                        file_calls.add(node.func.id)
                    elif isinstance(node.func, ast.Attribute):
                        file_calls.add(node.func.attr)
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
            elif (
                rel.startswith(("directions/", "webapp/")) and isinstance(node, ast.arg) and node.arg == "confirm_flash"
            ):
                errors.append(f"{rel}:{node.lineno}: 检测到已废除的自审批形参 confirm_flash")

    # 6. A1/A-7 安全关键函数**指定模块**可达性检查（防同名函数或死分支蒙混过关）
    expected_call_sites: dict[str, tuple[str, ...]] = {
        "validate_for_listen": ("webapp/server.py",),
        "valid_target": ("webapp/server.py",),
        "verify_acceptance_gate": ("exporters/tia_scl.py",),
        "consume_or_request": ("directions/embedded/desktop_bridge.py",),
        "consume_or_request_action": ("mcp_client.py",),
        "check_st_safety": ("exporters/tia_scl.py",),
        "check_ir_safety": ("run_plc.py",),
        "verify_audit_chain": ("webapp/server.py",),
    }
    for fn_name in policy.SAFETY_CRITICAL_FUNCTIONS:
        sites = expected_call_sites.get(fn_name)
        if sites:
            if not any(fn_name in called_by_file.get(sf, set()) for sf in sites):
                errors.append(f"安全关键函数 {fn_name}() 未在指定生产模块 {list(sites)} 中找到调用点（A-7）")
        elif not any(fn_name in cs for cs in called_by_file.values()):
            errors.append(f"安全关键函数 {fn_name}() 在生产代码中无真实调用点（A1 死代码风险）")

    # 6b. A-10 确保关键配置单轨：运行时声明清单必须被 mcp_client 读取，且开关经 policy.flag
    if "mcp_tool_inventory.json" not in non_policy_sources.get("mcp_client.py", ""):
        errors.append("mcp_client.py 未在运行时读取 tools/mcp_tool_inventory.json（A-1 断链）")
    if "is_live_capable_mcp" not in called_by_file.get("webapp/server.py", set()):
        errors.append("webapp/server.py 未使用 policy.is_live_capable_mcp（A-3 口径不一致）")

    # 6c. 治理资产登记表校验（3.2：防“声明了但没接线”，含 P-1 verify_lock）
    for asset_name, (mod_rel, symbol_name) in policy.GOVERNANCE_ASSETS.items():
        if mod_rel not in non_policy_sources:
            errors.append(f"治理资产 {asset_name} 登记的消费模块不存在：{mod_rel}")
            continue
        called = called_by_file.get(mod_rel, set())
        src_txt = non_policy_sources.get(mod_rel, "")
        if symbol_name not in called and symbol_name not in src_txt:
            errors.append(f"治理资产 {asset_name} 未在指定模块 {mod_rel} 中找到生产消费点 {symbol_name}（未接线风险）")
        elif asset_name == "config/mcp.lock.json" and symbol_name not in called:
            errors.append(f"插件锁校验 {symbol_name}() 必须出现在 {mod_rel} 的调用点集合里（P-1）")

    # 6d. R13 内置 MCP 预设必须锁定 commit SHA / 包版本
    import mcp_client  # noqa: PLC0415

    sha_pin_re = re.compile(r"@[0-9a-f]{40}$", re.I)
    for preset in mcp_client.ALL_MCP_PRESETS:
        pid = str(preset.get("id") or "?")
        cmd = Path(str(preset.get("command") or "")).name.lower()
        pargs = [str(x) for x in (preset.get("args") or [])]
        for a in pargs:
            if a.startswith("git+https://") and not sha_pin_re.search(a):
                errors.append(f"R13 预设 {pid} 的 git+https 参数未锁定 40 位 commit SHA：{a}")
        if cmd.startswith("npx") and pargs:
            pkg = pargs[-1]
            if "@" not in pkg.lstrip("@"):
                errors.append(f"R13 预设 {pid} 的 npx 包未锁定版本：{pkg}")

    # 6e. P-7 / §4.1 禁止生产代码无声绕过 strict_allowlist
    for rel, txt in non_policy_sources.items():
        if rel.startswith("tools/") or rel in ("test_bridge.py", "selftest.py"):
            continue
        if "strict_allowlist=False" in txt or "strict_allowlist: bool = False" in txt:
            errors.append(f"{rel}: 禁止生产代码硬编码 strict_allowlist=False（P-7 / §4.1）")

    # 6f. 阶段 2.7：禁止在 webapp/identity.py 之外直接调用 _conn()（必须用自动关闭连接的 _db()）
    for rel, txt in non_policy_sources.items():
        if rel == "webapp/identity.py" or rel.startswith("tools/") or rel in ("test_bridge.py", "selftest.py"):
            continue
        if "_conn(" in txt:
            errors.append(f"{rel}: 禁止直接调用 _conn()，请改用 identity._db()（阶段 2.7 连接泄漏风险）")

    # 7. 文档—实现一致性防死代码断言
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

    # 8. 版本与合规文档一致性（N13）
    if verdict.ACCEPTANCE_VERSION < 3:
        errors.append(f"verdict.ACCEPTANCE_VERSION 应 >= 3，当前 {verdict.ACCEPTANCE_VERSION}")
    doc_path = ROOT / "docs" / "COMPLIANCE-AND-SECURITY.md"
    if not doc_path.is_file():
        errors.append("缺少 docs/COMPLIANCE-AND-SECURITY.md")
    else:
        py_ver = _pyproject_version()
        doc_head = doc_path.read_text(encoding="utf-8").splitlines()[:5]
        if py_ver and not any(f"v{py_ver}" in ln or py_ver in ln for ln in doc_head):
            errors.append(f"docs/COMPLIANCE-AND-SECURITY.md 顶部版本与 pyproject.toml ({py_ver}) 不一致（N13）")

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
