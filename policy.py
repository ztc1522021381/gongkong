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
FORBIDDEN_TOOL_NAMES = frozenset(
    {
        "flash_device",
        "write_register",
        "openocd",
        "jlink",
        "stlink",
        "shell",
        "delete_file",
    }
)

# --------------------------------------------------------------- 文件白名单 ---
EMBEDDED_WRITABLE_SUBDIRS = frozenset({"src", "lib", "include"})
EMBEDDED_WRITABLE_EXTS = frozenset({".c", ".h", ".cpp", ".hpp", ".cc", ".s", ".asm", ".inc"})
EMBEDDED_FORBIDDEN_FILENAMES = frozenset(
    {
        "platformio.ini",
        "requirements.json",
        "judge.py",
        "direction.yaml",
        "spec.json",
        "meta.json",
        "tests.json",
        "tests.last.json",
    }
)
# 外部 STM32 工程：明确去掉 .ini / .cmake / .txt（防改写构建脚本绕过 save_file 白名单）
EXT_READABLE_EXTS = frozenset(
    {
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".s",
        ".asm",
        ".inc",
        ".ioc",
        ".uvprojx",
        ".uvoptx",
        ".cproject",
        ".project",
        ".ini",
        ".cmake",
        ".txt",
        ".md",
        ".json",
        ".yaml",
        ".yml",
        ".ld",
        ".sct",
        ".map",
        ".log",
    }
)
EXT_WRITABLE_EXTS = frozenset(
    {
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".s",
        ".asm",
        ".inc",
        ".ld",
        ".sct",
    }
)
FIRMWARE_EXTS = frozenset({".elf", ".hex", ".bin", ".axf"})
COMSOL_EXPORT_EXTS = frozenset({".mph", ".csv", ".txt", ".png", ".svg", ".pdf", ".vtu", ".vtk", ".dat", ".xlsx"})
COMSOL_SAVE_EXTS = frozenset({".mph"})

# --------------------------------------------------------------- 硬件校验 ---
# 严格禁止空白、斜杠、前缀 '-'，防止 CLI 参数注入（如 -ob RDP=0xCC / -e all）
PROBE_SERIAL_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_-]{3,63}$")
HEX_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{1,16}$")

# --------------------------------------------------------------- 环境白名单 ---
SAFE_CHILD_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
)
# 用户附加 env 键名白名单前缀/集合（彻底拦截 npm_config_registry / UV_INDEX / GIT_CONFIG_* / LD_PRELOAD 等）
ALLOWED_EXTRA_ENV_KEYS = frozenset(
    {
        "LANG",
        "LC_ALL",
        "TERM",
        "LOG_LEVEL",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "COMSOL_BIN",
        "COMSOL_ALLOWED_ROOTS",
        "COMSOL_WORKSPACE",
        "NO_COLOR",
        "TZ",
    }
)
ALLOWED_EXTRA_ENV_PREFIXES = ("COMSOL_",)

BLOCKED_CHILD_ENV_KEYS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "PYTHONUSERBASE",
        "NODE_OPTIONS",
        "NODE_PATH",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "NPM_CONFIG_REGISTRY",
        "NPM_CONFIG_PREFIX",
        "PATH",
        "COMSPEC",
        "SHELL",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "API_KEY",
    }
)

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
    "read_",
    "get_",
    "list_",
    "lookup_",
    "inspect_",
    "diagnose_",
    "scan_",
    "check_",
    "probe_",
    "env_",
    "show_",
    "query_",
    "view_",
    "comsol_env_check",
    "comsol_scan_models",
    "comsol_inspect_",
    "comsol_evaluate",
    "comsol_list_selections",
    "comsol_get_parameters",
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
    r"erase.*(chip|flash|sector)|firmware upload|ota update|root password|ssh.*exec|delete file|"
    r"写入|烧录|刷写|擦除|删除|上传|执行命令|远程命令|寄存器|选项字节|下载固件|解锁|重置|重启|控制窗口|键盘|点击)",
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
    """按能力声明（优先）与严格保守规则并集返回工具 effects 列表。

    规则：
    1. FORBIDDEN 工具永远最高危，不可被声明降级。
    2. 即使提供了 declared_effects（如来自 mcp_tool_inventory.json），若名称/描述（含中文）
       新出现了高危关键字，也必须从严升级（防上游工具描述篡改/漂移导致只读绕过）。
    3. 未声明且不匹配白名单的未知工具名一律返回 [high_risk_unknown]（默认拒绝）。
    """
    name = (tool_name or "").strip().lower()
    desc = (description or "").strip()

    if is_forbidden_tool(name):
        return [EFFECT_WRITE_DEVICE, EFFECT_EXEC_HOST]

    escalated: list[str] = []
    if any(
        k in name
        for k in (
            "ssh_execute",
            "ssh_docker",
            "run_command",
            "exec_cmd",
            "shell",
            "powershell",
            "bash",
            "openocd_command",
            "debug_cmd",
        )
    ):
        escalated.append(EFFECT_EXEC_HOST)
    if any(
        k in name for k in ("click", "mouse", "type_text", "keyboard", "hotkey", "drag", "window_control", "launch_app")
    ):
        escalated.append(EFFECT_DESKTOP)
    if any(k in name for k in ("create_tcp", "create_rtu", "upload_ota")):
        escalated.extend([EFFECT_NETWORK_OUT, EFFECT_WRITE_DEVICE])
    if _DANGEROUS_KEYWORDS_RE.search(name) or _DESC_DANGEROUS_RE.search(desc):
        escalated.append(EFFECT_WRITE_DEVICE)

    if declared_effects:
        norm_decl = [str(e).strip() for e in declared_effects if str(e).strip()]
        if norm_decl:
            if escalated:
                # 声明与实时危险特征取并集，并剔除被升级的 read_host，绝不降级
                merged: list[str] = []
                for e in (*norm_decl, *escalated):
                    if e == EFFECT_READ_HOST:
                        continue
                    if e not in merged:
                        merged.append(e)
                return merged
            return norm_decl

    if escalated:
        # 去重保持顺序
        out: list[str] = []
        for e in escalated:
            if e not in out:
                out.append(e)
        return out
    # 严格白名单：只有明确匹配安全只读前缀、且名称和描述都不含危险词的才放行为 read_host
    if name.startswith(_READONLY_PREFIXES) and "write" not in name and "save" not in name:
        return [EFFECT_READ_HOST]
    # COMSOL 纯本机仿真建/改/求/网格工具（仅限内置白名单服务）
    if direction == "comsol_builtin" and name.startswith(
        (
            "comsol_open",
            "comsol_configure",
            "comsol_solve",
            "comsol_export",
            "comsol_save",
            "comsol_mesh",
            "comsol_import",
            "comsol_set_",
        )
    ):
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
        ("modbus", "Modbus 设备/网关"),
        ("simatic-s7", "西门子 S7 Classic"),
    ),
    "embedded": (
        ("offline", "仅离线仿真"),
        ("stm32-cube", "STM32CubeIDE / CubeProg"),
        ("stm32-keil", "Keil5 MDK"),
        ("openocd", "OpenOCD 调试器"),
        ("platformio", "PlatformIO"),
        ("ws63-nearlink", "星闪 WS63 / E528H (CMSIS-DAP)"),
        ("linux-ssh", "Linux SSH 目标板"),
    ),
}

# 可能接触真机/现场总线的方向（A5 启动双保险用）
LIVE_HARDWARE_DIRECTIONS = frozenset({"plc", "embedded"})

# A1：安全关键函数清单 —— check_governance.py 通过 AST 断言每项均在生产文件中有真实调用点
SAFETY_CRITICAL_FUNCTIONS: tuple[str, ...] = (
    "validate_for_listen",
    "valid_target",
    "verify_acceptance_gate",
    "consume_or_request",
    "consume_or_request_action",
    "check_st_safety",
    "check_ir_safety",
    "verify_audit_chain",
)

# A2：风险等级 × 必备控制项矩阵（单一事实来源）
RISK_CONTROLS_MATRIX: dict[str, tuple[str, ...]] = {
    "export_plc": ("admin_only", "acceptance_gate", "content_sha256", "code_sha256", "audit_hash_chain"),
    "flash_device": (
        "admin_only",
        "readonly_snapshot",
        "file_sha256",
        "probe_serial_regex",
        "sod_when_auth",
        "audit_hash_chain",
    ),
    "mcp_write_device": (
        "explicit_allowlist",
        "action_approval",
        "payload_sha256",
        "sod_when_auth",
        "audit_hash_chain",
    ),
    "mcp_exec_host": ("explicit_allowlist", "action_approval", "payload_sha256", "runtime_limits", "audit_hash_chain"),
    "mcp_desktop": ("explicit_allowlist", "action_approval", "payload_sha256", "audit_hash_chain"),
}


def valid_target(direction_id: str, target_id: str | None) -> str:
    """校验并返回合法的 target id，缺省/未知回退为 'offline'（fail-closed）。"""
    tid = (target_id or "").strip().lower()
    if not tid:
        return "offline"
    allowed = {k for k, _ in TARGETS_BY_DIRECTION.get((direction_id or "").strip().lower(), ())}
    return tid if tid in allowed else "offline"


def flag(name: str, default: bool = False) -> bool:
    """统一布尔环境开关读取（A-10：供方向包与内核共用单一入口，避免散落解析）。"""
    import os as _os

    raw = _os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def is_live_capable_mcp(enabled: bool, direction: str, targets: list[str] | tuple[str, ...] = ()) -> bool:
    """判断某个 MCP 服务是否可能挂载到真机目标（A-3：与 matches_target 口径严格对齐）。"""
    if not enabled:
        return False
    did = (direction or "").strip().lower()
    tlist = [str(t).strip().lower() for t in (targets or ()) if str(t).strip()]
    if did in LIVE_HARDWARE_DIRECTIONS:
        return True
    # direction="*" 且 targets 含 "*" 或任何非 offline 目标，同样可能被挂到 plc/embedded 真机 target
    return any(t == "*" or t != "offline" for t in tlist)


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

# 治理资产登记表（3.2：根治“声明了但没接线”）
# 键：SSOT / 锁文件 / 环境开关 / 审计锚点；值：(指定生产模块相对路径, 必须调用的函数/符号)
GOVERNANCE_ASSETS: dict[str, tuple[str, str]] = {
    "tools/mcp_tool_inventory.json": ("mcp_client.py", "lookup_declared_effects"),
    "config/mcp.lock.json": ("webapp/runner.py", "verify_lock"),
    "config/mcp.lock.json (writer)": ("plugins.py", "record_upgrade_lock"),
    "config/plugins.state.json": ("plugins.py", "discover_plugins"),
    "GK_ALLOW_NATIVE_PIO": ("directions/embedded/tools.py", "flag"),
    "GK_ENABLE_RENODE_SCRIPT": ("directions/embedded/tools.py", "flag"),
    "audit_anchors": ("webapp/server.py", "verify_audit_chain"),
    "policy.is_live_capable_mcp": ("webapp/server.py", "is_live_capable_mcp"),
    "webapp/settings.py": ("webapp/runner.py", "PlatformSettings"),
}

# ------------------------------------------------- 统一时限与上限（阶段 3.2） ---
from dataclasses import dataclass as _dataclass
import time as _time


@_dataclass(frozen=True)
class ExecutionLimits:
    step_timeout_s: float = 30.0
    tool_timeout_s: float = 120.0
    run_timeout_s: float = 240.0
    max_cycles: int = 10_000
    max_tests: int = 100
    max_mutants: int = 200
    max_source_bytes: int = 512 * 1024
    max_points: int = 500


DEFAULT_LIMITS_BY_DIRECTION: dict[str, ExecutionLimits] = {
    "plc": ExecutionLimits(step_timeout_s=30.0, tool_timeout_s=120.0, run_timeout_s=240.0),
    "embedded": ExecutionLimits(step_timeout_s=60.0, tool_timeout_s=600.0, run_timeout_s=900.0),
}


def validate_limits(lim: ExecutionLimits) -> None:
    """校验时限层级：单步时限 < 工具时限 < 运行时限（阶段 3.2）。"""
    if not (0 < lim.step_timeout_s < lim.tool_timeout_s < lim.run_timeout_s):
        raise ValueError(
            f"时限层级非法：必须满足 0 < step ({lim.step_timeout_s}s) < tool ({lim.tool_timeout_s}s) < run ({lim.run_timeout_s}s)"
        )


def limits_for_direction(direction_id: str | None) -> ExecutionLimits:
    lim = DEFAULT_LIMITS_BY_DIRECTION.get((direction_id or "plc").strip().lower(), DEFAULT_LIMITS_BY_DIRECTION["plc"])
    validate_limits(lim)
    return lim


def check_input_caps(
    *,
    cycles: int | None = None,
    tests_count: int | None = None,
    mutants_count: int | None = None,
    source_bytes: int | None = None,
    points_count: int | None = None,
    limits: ExecutionLimits | None = None,
) -> None:
    """统一输入上限校验：超限直接拒绝并明确报告上限值（阶段 3.2）。"""
    lim = limits or DEFAULT_LIMITS_BY_DIRECTION["plc"]
    if cycles is not None and int(cycles) > lim.max_cycles:
        raise ValueError(f"扫描周期数 {cycles} 超过上限 {lim.max_cycles}")
    if tests_count is not None and int(tests_count) > lim.max_tests:
        raise ValueError(f"用例数 {tests_count} 超过上限 {lim.max_tests}")
    if mutants_count is not None and int(mutants_count) > lim.max_mutants:
        raise ValueError(f"变异数 {mutants_count} 超过上限 {lim.max_mutants}")
    if source_bytes is not None and int(source_bytes) > lim.max_source_bytes:
        raise ValueError(f"源码大小 {source_bytes}B 超过上限 {lim.max_source_bytes}B")
    if points_count is not None and int(points_count) > lim.max_points:
        raise ValueError(f"点位数 {points_count} 超过上限 {lim.max_points}")


class Deadline:
    """单调时钟截止时间：向下传递剩余预算，杜绝多层超时互相打架（阶段 3.2）。"""

    def __init__(self, timeout_s: float):
        self.timeout_s = max(0.0, float(timeout_s))
        self.expires_at = _time.monotonic() + self.timeout_s

    def remaining(self, *, cap: float | None = None) -> float:
        rem = max(0.0, self.expires_at - _time.monotonic())
        return min(rem, float(cap)) if cap is not None else rem

    def expired(self) -> bool:
        return self.remaining() <= 0.0


# 默认保留期（天）与磁盘保护上限
RETENTION_DAYS_RUNS = 30
RETENTION_DAYS_AUDIT = 180
MAX_OUT_SNAPSHOTS = 100
