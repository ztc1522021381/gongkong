"""通用 MCP Client 桥接层：零第三方依赖连接外部开源 MCP Server（stdio / HTTP）。

用于将 GitHub 开源的嵌入式 / STM32 / Keil / Cube 调试 MCP 服务挂载进 gongkong Agent：
  - konbakuyomu/pyocd-debug-mcp       (pyOCD + CMSIS-DAP/ST-Link)
  - adancurusul/embedded-debugger-mcp (probe-rs / OpenOCD + HardFault)
  - microhenrio/openocd-mcp           (OpenOCD + DWARF/SVD)
  - Helistana/mcp-stm32cubeide-server (CubeMX / CubeIDE / CubeProgrammer)
  - Klievan/jlink-mcp                 (SEGGER J-Link + RTT)
  - CursorTouch/Windows-MCP           (桌面窗口 UI 兜底)

安全原则：
  1. 只有配置显式启用（enabled=true）的服务才会被拉起。
  2. 所有工具经 namespace 前缀 `mcp__<server>__<tool>` 暴露，支持 allowed_tools / blocked_tools 过滤。
  3. 每个服务与每次工具调用都有严格超时，结束时无条件回收子进程。
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "gongkong-mcp-client", "version": "1.0.0"}
_SAFE_IDENT_RE = re.compile(r"[^A-Za-z0-9_-]+")


class McpError(RuntimeError):
    """MCP 传输、握手或调用异常。"""


# ---------------- 开源 STM32 / Keil / Cube MCP 预设清单 ----------------
STM32_MCP_PRESETS: list[dict[str, Any]] = [
    {
        "id": "pyocd-debug-mcp",
        "name": "pyocd-debug-mcp (ST-Link / CMSIS-DAP 真机调试)",
        "repo": "konbakuyomu/pyocd-debug-mcp",
        "transport": "stdio",
        "command": "uvx",
        "args": [
            "--from",
            "git+https://github.com/konbakuyomu/pyocd-debug-mcp@6fa8b04e3affca40a5a5dd961a9ad14b82090ba0",
            "pyocd-debug-mcp",
        ],
        "direction": "embedded",
        "timeout_s": 60,
        "description": "Python + pyOCD：约 58 个调试工具，支持烧录、断点、HardFault 自动解码、FreeRTOS 栈检查、SVD 外设寄存器、RTT。",
    },
    {
        "id": "embedded-debugger-mcp",
        "name": "embedded-debugger-mcp (probe-rs / OpenOCD)",
        "repo": "adancurusul/embedded-debugger-mcp",
        "transport": "stdio",
        "command": "embedded-debugger-mcp",
        "args": [],
        "direction": "embedded",
        "timeout_s": 60,
        "description": "Rust 高性能调试器 MCP：原生支持 probe-rs 与 OpenOCD，兼容 ST-Link V2/V3、J-Link、DAPLink，带 diagnose_fault。",
    },
    {
        "id": "openocd-mcp",
        "name": "openocd-mcp (OpenOCD + DWARF/SVD)",
        "repo": "microhenrio/openocd-mcp",
        "transport": "stdio",
        "command": "uvx",
        "args": [
            "--from",
            "git+https://github.com/microhenrio/openocd-mcp@2e3307f4b5e617e8ca7100a91b8ad9cf6ca889b9",
            "openocd-mcp",
        ],
        "direction": "embedded",
        "timeout_s": 60,
        "description": "轻量 Python OpenOCD MCP：支持 ELF 符号读写变量、SVD 外设寄存器检查与 halt/step/flash。",
    },
    {
        "id": "stm32cubeide-mcp",
        "name": "mcp-stm32cubeide-server (CubeMX / CubeIDE / 烧录)",
        "repo": "Helistana/mcp-stm32cubeide-server",
        "transport": "stdio",
        "command": "uvx",
        "args": [
            "--from",
            "git+https://github.com/Helistana/mcp-stm32cubeide-server@860d90bf539415cd9ca9edbafc4a163e0bd8965b",
            "mcp-stm32cubeide-server",
        ],
        "direction": "embedded",
        "timeout_s": 120,
        "description": "打通 .ioc 生成、STM32CubeIDE 无头编译、STM32_Programmer_CLI 烧录及 GDB/OpenOCD 诊断。",
    },
    {
        "id": "jlink-mcp",
        "name": "jlink-mcp (SEGGER J-Link + RTT)",
        "repo": "Klievan/jlink-mcp",
        "transport": "stdio",
        "command": "npx",
        "args": ["-y", "jlink-mcp@0.8.0"],
        "direction": "embedded",
        "timeout_s": 60,
        "description": "Node.js 驱动 J-Link / OpenOCD，擅长 RTT 实时日志过滤、Flash 烧录与 Cortex-M 异常分析。",
    },
    {
        "id": "windows-mcp",
        "name": "Windows-MCP (Keil5 / CubeMX 桌面 GUI 兜底)",
        "repo": "CursorTouch/Windows-MCP",
        "transport": "stdio",
        "command": "uvx",
        "args": ["windows-mcp"],
        "direction": "embedded",
        "timeout_s": 60,
        "description": "桌面 UI 自动化兜底：当必须点击 Keil5 逻辑分析仪或 CubeMX 图形界面时使用（建议配合工作区窗口白名单）。",
    },
]

# ---------------- COMSOL Multiphysics 零端口 stdio MCP 预设 ----------------
COMSOL_MCP_PRESETS: list[dict[str, Any]] = [
    {
        "id": "comsol-stdio-mcp",
        "name": "[COMSOL] 本机 stdio MCP（零端口 · SolidWorks 导入/边界/网格/求解）",
        "repo": "local/tools/comsol_mcp_server.py",
        "transport": "stdio",
        "command": sys.executable,
        "args": ["tools/comsol_mcp_server.py"],
        "direction": "*",
        "targets": ["offline"],
        "timeout_s": 600,
        "description": "内置零端口 stdio COMSOL MCP：支持 SolidWorks/STEP 导入、Named Selection 与边界条件调试、气隙/局部网格剖分质量检查、求解与求值。",
    },
    {
        "id": "comsol-mph-mcp",
        "name": "[COMSOL] comsol-mph-mcp (ai55798-oss / MPh 扫参与瞬态)",
        "repo": "ai55798-oss/comsol-mph-mcp",
        "transport": "stdio",
        "command": "uvx",
        "args": [
            "--from",
            "git+https://github.com/ai55798-oss/comsol-mph-mcp@3a4c560877ddcbd789c8e7bbc67c565cf714e58f",
            "comsol-mph-mcp",
        ],
        "direction": "*",
        "timeout_s": 120,
        "description": "GitHub 开源 COMSOL MPh MCP：参数扫描、瞬态研究、收敛诊断与离线 Mock 后端。",
    },
    {
        "id": "comsol-multiphysics-mcp",
        "name": "[COMSOL] COMSOL_Multiphysics_MCP (wjc9011 / 全流程建模)",
        "repo": "wjc9011/COMSOL_Multiphysics_MCP",
        "transport": "stdio",
        "command": "uvx",
        "args": [
            "--from",
            "git+https://github.com/wjc9011/COMSOL_Multiphysics_MCP@4cc1185d3a4612ce07e50f3d05b5ef1e31be14f7",
            "comsol-mcp",
        ],
        "direction": "*",
        "timeout_s": 120,
        "description": "GitHub 开源 COMSOL 全流程 MCP：几何建模、物理场配置、网格划分、求解与结果评估。",
    },
]

ALL_MCP_PRESETS: list[dict[str, Any]] = [*STM32_MCP_PRESETS, *COMSOL_MCP_PRESETS]


def _sanitize_ident(raw: str, limit: int = 32) -> str:
    s = _SAFE_IDENT_RE.sub("_", (raw or "").strip()).strip("_-")
    return (s or "srv")[:limit]


def make_exposed_name(server_id: str, tool_name: str) -> str:
    """生成合法的工具名 `mcp__<server>__<tool>`（≤64 字符，符合函数调用规范）。"""
    srv = _sanitize_ident(server_id, 20)
    tl = _sanitize_ident(tool_name, 36)
    return f"mcp__{srv}__{tl}"[:64]


@dataclass
class McpServerConfig:
    id: str
    name: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = False
    direction: str = "embedded"
    targets: list[str] = field(default_factory=list)
    timeout_s: float = 60.0
    allowed_tools: list[str] = field(default_factory=list)
    blocked_tools: list[str] = field(default_factory=list)
    required_env: list[str] = field(default_factory=list)
    allow_private: bool = False
    description: str = ""
    repo: str = ""

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "McpServerConfig":
        sid = _sanitize_ident(str(raw.get("id") or raw.get("name") or "mcp"), 24)
        return cls(
            id=sid,
            name=str(raw.get("name") or sid),
            transport=str(raw.get("transport") or ("http" if raw.get("url") else "stdio")).lower(),
            command=str(raw.get("command") or "").strip(),
            args=[str(x) for x in (raw.get("args") or [])],
            env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
            cwd=str(raw.get("cwd") or "").strip(),
            url=str(raw.get("url") or "").strip(),
            headers={str(k): str(v) for k, v in (raw.get("headers") or {}).items()},
            enabled=_safe_bool(raw.get("enabled", False)),
            direction=str(raw.get("direction") or "embedded").strip() or "embedded",
            targets=[str(x).strip().lower() for x in (raw.get("targets") or []) if str(x).strip()],
            timeout_s=max(5.0, min(float(raw.get("timeout_s") or 60.0), 600.0)),
            allowed_tools=[str(x) for x in (raw.get("allowed_tools") or []) if str(x).strip()],
            blocked_tools=[str(x) for x in (raw.get("blocked_tools") or []) if str(x).strip()],
            required_env=[str(x) for x in (raw.get("required_env") or []) if str(x).strip()],
            allow_private=_safe_bool(raw.get("allow_private", False)),
            description=str(raw.get("description") or ""),
            repo=str(raw.get("repo") or ""),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
            "cwd": self.cwd,
            "url": self.url,
            "headers": dict(self.headers),
            "enabled": self.enabled,
            "direction": self.direction,
            "targets": list(self.targets),
            "timeout_s": self.timeout_s,
            "allowed_tools": list(self.allowed_tools),
            "blocked_tools": list(self.blocked_tools),
            "required_env": list(self.required_env),
            "allow_private": self.allow_private,
            "description": self.description,
            "repo": self.repo,
        }

    def matches_target(self, direction_id: str, target_id: str | None = None) -> bool:
        """按 (direction, target) 精确匹配 MCP 服务（P0-3：空 targets 默认 fail-closed）。

        - direction 必须为目标方向或 '*'
        - 当 target_id == 'offline' 时，仅保留方向为 '*' 的纯离线辅助仿真服务（如 COMSOL）
        - 当指定具体 target_id（如 'siemens-tia'）时：
          - 空 targets → 拒绝挂载（fail-closed，防止未声明服务混入）
          - 显式 targets=['*'] 或包含 target_id → 允许挂载
        """
        did = (direction_id or "plc").strip().lower()
        if not self.enabled or self.direction not in (did, "*"):
            return False
        tid = (target_id or "").strip().lower()
        if not tid:
            return True
        if tid == "offline":
            return self.direction == "*" and (not self.targets or "offline" in self.targets or "*" in self.targets)
        if not self.targets:
            return False
        return "*" in self.targets or tid in self.targets

    def tool_effects(self, tool_name: str, description: str = "") -> list[str]:
        import policy as _pol

        declared = lookup_declared_effects(self.id, tool_name)
        return _pol.classify_tool_effects(
            tool_name,
            description,
            direction="comsol_builtin" if self.id.lower().startswith("comsol") else self.direction,
            declared_effects=declared,
        )

    def tool_needs_approval(self, tool_name: str, description: str = "") -> bool:
        import policy as _pol

        return _pol.requires_approval(self.tool_effects(tool_name, description))

    def tool_permitted(self, tool_name: str, description: str = "") -> bool:
        """是否可**免审批直接执行**（高危/未知工具即使在 allowed_tools 里也返回 False）。"""
        import policy as _pol

        if _pol.is_forbidden_tool(tool_name):
            return False
        if tool_name in self.blocked_tools:
            return False
        effects = self.tool_effects(tool_name, description)
        # R3/S3：显式 allowed_tools 绝不能绕过 effects 审批拦截（高危/未知工具必须走审批单）
        if _pol.requires_approval(effects):
            return False
        if self.allowed_tools:
            return tool_name in self.allowed_tools
        # 未显式配置 allowed_tools 时：严格默认拒绝！仅自动放行纯只读工具（M12/N6）
        return _pol.is_effect_auto_allowed(effects)

    def tool_mountable(self, tool_name: str, description: str = "") -> bool:
        """是否可挂载进工具箱（P0-2：显式 allowlist 的高危工具挂载后在 call() 拦截建审批单）。"""
        import policy as _pol

        if _pol.is_forbidden_tool(tool_name):
            return False
        if tool_name in self.blocked_tools:
            return False
        if self.tool_permitted(tool_name, description):
            return True
        # 只有显式列在 allowed_tools 里的高危/未知工具才挂载（供 call() 触发审批流，未批准一律 no-op）
        return bool(self.allowed_tools and tool_name in self.allowed_tools)


# ---------------- 本机 STM32 / Keil / Cube 工具链探测 ----------------
def _probe_exe(configured: str, names: list[str], common_paths: list[str]) -> str | None:
    if configured and Path(configured).exists():
        return str(Path(configured))
    for n in names:
        hit = shutil.which(n)
        if hit:
            return hit
    for p in common_paths:
        if Path(p).exists():
            return p
    return None


def _glob_cubeide() -> list[str]:
    out: list[str] = []
    for base in (Path("C:/ST"), Path("D:/ST"), Path("C:/Program Files/STMicroelectronics")):
        if base.is_dir():
            for d in sorted(base.glob("STM32CubeIDE*"), reverse=True):
                for rel in (
                    "STM32CubeIDE/stm32cubeidec.exe",
                    "STM32CubeIDE/stm32cubeide.exe",
                    "stm32cubeidec.exe",
                    "stm32cubeide",
                ):
                    cand = d / rel
                    if cand.exists():
                        out.append(str(cand))
    return out


def probe_stm32_toolchains(custom: dict[str, Any] | None = None) -> dict[str, Any]:
    """探测桌面 Keil5 / STM32Cube / 调试器 CLI 与 MCP 运行时是否就绪。"""
    cfg = custom or {}
    tools = {
        "keil_uv4": _probe_exe(
            str(cfg.get("keil_uv4") or ""),
            ["UV4.exe", "UV4"],
            [
                r"C:\Keil_v5\UV4\UV4.exe",
                r"D:\Keil_v5\UV4\UV4.exe",
                r"E:\Keil_v5\UV4\UV4.exe",
                r"C:\Program Files\Keil_v5\UV4\UV4.exe",
            ],
        ),
        "cubemx": _probe_exe(
            str(cfg.get("cubemx") or ""),
            ["STM32CubeMX.exe", "STM32CubeMX"],
            [
                r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeMX\STM32CubeMX.exe",
                r"D:\STM32CubeMX\STM32CubeMX.exe",
            ],
        ),
        "cubeide": _probe_exe(
            str(cfg.get("cubeide") or ""),
            ["stm32cubeidec.exe", "stm32cubeidec", "stm32cubeide"],
            _glob_cubeide(),
        ),
        "cubeprog": _probe_exe(
            str(cfg.get("cubeprog") or ""),
            ["STM32_Programmer_CLI.exe", "STM32_Programmer_CLI"],
            [
                r"C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin\STM32_Programmer_CLI.exe",
                r"D:\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin\STM32_Programmer_CLI.exe",
            ],
        ),
        "pyocd": _probe_exe(str(cfg.get("pyocd") or ""), ["pyocd.exe", "pyocd"], []),
        "openocd": _probe_exe(
            str(cfg.get("openocd") or ""),
            ["openocd.exe", "openocd"],
            [
                r"C:\Program Files\OpenOCD\bin\openocd.exe",
            ],
        ),
        "probe_rs": _probe_exe(str(cfg.get("probe_rs") or ""), ["probe-rs.exe", "probe-rs"], []),
        "jlink": _probe_exe(
            str(cfg.get("jlink") or ""),
            ["JLink.exe", "JLinkExe"],
            [
                r"C:\Program Files\SEGGER\JLink\JLink.exe",
                r"C:\Program Files (x86)\SEGGER\JLink\JLink.exe",
            ],
        ),
        "arm_gdb": _probe_exe("", ["arm-none-eabi-gdb.exe", "arm-none-eabi-gdb", "gdb-multiarch"], []),
        "uvx": _probe_exe("", ["uvx.exe", "uvx"], []),
        "npx": _probe_exe("", ["npx.cmd", "npx"], []),
        "python": sys.executable,
    }
    return {
        "paths": tools,
        "available": {k: bool(v) for k, v in tools.items()},
    }


def _glob_comsol_bins() -> tuple[list[str], list[str]]:
    exes: list[str] = []
    batches: list[str] = []
    for base in (
        Path("C:/Program Files/COMSOL"),
        Path("D:/Program Files/COMSOL"),
        Path("E:/Program Files/COMSOL"),
        Path("C:/COMSOL"),
        Path("D:/COMSOL"),
    ):
        if not base.is_dir():
            continue
        for vd in sorted(base.glob("COMSOL*"), reverse=True):
            for sub in ("Multiphysics/bin/win64/comsol.exe", "bin/win64/comsol.exe", "bin/comsol"):
                c = vd / sub
                if c.exists():
                    exes.append(str(c))
            for sub in ("Multiphysics/bin/win64/comsolbatch.exe", "bin/win64/comsolbatch.exe", "bin/comsolbatch"):
                cb = vd / sub
                if cb.exists():
                    batches.append(str(cb))
    return exes, batches


def probe_comsol_toolchains(custom: dict[str, Any] | None = None) -> dict[str, Any]:
    """探测本机 COMSOL Multiphysics、comsolbatch 与 Python MPh / JPype 状态。"""
    cfg = custom or {}
    c_custom = str(cfg.get("comsol_bin") or "").strip()
    exes, batches = _glob_comsol_bins()
    if c_custom:
        cp = Path(c_custom).expanduser()
        if cp.is_dir():
            for sub in ("bin/win64/comsol.exe", "bin/comsol.exe", "bin/comsol"):
                if (cp / sub).exists():
                    exes.insert(0, str((cp / sub).resolve()))
            for sub in ("bin/win64/comsolbatch.exe", "bin/comsolbatch.exe", "bin/comsolbatch"):
                if (cp / sub).exists():
                    batches.insert(0, str((cp / sub).resolve()))
        elif cp.exists():
            exes.insert(0, str(cp.resolve()))
            sib = cp.parent / ("comsolbatch.exe" if cp.name.lower().endswith(".exe") else "comsolbatch")
            if sib.exists():
                batches.insert(0, str(sib.resolve()))
    tools = {
        "comsol": _probe_exe("", ["comsol.exe", "comsol"], exes),
        "comsolbatch": _probe_exe("", ["comsolbatch.exe", "comsolbatch"], batches),
        "mph": sys.executable if importlib.util.find_spec("mph") is not None else None,
        "jpype": sys.executable if importlib.util.find_spec("jpype") is not None else None,
        "java": _probe_exe("", ["java.exe", "java"], []),
        "uvx": _probe_exe("", ["uvx.exe", "uvx"], []),
        "python": sys.executable,
    }
    return {
        "paths": tools,
        "available": {k: bool(v) for k, v in tools.items()},
    }


def inject_comsol_env(
    cfg: McpServerConfig,
    bridge: dict[str, Any] | None = None,
    *,
    fallback_root: Path | None = None,
) -> McpServerConfig:
    """为 COMSOL stdio MCP 注入授权目录与本机 COMSOL 路径（不覆盖用户显式 env）。"""
    is_comsol = cfg.id.lower().startswith("comsol") or any("comsol_mcp_server" in a for a in cfg.args)
    if not is_comsol:
        return cfg
    b = bridge or {}
    out = McpServerConfig.from_dict(cfg.to_dict())
    if fallback_root is not None and not out.cwd:
        out.cwd = str(fallback_root)
    if b.get("comsol_bin") and "COMSOL_BIN" not in out.env:
        out.env["COMSOL_BIN"] = str(b["comsol_bin"])
    if "COMSOL_ALLOWED_ROOTS" not in out.env:
        # 阶段 3.3：不再默认放行整个仓库根目录，必须由部署方显式配置 comsol_allowed_roots（且不能是仓库根/config）
        roots = [str(r).strip() for r in (b.get("comsol_allowed_roots") or []) if str(r).strip()]
        if roots and fallback_root is not None:
            repo_r = Path(fallback_root).resolve()
            cfg_r = (repo_r / "config").resolve()
            safe_roots = [r for r in roots if Path(r).resolve() not in (repo_r, cfg_r)]
            roots = safe_roots
        if roots:
            out.env["COMSOL_ALLOWED_ROOTS"] = os.pathsep.join(roots)
    return out


# ---------------- 配置持久化（按租户隔离）：config/mcp.json 或 out/tenants/<tid>/config/ ----------------
_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SHELL_BASENAMES = frozenset(
    {
        "sh",
        "sh.exe",
        "bash",
        "bash.exe",
        "zsh",
        "dash",
        "fish",
        "ksh",
        "csh",
        "tcsh",
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "rundll32",
        "rundll32.exe",
        "env",
        "env.exe",
        "perl",
        "perl.exe",
        "ruby",
        "ruby.exe",
        "awk",
        "gawk",
        "sed",
        "xargs",
        "node",
        "node.exe",
    }
)
_DANGEROUS_FLAGS = frozenset(
    {
        "-c",
        "-e",
        "/c",
        "/k",
        "-command",
        "-encodedcommand",
        "-enc",
        "--eval",
        "-exec",
        "--exec",
        "-m",
        "--command",
        "--execute",
    }
)
_PKG_RUNNERS = frozenset({"uvx", "uvx.exe", "npx", "npx.cmd", "npx.exe"})
_SAFE_CHILD_ENV_KEYS = (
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
_BLOCKED_CHILD_ENV_KEYS = frozenset(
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
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PATH",
        "COMSPEC",
        "SHELL",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "API_KEY",
    }
)
_HIGH_RISK_TOOL_RE = re.compile(
    r"(flash|erase|wipe|program|write_mem|write_reg|mem_write|unlock|option_byte|"
    r"mass_erase|chip_erase|debug_exec|shell|exec_cmd|run_command|powershell|bash)",
    re.I,
)
_DESKTOP_TOOL_RE = re.compile(
    r"(click|mouse|type_text|keyboard|hotkey|key_press|drag|screenshot_click|launch_app|window_control)",
    re.I,
)
_MAX_HTTP_RESPONSE_BYTES = 10 * 1024 * 1024
_MAX_STDIO_LINE_BYTES = 4 * 1024 * 1024
_MAX_STDERR_LINES = 40
_METADATA_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata.azure.com",
        "instance-data",
    }
)


def _safe_bool(v: Any, default: bool = False) -> bool:
    from io_util import as_bool

    try:
        return as_bool(v, default=default)
    except ValueError:
        return default


def _build_safe_child_env(
    extra_env: dict[str, str] | None,
    *,
    allowed_extra_keys: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, str]:
    """委托 runtime.minimal_env 构造最小环境（extra_env 默认也走键名白名单，支持 required_env 声明）。"""
    import runtime as _rt

    return _rt.minimal_env(extra_env, allow_all_extra=False, allowed_extra_keys=allowed_extra_keys)


def _tenant_config_dir(root: Path, tenant_id: str | None = None) -> Path:
    base = Path(root)
    tid = (tenant_id or "").strip()
    if not tid or tid == "default":
        return base / "config"
    if not _TENANT_ID_RE.match(tid):
        raise ValueError(f"非法租户 id：{tid!r}")
    target = (base / "out" / "tenants" / tid / "config").resolve()
    tenants_root = (base / "out" / "tenants").resolve()
    if not target.is_relative_to(tenants_root):
        raise PermissionError(f"租户配置路径越界：{target}")
    return target


def mcp_config_path(root: Path, tenant_id: str | None = None) -> Path:
    return _tenant_config_dir(root, tenant_id) / "mcp.json"


def bridge_config_path(root: Path, tenant_id: str | None = None) -> Path:
    return _tenant_config_dir(root, tenant_id) / "stm32_bridge.json"


def redact_mcp_server_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """脱敏 MCP 配置中的 env/headers 密钥明文，仅保留键名与占位符。"""
    out = dict(raw)
    had_secret = False
    for field_name in ("env", "headers"):
        mapping = out.get(field_name)
        if isinstance(mapping, dict) and mapping:
            out[field_name] = {str(k): "***" for k in mapping}
            had_secret = True
    if had_secret:
        out["secret_redacted"] = True
    return out


def _env_allowed_mcp_commands() -> set[Path]:
    raw = os.environ.get("GK_MCP_ALLOWED_COMMANDS") or ""
    out: set[Path] = set()
    for part in re.split(r"[,;\n]+", raw):
        s = part.strip()
        if not s:
            continue
        try:
            out.add(Path(s).expanduser().resolve())
        except OSError:
            continue
    return out


def _is_python_command(cmd: str) -> bool:
    c = (cmd or "").strip()
    if not c:
        return False
    try:
        target = Path(sys.executable).resolve()
        cp = Path(c)
        if cp.is_absolute() or os.sep in c or "/" in c:
            return cp.resolve() == target
        found = shutil.which(c)
        if found:
            return Path(found).resolve() == target
        return False
    except OSError:
        return False


def _preset_command_allowed(cfg: McpServerConfig) -> bool:
    # 防止用 /tmp/fake/uvx 之类路径冒充包运行器：包运行器只允许裸名（走 PATH）或标准系统位置
    cmd_str = (cfg.command or "").strip()
    cmd_path_obj = Path(cmd_str)
    cmd_name = cmd_path_obj.name.lower()
    is_bare_name = cmd_str == cmd_name
    args = list(cfg.args)
    for p in ALL_MCP_PRESETS:
        pcmd = str(p.get("command") or "").strip()
        pargs = [str(x) for x in (p.get("args") or [])]
        if not pcmd:
            continue
        pname = Path(pcmd).name.lower()
        if not is_bare_name and cmd_str != pcmd:
            continue
        # 1. 完全匹配预设 command + args（禁止注入额外参数）
        if (cmd_str == pcmd or cmd_name == pname) and args == pargs:
            return True
        # 2. 包运行器只允许运行预设中的包名（如 uvx openocd-mcp / npx -y jlink-mcp）
        if cmd_name == pname and cmd_name in _PKG_RUNNERS and pargs:
            pkg = pargs[-1]
            if cmd_name.startswith("uvx") and args == [pkg]:
                return True
            if cmd_name.startswith("npx") and args in ([pkg], ["-y", pkg]):
                return True
        # 3. 独立预设二进制（不允许额外参数）
        if cmd_name == pname and cmd_name not in _PKG_RUNNERS and not pargs and not args:
            return True
    return False


def _check_no_shell_injection(cfg: McpServerConfig) -> None:
    cmd = (cfg.command or "").strip()
    cmd_name = Path(cmd).name.lower()
    if cmd_name in _SHELL_BASENAMES:
        raise PermissionError(f"禁止通过 MCP 启动 Shell 命令：{cfg.command!r}")
    # 拦截解释器内联代码执行（含连写形式如 -cimport... / -e... / --command=... / -m...）
    for raw_arg in cfg.args:
        a = raw_arg.strip().lower()
        if a in _DANGEROUS_FLAGS:
            raise PermissionError(f"禁止在 MCP 启动参数中使用危险执行选项：{raw_arg!r}")
        if a.startswith(("--eval=", "--command=", "--execute=", "-c", "-e", "-m")):
            if a.startswith(("--eval=", "--command=", "--execute=")) or (
                _is_python_command(cmd) and (a.startswith("-c") or a.startswith("-m"))
            ):
                raise PermissionError(f"禁止在 MCP 启动参数中使用危险执行选项：{raw_arg!r}")


def _validate_cwd(cfg: McpServerConfig, root: Path | None) -> None:
    if not cfg.cwd or root is None:
        return
    try:
        cwd_p = Path(cfg.cwd).expanduser().resolve()
        root_p = Path(root).resolve()
    except OSError as e:
        raise PermissionError(f"MCP 工作目录不可解析：{cfg.cwd!r}") from e
    allowed = [root_p, Path(__file__).resolve().parent]
    if not any(cwd_p == rt or cwd_p.is_relative_to(rt) for rt in allowed):
        raise PermissionError(f"MCP 工作目录越界（禁止指向工作区外任意目录）：{cfg.cwd!r}")


def validate_mcp_command(cfg: McpServerConfig, *, root: Path | None = None) -> None:
    """校验 MCP 服务启动命令是否在白名单内（防任意命令执行）。"""
    if cfg.transport == "http":
        url = (cfg.url or "").strip().lower()
        if url and not (url.startswith("http://") or url.startswith("https://")):
            raise PermissionError(f"HTTP MCP 仅允许 http/https 地址：{cfg.url!r}")
        return
    if not cfg.command:
        raise ValueError(f"MCP 服务 {cfg.id} 缺少启动命令 command")
    _check_no_shell_injection(cfg)
    _validate_cwd(cfg, root)

    # 1. 匹配内置开源预设
    if _preset_command_allowed(cfg):
        return

    # 2. 匹配内置零端口 COMSOL stdio MCP（仅允许仓库固定脚本路径）
    if _is_python_command(cfg.command) and len(cfg.args) == 1:
        allowed_roots = [Path(__file__).resolve().parent]
        if root is not None:
            allowed_roots.append(Path(root))
        arg_raw = Path(cfg.args[0])
        for base in allowed_roots:
            comsol_script = (base / "tools" / "comsol_mcp_server.py").resolve()
            arg_path = arg_raw if arg_raw.is_absolute() else (base / arg_raw)
            try:
                if arg_path.resolve() == comsol_script:
                    return
            except OSError:
                continue

    # 3. 匹配部署方显式配置的绝对路径白名单 GK_MCP_ALLOWED_COMMANDS
    allowed_paths = _env_allowed_mcp_commands()
    if allowed_paths:
        try:
            cmd_path = Path(cfg.command).expanduser().resolve()
            if cmd_path in allowed_paths and cmd_path.is_file():
                return
        except OSError:
            pass

    raise PermissionError(
        f"不允许的 MCP 启动命令：{cfg.command!r}（仅允许预设清单、内置 COMSOL stdio 服务"
        " 或 GK_MCP_ALLOWED_COMMANDS 白名单中的可执行文件）"
    )


def default_bridge_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "allow_flash": False,
        "allowed_roots": [],
        "keil_uv4": "",
        "cubemx": "",
        "cubeide": "",
        "cubeprog": "",
        "openocd": "",
        "pyocd": "",
        "probe_rs": "",
        "serial_port": "",
        "baudrate": 115200,
        "comsol_bin": "",
        "comsol_allowed_roots": [],
    }


def load_bridge_config(root: Path, tenant_id: str | None = None) -> dict[str, Any]:
    base = default_bridge_config()
    p = bridge_config_path(root, tenant_id)
    if not p.exists():
        return base
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            base.update({k: raw[k] for k in base if k in raw})
    except (json.JSONDecodeError, OSError):
        return base
    base["allowed_roots"] = [str(x).strip() for x in (base.get("allowed_roots") or []) if str(x).strip()]
    base["comsol_allowed_roots"] = [str(x).strip() for x in (base.get("comsol_allowed_roots") or []) if str(x).strip()]
    base["enabled"] = _safe_bool(base.get("enabled"), default=False)
    base["allow_flash"] = _safe_bool(base.get("allow_flash"), default=False)
    return base


def save_bridge_config(root: Path, data: dict[str, Any], tenant_id: str | None = None) -> dict[str, Any]:
    from io_util import atomic_write_json

    cur = load_bridge_config(root, tenant_id)
    merged = dict(cur)
    for k in default_bridge_config():
        if k in data:
            merged[k] = data[k]
    merged["enabled"] = _safe_bool(merged.get("enabled"), default=False)
    merged["allow_flash"] = _safe_bool(merged.get("allow_flash"), default=False)
    for rkey in ("allowed_roots", "comsol_allowed_roots"):
        roots_in = merged.get(rkey) or []
        if isinstance(roots_in, str):
            roots_in = [line.strip() for line in roots_in.splitlines() if line.strip()]
        merged[rkey] = [str(Path(r).expanduser()) for r in roots_in if str(r).strip()]
    p = bridge_config_path(root, tenant_id)
    atomic_write_json(p, merged, mode=0o600)
    return merged


_INVENTORY_CACHE: tuple[float, dict[tuple[str, str], list[str]]] = (0.0, {})


def lookup_declared_effects(server_id: str, tool_name: str) -> list[str] | None:
    """读取 tools/mcp_tool_inventory.json 作为运行时 declared_effects 单一事实来源（A-1）。"""
    global _INVENTORY_CACHE
    inv_path = Path(__file__).resolve().parent / "tools" / "mcp_tool_inventory.json"
    if not inv_path.is_file():
        return None
    try:
        mt = inv_path.stat().st_mtime
        if _INVENTORY_CACHE[0] != mt:
            raw = json.loads(inv_path.read_text(encoding="utf-8"))
            mapping: dict[tuple[str, str], list[str]] = {}
            for row in raw.get("tools") or []:
                srv = str(row.get("server") or "").strip().lower()
                nm = str(row.get("name") or "").strip().lower()
                effs = [str(e).strip() for e in (row.get("effects") or []) if str(e).strip()]
                if srv and nm and effs:
                    mapping[(srv, nm)] = effs
            _INVENTORY_CACHE = (mt, mapping)
        else:
            mapping = _INVENTORY_CACHE[1]
    except (OSError, json.JSONDecodeError):
        return None
    srv_l = (server_id or "").strip().lower()
    nm_l = (tool_name or "").strip().lower()
    hit = mapping.get((srv_l, nm_l))
    if hit is not None:
        return list(hit)
    if srv_l.startswith("comsol"):
        return list(mapping["comsol-stdio-mcp", nm_l]) if ("comsol-stdio-mcp", nm_l) in mapping else None
    return None


def _warn_empty_targets(servers: list[McpServerConfig]) -> list[McpServerConfig]:
    """B-7：对已启用但未声明 targets 的旧配置打印显式告警（保持 fail-closed，不自动放宽为 '*'）。"""
    for cfg in servers:
        if cfg.enabled and cfg.direction != "*" and not cfg.targets:
            sys.stderr.write(
                f"[mcp] 警告：服务 {cfg.id!r} (direction={cfg.direction}) 未声明 targets，"
                "按 fail-closed 策略不会挂载到任何具体真机 target；请在 config/mcp.json 显式配置 targets。\n"
            )
    return servers


def load_mcp_servers(root: Path, tenant_id: str | None = None) -> list[McpServerConfig]:
    p = mcp_config_path(root, tenant_id)
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    items = raw.get("servers") if isinstance(raw, dict) else raw
    if isinstance(items, dict):
        # 兼容 Claude/Cursor {"mcpServers": {"name": {...}}} 写法
        out = []
        for k, v in items.items():
            if isinstance(v, dict):
                out.append(McpServerConfig.from_dict({"id": k, **v}))
        return _warn_empty_targets(out)
    if isinstance(raw, dict) and isinstance(raw.get("mcpServers"), dict):
        out = []
        for k, v in raw["mcpServers"].items():
            if isinstance(v, dict):
                out.append(McpServerConfig.from_dict({"id": k, "enabled": True, **v}))
        return _warn_empty_targets(out)
    if not isinstance(items, list):
        return []
    return _warn_empty_targets([McpServerConfig.from_dict(x) for x in items if isinstance(x, dict)])


def save_mcp_servers(
    root: Path,
    servers: list[dict[str, Any]] | list[McpServerConfig],
    tenant_id: str | None = None,
) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in servers or []:
        cfg = s if isinstance(s, McpServerConfig) else McpServerConfig.from_dict(s)
        if cfg.id in seen:
            continue
        seen.add(cfg.id)
        norm.append(cfg.to_dict())
    from io_util import atomic_write_json

    p = mcp_config_path(root, tenant_id)
    atomic_write_json(p, {"servers": norm}, mode=0o600)
    return norm


# ---------------- 传输客户端实现 ----------------
def _extract_mcp_text(result: dict[str, Any]) -> str:
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                parts.append(str(item))
                continue
            kind = item.get("type")
            if kind == "text":
                parts.append(str(item.get("text") or ""))
            elif kind == "resource":
                res = item.get("resource") or {}
                parts.append(str(res.get("text") or res.get("uri") or json.dumps(res, ensure_ascii=False)))
            elif kind == "image":
                parts.append(f"[image {item.get('mimeType', '')}]")
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        return "\n".join(p for p in parts if p)
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)
    return str(result)


class McpStdioClient:
    """标准输入/输出行分隔 JSON-RPC 2.0 MCP 客户端。"""

    def __init__(self, cfg: McpServerConfig, *, strict_allowlist: bool = True, root: Path | None = None):
        self.cfg = cfg
        self.strict_allowlist = strict_allowlist
        self.root = root
        self.proc: subprocess.Popen[str] | None = None
        self._job_pair: Any = None
        self.limits_applied: bool = False
        self._seq = 0
        self._lock = threading.Lock()
        self._pending: dict[int, "queue.Queue[dict[str, Any]]"] = {}
        self._stderr_tail: list[str] = []
        self._reader: threading.Thread | None = None
        self._err_reader: threading.Thread | None = None
        self._closed = False
        self.server_info: dict[str, Any] = {}

    def start(self) -> dict[str, Any]:
        if not self.cfg.command:
            raise McpError(f"MCP 服务 {self.cfg.id} 未配置启动命令 command")
        try:
            opt_out = (os.environ.get("GK_MCP_STRICT_ALLOWLIST") or "").strip().lower() in ("0", "false", "no")
            if self.strict_allowlist and not opt_out:
                validate_mcp_command(self.cfg, root=self.root)
            else:
                _check_no_shell_injection(self.cfg)
        except PermissionError as e:
            raise McpError(str(e)) from e
        env = _build_safe_child_env(self.cfg.env, allowed_extra_keys=self.cfg.required_env)
        cwd = self.cfg.cwd or None
        if cwd and not Path(cwd).exists():
            raise McpError(f"MCP 服务 {self.cfg.id} 工作目录不存在：{cwd}")
        try:
            popen_kw: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
                "cwd": cwd,
                "env": env,
            }
            if os.name == "posix":
                popen_kw["start_new_session"] = True
            self.proc = subprocess.Popen([self.cfg.command, *self.cfg.args], **popen_kw)
            if os.name == "nt":
                import runtime as _rt

                self._job_pair, self.limits_applied = _rt.attach_job(self.proc)
            else:
                self.limits_applied = True
        except FileNotFoundError as e:
            raise McpError(f"找不到 MCP 命令 {self.cfg.command!r}（请确认已安装或写绝对路径）") from e
        except OSError as e:
            raise McpError(f"启动 MCP 服务 {self.cfg.id} 失败：{e}") from e

        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self._err_reader.start()

        init = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
            timeout=min(self.cfg.timeout_s, 30.0),
        )
        self.server_info = dict(init.get("serverInfo") or {})
        self._notify("notifications/initialized", {})
        return init

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while True:
                line = self.proc.stdout.readline(_MAX_STDIO_LINE_BYTES + 1)
                if not line:
                    break
                if len(line) > _MAX_STDIO_LINE_BYTES:
                    self._stderr_tail.append(f"[stdout] 单行超过上限 {_MAX_STDIO_LINE_BYTES} 字节，已丢弃")
                    if len(self._stderr_tail) > _MAX_STDERR_LINES:
                        self._stderr_tail.pop(0)
                    # 丢弃该超长行的剩余内容直到换行符
                    while line and not line.endswith("\n"):
                        line = self.proc.stdout.readline(_MAX_STDIO_LINE_BYTES)
                    continue
                raw = line.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    self._stderr_tail.append(f"[stdout] {raw[:200]}")
                    if len(self._stderr_tail) > _MAX_STDERR_LINES:
                        self._stderr_tail.pop(0)
                    continue
                if isinstance(msg, dict) and "id" in msg and msg["id"] is not None:
                    try:
                        req_id = int(msg["id"])
                    except (TypeError, ValueError):
                        continue
                    with self._lock:
                        q = self._pending.get(req_id)
                    if q is not None:
                        q.put(msg)
        finally:
            # 进程退出，唤醒仍在等待的请求
            with self._lock:
                items = list(self._pending.values())
            for q in items:
                q.put({"_eof": True})

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            if line:
                self._stderr_tail.append(line.rstrip()[:300])
                if len(self._stderr_tail) > 40:
                    self._stderr_tail.pop(0)

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin or self._closed:
            return
        line = json.dumps({"jsonrpc": "2.0", "method": method, "params": params}, ensure_ascii=False)
        with self._lock:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()

    def _request(self, method: str, params: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        if self._closed or not self.proc or not self.proc.stdin:
            raise McpError(f"MCP 服务 {self.cfg.id} 未连接")
        if self.proc.poll() is not None:
            tail = "\n".join(self._stderr_tail[-5:])
            raise McpError(f"MCP 服务 {self.cfg.id} 已退出（code={self.proc.returncode}）{': ' + tail if tail else ''}")
        resp_q: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=1)
        with self._lock:
            self._seq += 1
            msg_id = self._seq
            self._pending[msg_id] = resp_q
            payload = json.dumps(
                {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}, ensure_ascii=False
            )
            try:
                self.proc.stdin.write(payload + "\n")
                self.proc.stdin.flush()
            except OSError as e:
                self._pending.pop(msg_id, None)
                raise McpError(f"写入 MCP 服务 {self.cfg.id} 失败：{e}") from e

        wait_s = timeout if timeout is not None else self.cfg.timeout_s
        try:
            msg = resp_q.get(timeout=wait_s)
        except queue.Empty as e:
            raise McpError(f"MCP 请求 {self.cfg.id}.{method} 超过 {wait_s:.0f}s 无响应") from e
        finally:
            with self._lock:
                self._pending.pop(msg_id, None)

        if msg.get("_eof"):
            tail = "\n".join(self._stderr_tail[-5:])
            raise McpError(f"MCP 服务 {self.cfg.id} 在 {method} 期间断开{': ' + tail if tail else ''}")
        if "error" in msg and msg["error"] is not None:
            err = msg["error"]
            raise McpError(f"MCP {self.cfg.id}.{method} 返回错误：{err.get('message', err)}")
        return dict(msg.get("result") or {})

    def list_tools(self) -> list[dict[str, Any]]:
        res = self._request("tools/list", {})
        return [t for t in (res.get("tools") or []) if isinstance(t, dict) and t.get("name")]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        res = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        return {
            "ok": not bool(res.get("isError")),
            "text": _extract_mcp_text(res),
            "raw": res,
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        p = self.proc
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
        except OSError:
            pass
        if p.poll() is None:
            import runtime as _rt

            _rt.kill_tree(p, self._job_pair)
            self._job_pair = None
            try:
                p.wait(timeout=2.0)
            except Exception:
                pass
        elif self._job_pair is not None:
            import runtime as _rt

            _rt._close_job_handle(self._job_pair)
            self._job_pair = None


class McpHttpClient:
    """Streamable HTTP / JSON-RPC MCP 客户端。"""

    def __init__(self, cfg: McpServerConfig):
        self.cfg = cfg
        self._seq = 0
        self._session_id: str | None = None
        self.server_info: dict[str, Any] = {}

    def start(self) -> dict[str, Any]:
        if not self.cfg.url:
            raise McpError(f"HTTP MCP 服务 {self.cfg.id} 缺少 url")
        init = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
        )
        self.server_info = dict(init.get("serverInfo") or {})
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        except Exception:
            pass
        return init

    def _post(self, body: dict[str, Any]) -> dict[str, Any] | None:
        import ipaddress
        import socket
        from urllib.parse import urlparse

        parsed = urlparse(self.cfg.url)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port or (443 if scheme == "https" else 80)
        if scheme not in ("http", "https"):
            raise McpError(f"HTTP MCP {self.cfg.id} 仅允许 http/https 协议：{self.cfg.url!r}")
        if host in _METADATA_HOSTNAMES:
            raise McpError(f"HTTP MCP {self.cfg.id} 禁止访问云元数据主机：{host!r}")
        literal_loopback = host in ("127.0.0.1", "localhost", "::1")
        pinned_ips: set[str] | None = None
        if host:
            try:
                ip = ipaddress.ip_address(host)
                if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                    raise McpError(f"HTTP MCP {self.cfg.id} 禁止访问链路本地/未指定地址：{host!r}")
                if ip.is_private and not literal_loopback and not self.cfg.allow_private:
                    raise McpError(
                        f"HTTP MCP {self.cfg.id} 禁止访问私网地址：{host!r}（确需内网请设 allow_private: true）"
                    )
                pinned_ips = {str(ip)}
            except ValueError:
                # P1-9 + B-4：域名先做 DNS 解析并逐 IP 校验，连接阶段核对实际对端 IP（防 DNS rebinding TOCTOU）
                if not literal_loopback:
                    try:
                        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                    except OSError as exc:
                        raise McpError(f"HTTP MCP {self.cfg.id} 域名解析失败 {host!r}：{exc}") from exc
                    validated: set[str] = set()
                    for info in infos:
                        ip_str = info[4][0]
                        rip = ipaddress.ip_address(ip_str)
                        if rip.is_link_local or rip.is_unspecified or rip.is_multicast:
                            raise McpError(f"HTTP MCP {self.cfg.id} 域名 {host!r} 解析到禁止地址 {ip_str}") from None
                        if (rip.is_loopback or rip.is_private) and not self.cfg.allow_private:
                            raise McpError(
                                f"HTTP MCP {self.cfg.id} 域名 {host!r} 解析到内网/回环地址 {ip_str}"
                                "（确需内网请设 allow_private: true）"
                            ) from None
                        validated.add(str(rip))
                    pinned_ips = validated
        if scheme == "http" and not literal_loopback and self.cfg.headers:
            raise McpError(f"HTTP MCP {self.cfg.id} 禁止通过明文 HTTP 向非本机发送认证头：{host!r}")
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.cfg.headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        cfg_id = self.cfg.id
        allow_priv = self.cfg.allow_private

        def _verify_peer_sock(sock) -> None:
            if sock is None or literal_loopback:
                return
            peer_ip_raw = sock.getpeername()[0]
            pip = ipaddress.ip_address(peer_ip_raw)
            if pip.is_link_local or pip.is_unspecified or pip.is_multicast:
                sock.close()
                raise McpError(f"HTTP MCP {cfg_id} 连接对端落入禁止地址：{peer_ip_raw}")
            if (pip.is_loopback or pip.is_private) and not allow_priv:
                sock.close()
                raise McpError(f"HTTP MCP {cfg_id} 连接对端落入私网/回环地址：{peer_ip_raw}")
            if pinned_ips and str(pip) not in pinned_ips:
                sock.close()
                raise McpError(f"HTTP MCP {cfg_id} 检测到 DNS rebinding（对端 {peer_ip_raw} 不在预校验集合内）")

        import http.client as _hc

        class _PinnedHTTPConn(_hc.HTTPConnection):
            def connect(self):
                super().connect()
                _verify_peer_sock(self.sock)

        class _PinnedHTTPSConn(_hc.HTTPSConnection):
            def connect(self):
                # 先校验 TCP 对端 IP 再完成 TLS 握手，防止向重绑定地址发起握手或发送数据
                sock = self._create_connection((self.host, self.port), self.timeout, self.source_address)
                _verify_peer_sock(sock)
                if self._tunnel_host:
                    self.sock = sock
                    self._tunnel()
                server_hostname = self.host if getattr(self._context, "check_hostname", False) else None
                self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)

        class _PinnedHTTPHandler(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(_PinnedHTTPConn, req)

        class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(_PinnedHTTPSConn, req, context=self._context)

        class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, hdrs, newurl):  # noqa: ARG002
                raise urllib.error.HTTPError(
                    req.full_url, code, f"禁止 HTTP 重定向（防止凭据外泄或 SSRF）: {newurl}", hdrs, fp
                )

        opener = urllib.request.build_opener(_PinnedHTTPHandler(), _PinnedHTTPSHandler(), _NoRedirectHandler())
        req = urllib.request.Request(self.cfg.url, data=raw, headers=headers, method="POST")
        try:
            with opener.open(req, timeout=self.cfg.timeout_s) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self._session_id = sid
                ctype = (resp.headers.get("Content-Type") or "").lower()
                data_bytes = resp.read(_MAX_HTTP_RESPONSE_BYTES + 1)
                if len(data_bytes) > _MAX_HTTP_RESPONSE_BYTES:
                    raise McpError(f"HTTP MCP {self.cfg.id} 响应体超过上限 {_MAX_HTTP_RESPONSE_BYTES} 字节")
                text = data_bytes.decode("utf-8", errors="replace").strip()
                if not text:
                    return None
                if "text/event-stream" in ctype or text.startswith("data:"):
                    last_json = None
                    for line in text.splitlines():
                        if line.startswith("data:"):
                            part = line[5:].strip()
                            if part and part != "[DONE]":
                                try:
                                    last_json = json.loads(part)
                                except json.JSONDecodeError:
                                    pass
                    return last_json
                return json.loads(text)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            raise McpError(f"请求 HTTP MCP {self.cfg.id} 失败：{e}") from e

    def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        msg = self._post({"jsonrpc": "2.0", "id": self._seq, "method": method, "params": params}) or {}
        if "error" in msg and msg["error"] is not None:
            raise McpError(f"HTTP MCP {self.cfg.id}.{method} 错误：{msg['error']}")
        return dict(msg.get("result") or {})

    def list_tools(self) -> list[dict[str, Any]]:
        res = self._request("tools/list", {})
        return [t for t in (res.get("tools") or []) if isinstance(t, dict) and t.get("name")]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        res = self._request("tools/call", {"name": name, "arguments": arguments or {}})
        return {"ok": not bool(res.get("isError")), "text": _extract_mcp_text(res), "raw": res}

    def close(self) -> None:
        return None


def probe_mcp_server(
    cfg: McpServerConfig,
    *,
    strict_allowlist: bool = True,
    root: Path | None = None,
) -> dict[str, Any]:
    """一次连接探测服务是否可用并返回工具清单，结束立刻断开。"""
    t0 = time.time()
    client: McpHttpClient | McpStdioClient | None = None
    try:
        if strict_allowlist:
            validate_mcp_command(cfg, root=root)
        client = (
            McpHttpClient(cfg)
            if cfg.transport == "http"
            else McpStdioClient(cfg, strict_allowlist=strict_allowlist, root=root)
        )
        client.start()
        tools = client.list_tools()
        permitted = [t for t in tools if cfg.tool_permitted(t["name"], str(t.get("description") or ""))]
        return {
            "ok": True,
            "id": cfg.id,
            "ms": int((time.time() - t0) * 1000),
            "server_info": client.server_info,
            "tools": [
                {
                    "name": t["name"],
                    "exposed_name": make_exposed_name(cfg.id, t["name"]),
                    "description": str(t.get("description") or "")[:200],
                }
                for t in permitted
            ],
            "total_tools": len(tools),
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "id": cfg.id, "ms": int((time.time() - t0) * 1000), "error": str(e), "tools": []}
    finally:
        if client is not None:
            client.close()


@dataclass
class MountedMcpTool:
    exposed_name: str
    server_id: str
    remote_name: str
    description: str
    parameters: dict[str, Any]


class McpManager:
    """运行期 MCP 会话管理器：按方向连接启用的 MCP 服务并回收子进程。"""

    def __init__(
        self,
        configs: list[McpServerConfig],
        *,
        strict_allowlist: bool = True,
        root: Path | None = None,
        approvals: Any = None,
    ):
        self.configs = [c for c in configs if c.enabled]
        self.strict_allowlist = strict_allowlist
        self.root = root
        self.approvals = approvals
        self.clients: dict[str, McpStdioClient | McpHttpClient] = {}
        self.errors: dict[str, str] = {}
        self.mounted: dict[str, MountedMcpTool] = {}
        self.live_tools_by_server: dict[str, list[dict[str, Any]]] = {}

    def connect_all(self) -> list[MountedMcpTool]:
        out: list[MountedMcpTool] = []
        for cfg in self.configs:
            client = (
                McpHttpClient(cfg)
                if cfg.transport == "http"
                else McpStdioClient(cfg, strict_allowlist=self.strict_allowlist, root=self.root)
            )
            try:
                client.start()
                self.clients[cfg.id] = client
                raw_tools = list(client.list_tools())
                self.live_tools_by_server[cfg.id] = raw_tools
                for t in raw_tools:
                    rname = str(t["name"])
                    rdesc = str(t.get("description") or "")
                    if not cfg.tool_mountable(rname, rdesc):
                        continue
                    ename = make_exposed_name(cfg.id, rname)
                    if ename in self.mounted:
                        ename = f"{ename}_{len(self.mounted)}"[:64]
                    schema = t.get("inputSchema")
                    if not isinstance(schema, dict):
                        schema = {"type": "object", "properties": {}}
                    mt = MountedMcpTool(
                        exposed_name=ename,
                        server_id=cfg.id,
                        remote_name=rname,
                        description=f"[MCP:{cfg.id}] {t.get('description') or rname}",
                        parameters=schema,
                    )
                    self.mounted[ename] = mt
                    out.append(mt)
            except Exception as e:  # noqa: BLE001 - 单个 MCP 失败不能拖垮整轮运行
                self.errors[cfg.id] = str(e)
                client.close()
        return out

    def call(
        self,
        exposed_name: str,
        arguments: dict[str, Any],
        *,
        tenant_id: str = "default",
        requested_by: str = "agent",
    ) -> dict[str, Any]:
        mt = self.mounted.get(exposed_name)
        if mt is None:
            return {"ok": False, "text": f"未知外部 MCP 工具 {exposed_name!r}", "raw": {}}
        client = self.clients.get(mt.server_id)
        if client is None:
            return {"ok": False, "text": f"MCP 服务 {mt.server_id} 未连接", "raw": {}}
        # 阶段 3.3：每次调用都实时复核 GK_ALLOW_LIVE（运行中关掉开关立即失效）
        import policy as _pol

        if _pol.is_live_capable_mcp(client.cfg.enabled, client.cfg.direction, client.cfg.targets) and not _pol.flag(
            "GK_ALLOW_LIVE", False
        ):
            return {
                "ok": False,
                "text": f"真机开关已关闭：外部 MCP 服务 {mt.server_id} 涉及真机目标，需显式设置 GK_ALLOW_LIVE=1。",
                "raw": {},
            }
        approved_rec: dict[str, Any] | None = None
        if client.cfg.tool_needs_approval(mt.remote_name, mt.description):
            if self.approvals is None:
                return {
                    "ok": False,
                    "text": (
                        f"安全审批拦截：未配置审批服务，拒绝调用高危/未知外部工具 {mt.server_id}.{mt.remote_name}。"
                    ),
                    "raw": {"error": "approvals_missing"},
                }
            approved, rec = self.approvals.consume_or_request_action(
                tenant_id=tenant_id,
                action=f"mcp:{mt.server_id}:{mt.remote_name}",
                payload_desc=f"{mt.server_id}.{mt.remote_name}",
                payload_obj=arguments or {},
                requested_by=requested_by,
            )
            if not approved:
                return {
                    "ok": False,
                    "text": (
                        f"安全审批拦截：外部工具 {mt.server_id}.{mt.remote_name} 涉及高危/未知副作用，"
                        f"已生成审批单 {rec['id']}（状态 {rec['status']}），须人工批准后方可调用。"
                    ),
                    "raw": {"approval": rec},
                }
            approved_rec = rec
        res = client.call_tool(mt.remote_name, arguments)
        if approved_rec is not None and self.approvals is not None:
            try:
                self.approvals.record_result(
                    approved_rec["id"],
                    tenant_id,
                    requested_by,
                    bool(res.get("ok")),
                    str(res.get("text") or "")[:300],
                )
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"[mcp] 记录审批执行结果失败 ({approved_rec['id']}): {type(exc).__name__}: {exc}\n")
        return res

    def unmount_server(self, server_id: str, reason: str) -> None:
        """卸载并关闭指定 MCP 服务（用于运行时 mcp.lock.json 漂移 fail-closed 拦截）。"""
        client = self.clients.pop(server_id, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        drop_keys = [k for k, mt in self.mounted.items() if mt.server_id == server_id]
        for k in drop_keys:
            self.mounted.pop(k, None)
        self.live_tools_by_server.pop(server_id, None)
        self.errors[server_id] = reason

    def close_all(self) -> None:
        for client in list(self.clients.values()):
            try:
                client.close()
            except Exception:
                pass
        self.clients.clear()
        self.mounted.clear()
