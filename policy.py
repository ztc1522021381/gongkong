"""全平台治理策略单一事实来源（Single Source of Truth）。

所有入口（Web / CLI / eval / dsh-plugin / COMSOL / MCP / 嵌入式）共用这里定义的：
  1. 禁用工具名与危险扩展名 / 合法子目录
  2. 探针序列号与十六进制烧录地址校验正则
  3. 基于 effects 的能力声明与风险分类（默认拒绝未知工具，绝不靠正则猜「放行」）
  4. 子进程允许与禁止的环境变量集合
  5. 入口矩阵与默认保留期
"""
from __future__ import annotations

import re

# --------------------------------------------------------------- 工具禁用 ---
FORBIDDEN_TOOL_NAMES = frozenset({
    "flash_device",
    "write_register",
    "openocd",
    "jlink",
    "stlink",
    "shell",
    "delete_file",
})

# --------------------------------------------------------------- 文件白名单 ---
EMBEDDED_WRITABLE_SUBDIRS = frozenset({"src", "lib", "include"})
EMBEDDED_WRITABLE_EXTS = frozenset({".c", ".h", ".cpp", ".hpp", ".cc", ".s", ".asm", ".inc"})
EMBEDDED_FORBIDDEN_FILENAMES = frozenset({
    "platformio.ini", "requirements.json", "judge.py", "direction.yaml",
    "spec.json", "meta.json", "tests.json", "tests.last.json",
})
# 外部 STM32 工程：明确去掉 .ini / .cmake / .txt（防改写构建脚本绕过 save_file 白名单）
EXT_READABLE_EXTS = frozenset({
    ".c", ".h", ".cpp", ".hpp", ".cc", ".s", ".asm", ".inc",
    ".ioc", ".uvprojx", ".uvoptx", ".cproject", ".project", ".ini",
    ".cmake", ".txt", ".md", ".json", ".yaml", ".yml", ".ld", ".sct", ".map", ".log",
})
EXT_WRITABLE_EXTS = frozenset({
    ".c", ".h", ".cpp", ".hpp", ".cc", ".s", ".asm", ".inc", ".ld", ".sct",
})
FIRMWARE_EXTS = frozenset({".elf", ".hex", ".bin", ".axf"})
COMSOL_EXPORT_EXTS = frozenset({".mph", ".csv", ".txt", ".png", ".svg", ".pdf", ".vtu", ".vtk", ".dat", ".xlsx"})
COMSOL_SAVE_EXTS = frozenset({".mph"})

# --------------------------------------------------------------- 硬件校验 ---
# 严格禁止空白、斜杠、前缀 '-'，防止 CLI 参数注入（如 -ob RDP=0xCC / -e all）
PROBE_SERIAL_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{3,63}$")
HEX_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{1,16}$")

# --------------------------------------------------------------- 环境白名单 ---
SAFE_CHILD_ENV_KEYS = (
    "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP",
    "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "LANG", "LC_ALL", "PYTHONUTF8", "PYTHONIOENCODING",
)
# 用户附加 env 键名白名单前缀/集合（彻底拦截 npm_config_registry / UV_INDEX / GIT_CONFIG_* / LD_PRELOAD 等）
ALLOWED_EXTRA_ENV_KEYS = frozenset({
    "LANG", "LC_ALL", "TERM", "LOG_LEVEL", "PYTHONUTF8", "PYTHONIOENCODING",
    "COMSOL_BIN", "COMSOL_ALLOWED_ROOTS", "COMSOL_WORKSPACE",
    "NO_COLOR", "TZ",
})
ALLOWED_EXTRA_ENV_PREFIXES = ("COMSOL_",)

BLOCKED_CHILD_ENV_KEYS = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH",
    "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONUSERBASE",
    "NODE_OPTIONS", "NODE_PATH",
    "UV_INDEX", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL",
    "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL",
    "NPM_CONFIG_REGISTRY", "NPM_CONFIG_PREFIX",
    "PATH", "COMSPEC", "SHELL",
    "DEEPSEEK_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "API_KEY",
})

# --------------------------------------------------------------- 风险与 effects ---
# 默认策略：未显式登记为 safe read 的未知工具一律 DENY（fail-closed）
EFFECT_READ_HOST = "read_host"
EFFECT_WRITE_HOST = "write_host"
EFFECT_EXEC_HOST = "exec_host"
EFFECT_WRITE_DEVICE = "write_device"
EFFECT_NETWORK_OUT = "network_out"
EFFECT_DESKTOP = "desktop_control"
EFFECT_UNKNOWN = "high_risk_unknown"

_READONLY_PREFIXES = (
    "read_", "get_", "list_", "lookup_", "inspect_", "diagnose_",
    "scan_", "check_", "probe_", "env_", "show_", "query_", "view_",
    "comsol_env_check", "comsol_scan_models", "comsol_inspect_", "comsol_evaluate",
    "comsol_list_selections", "comsol_get_parameters",
)
_DANGEROUS_KEYWORDS_RE = re.compile(
    r"(flash|erase|wipe|program|upload|ota|write_mem|write_reg|mem_write|"
    r"write_coil|write_holding|write_input|write_discrete|write_peripheral|write_variable|"
    r"write_u\d+|write_file|delete|remove|unlock|option_byte|mass_erase|chip_erase|"
    r"ssh_execute|ssh_docker|ssh_add_cron|ssh_kill|ssh_manage|ssh_install|ssh_sed|"
    r"ssh_file_perm|ssh_change_owner|ssh_save_cred|install_|start_openocd|set_perm|"
    r"halt|resume|reset|step|debug_cmd|debug_exec|shell|exec|run_command|command|"
    r"powershell|bash|click|mouse|type_text|keyboard|hotkey|key_press|drag|"
    r"launch_app|window_control|create_tcp|create_rtu|s7_call|s7_pipeline|load_firmware|"
    r"pkg_install|pkg_update|save_cred)",
    re.I,
)
_DESC_DANGEROUS_RE = re.compile(
    r"(arbitrary command|remote command|execute command|write.*(flash|register|memory|coil|plc)|"
    r"erase.*(chip|flash|sector)|firmware upload|ota update|root password|ssh.*exec|delete file)",
    re.I,
)


def is_forbidden_tool(name: str) -> bool:
    """识别直接工具名与 mcp__<srv>__<tool> 形式的禁用危险工具。"""
    raw = (name or "").strip().lower()
    if raw in FORBIDDEN_TOOL_NAMES:
        return True
    if raw.startswith("mcp__"):
        tail = raw.split("__", 2)[-1]
        if tail in FORBIDDEN_TOOL_NAMES:
            return True
    return False


def classify_tool_effects(
    tool_name: str,
    description: str = "",
    *,
    direction: str = "",
    declared_effects: list[str] | None = None,
) -> list[str]:
    """按能力声明（优先）或严格保守规则返回工具 effects 列表。

    未知工具名不再默认放行为 read，而是返回 [high_risk_unknown]（默认拒绝）。
    """
    if declared_effects:
        return [str(e).strip() for e in declared_effects if str(e).strip()]
    name = (tool_name or "").strip().lower()
    desc = (description or "").strip()

    if is_forbidden_tool(name):
        return [EFFECT_WRITE_DEVICE, EFFECT_EXEC_HOST]
    if any(k in name for k in ("ssh_execute", "ssh_docker", "run_command", "exec_cmd", "shell", "powershell", "bash", "openocd_command", "debug_cmd")):
        return [EFFECT_EXEC_HOST]
    if any(k in name for k in ("click", "mouse", "type_text", "keyboard", "hotkey", "drag", "window_control", "launch_app")):
        return [EFFECT_DESKTOP]
    if any(k in name for k in ("create_tcp", "create_rtu", "upload_ota")):
        return [EFFECT_NETWORK_OUT, EFFECT_WRITE_DEVICE]
    if _DANGEROUS_KEYWORDS_RE.search(name) or _DESC_DANGEROUS_RE.search(desc):
        return [EFFECT_WRITE_DEVICE]
    # 严格白名单：只有明确匹配安全只读前缀、且名称和描述都不含危险词的才放行为 read_host
    if name.startswith(_READONLY_PREFIXES) and "write" not in name and "save" not in name:
        return [EFFECT_READ_HOST]
    # COMSOL 纯本机仿真建/改/求/网格工具（仅限内置白名单服务）
    if direction == "comsol_builtin" and name.startswith((
        "comsol_open", "comsol_configure", "comsol_solve", "comsol_export",
        "comsol_save", "comsol_mesh", "comsol_import", "comsol_set_",
    )):
        return [EFFECT_WRITE_HOST]
    return [EFFECT_UNKNOWN]


def is_effect_auto_allowed(effects: list[str]) -> bool:
    """无显式授权时，只自动放行纯只读工具。"""
    return bool(effects) and all(e == EFFECT_READ_HOST for e in effects)


def requires_approval(effects: list[str]) -> bool:
    return any(e in (EFFECT_WRITE_DEVICE, EFFECT_EXEC_HOST, EFFECT_DESKTOP, EFFECT_UNKNOWN) for e in (effects or []))


# --------------------------------------------------------------- 目标平台路由 ---
TARGETS_BY_DIRECTION: dict[str, tuple[tuple[str, str], ...]] = {
    "plc": (
        ("offline", "仅离线仿真"),
        ("siemens-tia", "西门子博图 TIA"),
        ("mitsubishi-gxw2", "三菱 GX Works2"),
        ("mitsubishi-gxw3", "三菱 GX Works3"),
    ),
    "embedded": (
        ("offline", "仅离线仿真"),
        ("stm32-cube", "STM32CubeIDE / CubeProg"),
        ("stm32-keil", "Keil5 MDK"),
        ("openocd", "OpenOCD 调试器"),
        ("platformio", "PlatformIO"),
    ),
}


def valid_target(direction_id: str, target_id: str | None) -> str:
    """校验并返回合法的 target id，缺省/未知回退为 'offline'（fail-closed）。"""
    tid = (target_id or "").strip().lower()
    if not tid:
        return "offline"
    allowed = {k for k, _ in TARGETS_BY_DIRECTION.get((direction_id or "").strip().lower(), ())}
    return tid if tid in allowed else "offline"


# --------------------------------------------------------------- 入口矩阵 ---
ENTRY_POINTS: tuple[str, ...] = (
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
)

# 默认保留期（天）与磁盘保护上限
RETENTION_DAYS_RUNS = 30
RETENTION_DAYS_AUDIT = 180
MAX_OUT_SNAPSHOTS = 100
