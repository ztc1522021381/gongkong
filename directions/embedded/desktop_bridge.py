"""嵌入式方向的桌面工具链与外部 MCP 适配器（Keil5 / STM32Cube / 开源调试 MCP）。

保留 directions/embedded/tools.py 的纯模拟器实现（供现有单测与纯仿真流程复用），
在这里组合完整的嵌入式 ToolBox：
  1. 基础 7 个模拟/工程工具（pio_build / pio_check / pio_test / renode_run / lookup_register / read_file / save_file）
  2. 可选受控 STM32 桌面与外设目录 CLI 桥（仅当 config/stm32_bridge.json 中 enabled=true）：
     - stm32_toolchain_status / stm32_scan_project / stm32_read_ext_file / stm32_write_ext_file
     - keil_build / keil_flash (需 allow_flash=true)
     - cube_cli (probe_info / cubemx_gen / cubeide_build / cubeprog_flash)
  3. 外部已启用开源 MCP 工具（经 mcp_client.McpManager 挂载为 mcp__<server>__<tool>）
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client  # noqa: E402
import policy  # noqa: E402
import runtime  # noqa: E402
from gk.bus.tools import BaseToolBox as ToolBox  # noqa: E402
from gk.bus.tools import Tool, ToolResult  # noqa: E402

_READABLE_EXTS = policy.EXT_READABLE_EXTS
_WRITABLE_EXTS = policy.EXT_WRITABLE_EXTS
_CLI_TIMEOUT_S = 300.0


def _load_sim_tools():
    p = HERE / "tools.py"
    spec = importlib.util.spec_from_file_location("embedded_sim_tools", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["embedded_sim_tools"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("embedded_sim_tools", None)
    return mod


def _wrap_result(r: Any) -> ToolResult:
    return ToolResult(bool(getattr(r, "ok", False)), str(getattr(r, "content", "")), dict(getattr(r, "data", {}) or {}))


def _resolve_allowed(raw_path: str, allowed_roots: list[str], fallback_root: Path | None = None) -> Path:
    """外部工程目录路径校验：allowed_roots 为空时直接拒绝（禁止回退到工作区/沙箱）。"""
    roots = [Path(r).expanduser().resolve() for r in (allowed_roots or []) if str(r).strip()]
    if not roots:
        raise PermissionError("未配置外部 STM32 授权目录（allowed_roots 为空），拒绝访问任何外部路径")
    p = Path(raw_path).expanduser()
    if not p.is_absolute():
        p = (roots[0] / p).resolve()
    else:
        p = p.resolve()
    if not any(p == rt or p.is_relative_to(rt) for rt in roots):
        raise PermissionError(f"路径不在允许的外部 STM32 工程目录内：{p}（允许目录：{[str(x) for x in roots]}）")
    return p


def _parse_keil_log(text: str) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    # ARMCC: src\main.c(42): error:  #20: identifier "x" is undefined
    pat_armcc = re.compile(
        r"^(?P<file>[^\r\n(]+)\((?P<line>\d+)\):\s*(?P<sev>error|warning):\s*(?P<msg>[^\r\n]+)$",
        re.M | re.I,
    )
    # ARMCLANG: ../Core/Src/main.c:42:5: error: ...
    pat_clang = re.compile(
        r"^(?P<file>[^\r\n:]+):(?P<line>\d+):(?:(?P<col>\d+):)?\s*(?P<sev>error|warning):\s*(?P<msg>[^\r\n]+)$",
        re.M | re.I,
    )
    for pat in (pat_armcc, pat_clang):
        for m in pat.finditer(text or ""):
            item = {
                "file": m.group("file").strip(),
                "line": int(m.group("line")),
                "severity": m.group("sev").lower(),
                "message": m.group("msg").strip()[:300],
            }
            if item["severity"] == "error":
                errors.append(item)
            else:
                warnings.append(item)

    size_m = re.search(
        r"Program Size:\s*Code=(\d+)\s+RO-data=(\d+)\s+RW-data=(\d+)\s+ZI-data=(\d+)",
        text or "",
    )
    footprint = None
    if size_m:
        code_b, ro_b, rw_b, zi_b = (int(size_m.group(i)) for i in range(1, 5))
        footprint = {
            "code": code_b,
            "ro_data": ro_b,
            "rw_data": rw_b,
            "zi_data": zi_b,
            "flash_bytes": code_b + ro_b + rw_b,
            "ram_bytes": rw_b + zi_b,
        }
    return {"errors": errors[:50], "warnings": warnings[:50], "footprint": footprint}


def _run_cli(cmd: list[str], cwd: Path, timeout: float = _CLI_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    res = runtime.exec_cmd(cmd, cwd=cwd, timeout=timeout, env=runtime.minimal_env())
    if res.timed_out:
        raise subprocess.TimeoutExpired(cmd, timeout)
    return subprocess.CompletedProcess(cmd, res.returncode, res.stdout, res.stderr)


def _as_bool(v: Any) -> bool:
    from io_util import as_bool

    return as_bool(v, default=False)


def build_embedded_toolbox(
    project_dir: Path,
    *,
    root_dir: Path | None = None,
    mcp_manager: mcp_client.McpManager | None = None,
    bridge_cfg: dict[str, Any] | None = None,
    tenant_id: str = "default",
    requested_by: str = "agent",
    approvals: Any = None,
) -> ToolBox:
    """构造嵌入式方向完整 ToolBox：模拟器核心工具 + 可选桌面 CLI 桥 + 外部开源 MCP。"""
    root = Path(root_dir or ROOT)
    work_dir = Path(project_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    sim = _load_sim_tools()
    # 使用非 PLC 构造方式：传 ROOT 作为占位（build_embedded_toolbox 不依赖 plc_exe）
    box = ToolBox(work_dir, plc_exe=root / "bin" / "plc.exe")

    # 1. 基础模拟器与文件工具
    box.register(
        Tool(
            "pio_build",
            "编译当前工作区 C/STM32 固件工程（pio run），返回编译错误行号。",
            {"type": "object", "properties": {"env": {"type": "string", "description": "PlatformIO 环境名（可选）"}}},
            lambda env="": _wrap_result(sim.build(work_dir, env or None)),
        )
    )
    box.register(
        Tool(
            "pio_check",
            "运行静态检查（cppcheck），报告未初始化/越界/空指针等隐患。",
            {"type": "object", "properties": {"env": {"type": "string"}}},
            lambda env="": _wrap_result(sim.check(work_dir, env or None)),
        )
    )
    box.register(
        Tool(
            "pio_test",
            "在 Renode 模拟器中运行单元测试，返回三态 verdict（pass/fail/undetermined）。",
            {"type": "object", "properties": {"env": {"type": "string"}}},
            lambda env="": _wrap_result(sim.test(work_dir, env or None)),
        )
    )
    box.register(
        Tool(
            "renode_run",
            "执行自定义 Renode .resc 脚本用于模拟器调试。",
            {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]},
            lambda script: _wrap_result(sim.renode_run(work_dir, script)),
        )
    )
    box.register(
        Tool(
            "lookup_register",
            "查询常见外设寄存器名（GPIO/UART/TIM/SPI/I2C/ADC）。",
            {
                "type": "object",
                "properties": {
                    "peripheral": {"type": "string"},
                    "name": {"type": "string"},
                },
                "required": ["peripheral"],
            },
            lambda peripheral, name="": _wrap_result(sim.lookup_register(peripheral, name)),
        )
    )
    box.register(
        Tool(
            "read_file",
            "读取当前工作区内文件（如 src/main.c、test/*.c、platformio.ini）。",
            {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
            lambda path: _wrap_result(sim.read_file(work_dir, path)),
        )
    )
    box.register(
        Tool(
            "save_file",
            "保存当前工作区内文件。",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            lambda path, content: _wrap_result(sim.save_file(work_dir, path, content)),
        )
    )

    # 2. 受控桌面 STM32 工具链桥（Keil5 / CubeMX / CubeIDE / CubeProgrammer + 外部工程目录）
    cfg = dict(bridge_cfg) if bridge_cfg is not None else mcp_client.load_bridge_config(root, tenant_id=tenant_id)
    if _as_bool(cfg.get("enabled")):
        allowed_roots = list(cfg.get("allowed_roots") or [])

        def _tc_status() -> ToolResult:
            probe = mcp_client.probe_stm32_toolchains(cfg)
            data = {
                "toolchains": probe,
                "allowed_roots": allowed_roots,
                "allow_flash": bool(cfg.get("allow_flash")),
                "mcp_connected": sorted(mcp_manager.clients.keys()) if mcp_manager else [],
                "mcp_errors": dict(mcp_manager.errors) if mcp_manager else {},
            }
            avail = [k for k, ok in probe["available"].items() if ok]
            return ToolResult(True, "已探测工具：" + ", ".join(avail) + f"；授权工程目录：{allowed_roots}", data)

        def _scan_project(root_path: str = "") -> ToolResult:
            roots = [root_path] if root_path else (allowed_roots or [str(work_dir)])
            found: dict[str, list[str]] = {"uvprojx": [], "ioc": [], "cubeide": [], "cmake": [], "elf_hex": []}
            for rt in roots:
                try:
                    base = _resolve_allowed(rt, allowed_roots, work_dir)
                except PermissionError as e:
                    return ToolResult(False, str(e))
                if not base.exists():
                    continue
                for p in base.rglob("*"):
                    if not p.is_file():
                        continue
                    if len(p.parts) - len(base.parts) > 6:
                        continue
                    suf = p.suffix.lower()
                    sp = str(p)
                    if suf == ".uvprojx" and len(found["uvprojx"]) < 20:
                        found["uvprojx"].append(sp)
                    elif suf == ".ioc" and len(found["ioc"]) < 20:
                        found["ioc"].append(sp)
                    elif p.name == ".cproject" and len(found["cubeide"]) < 20:
                        found["cubeide"].append(str(p.parent))
                    elif p.name == "CMakeLists.txt" and len(found["cmake"]) < 20:
                        found["cmake"].append(sp)
                    elif suf in (".elf", ".axf", ".hex") and len(found["elf_hex"]) < 30:
                        found["elf_hex"].append(sp)
            return ToolResult(True, json.dumps(found, ensure_ascii=False, indent=2), found)

        def _read_ext(path: str, start_line: int = 1, end_line: int = 200) -> ToolResult:
            try:
                p = _resolve_allowed(path, allowed_roots, work_dir)
            except PermissionError as e:
                return ToolResult(False, str(e))
            if not p.is_file():
                return ToolResult(False, f"文件不存在：{p}")
            if p.suffix.lower() not in _READABLE_EXTS:
                return ToolResult(False, f"不支持读取的文件类型：{p.suffix}")
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            s = max(1, int(start_line or 1))
            e = min(len(lines), max(s, int(end_line or s + 199)))
            numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
            return ToolResult(
                True,
                f"{p} ({s}-{e}/{len(lines)}):\n" + "\n".join(numbered),
                {"path": str(p), "total_lines": len(lines)},
            )

        def _write_ext(path: str, content: str) -> ToolResult:
            try:
                p = _resolve_allowed(path, allowed_roots, work_dir)
            except PermissionError as e:
                return ToolResult(False, str(e))
            if p.suffix.lower() not in _WRITABLE_EXTS:
                return ToolResult(
                    False, f"出于安全限制，不允许直接文本覆盖 {p.suffix} 文件（仅允许 {sorted(_WRITABLE_EXTS)}）"
                )
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
            return ToolResult(True, f"已写入 {p}（{len(content)} 字符）", {"path": str(p), "bytes": len(content)})

        def _keil_build(uvprojx_path: str, target: str = "", rebuild: bool = False) -> ToolResult:
            probe = mcp_client.probe_stm32_toolchains(cfg)
            uv4 = probe["paths"].get("keil_uv4")
            if not uv4:
                return ToolResult(False, "未找到桌面 Keil5 (UV4.exe)，请在「STM32 / MCP 接口」配置 UV4.exe 路径。")
            try:
                proj = _resolve_allowed(uvprojx_path, allowed_roots, work_dir)
            except PermissionError as e:
                return ToolResult(False, str(e))
            if not proj.is_file() or proj.suffix.lower() != ".uvprojx":
                return ToolResult(False, f"无效的 Keil 工程文件：{proj}")
            with tempfile.NamedTemporaryFile(suffix=".log", delete=False) as tf:
                log_path = Path(tf.name)
            try:
                cmd = [str(uv4), "-r" if rebuild else "-b", str(proj), "-j0", "-o", str(log_path)]
                if target:
                    cmd.extend(["-t", target])
                proc = _run_cli(cmd, proj.parent)
                log_txt = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
                parsed = _parse_keil_log(log_txt)
                # UV4 exit codes: 0=no err/warn, 1=warnings only, 2=errors, 3=fatal, 11-15=project/license issue
                ok = proc.returncode in (0, 1) and not parsed["errors"]
                summary = (
                    f"UV4 exit={proc.returncode}, errors={len(parsed['errors'])}, warnings={len(parsed['warnings'])}"
                )
                if parsed["footprint"]:
                    fp = parsed["footprint"]
                    summary += f", Flash={fp['flash_bytes']}B, RAM={fp['ram_bytes']}B"
                return ToolResult(
                    ok,
                    f"{summary}\n{log_txt[-3000:]}",
                    {
                        "returncode": proc.returncode,
                        **parsed,
                        "project": str(proj),
                        "flash_hint": "如需烧录真机，请使用产出固件(.axf/.hex/.bin)调用 cube_cli(action='cubeprog_flash') 经人工审批执行。",
                    },
                )
            except subprocess.TimeoutExpired:
                return ToolResult(False, f"Keil5 编译超过 {_CLI_TIMEOUT_S:.0f}s 未完成，已终止。")
            finally:
                log_path.unlink(missing_ok=True)

        # A-8：已彻底移除僵尸工具 keil_flash（N2：.uvprojx 哈希无法绑定实际产出固件，改为 keil_build + cubeprog_flash）

        def _cube_cli(
            action: str,
            path: str = "",
            probe_serial: str = "",
            load_addr: str = "",
            expected_chip_id: str = "",
        ) -> ToolResult:
            probe = mcp_client.probe_stm32_toolchains(cfg)["paths"]
            act = (action or "").strip().lower()
            if act == "probe_info":
                exe = probe.get("cubeprog")
                if not exe:
                    return ToolResult(False, "未找到 STM32_Programmer_CLI，请安装 STM32CubeProgrammer 或配置路径。")
                proc = _run_cli([str(exe), "-l"], work_dir, timeout=30.0)
                out = (proc.stdout or "") + (proc.stderr or "")
                return ToolResult(proc.returncode == 0, out[-3000:], {"returncode": proc.returncode})

            if not path:
                return ToolResult(False, f"action={act} 必须提供 path 参数")
            try:
                target_path = _resolve_allowed(path, allowed_roots, work_dir)
            except PermissionError as e:
                return ToolResult(False, str(e))

            if act == "cubeprog_flash":
                if not _as_bool(cfg.get("allow_flash")):
                    return ToolResult(False, "未开启烧录授权（allow_flash=false），拒绝写入真机 Flash。")
                if not target_path.is_file() or target_path.suffix.lower() not in policy.FIRMWARE_EXTS:
                    return ToolResult(False, f"无效的固件文件（仅允许 {sorted(policy.FIRMWARE_EXTS)}）：{target_path}")
                addr = (load_addr or ("0x08000000" if target_path.suffix.lower() == ".bin" else "")).strip()
                if addr and not policy.HEX_ADDR_RE.fullmatch(addr):
                    return ToolResult(False, f"非法的烧录地址：{addr!r}（必须是 0x 十六进制地址）")
                if approvals is None:
                    return ToolResult(False, "未注入审批服务，拒绝写入真机 Flash。")
                fa = approvals
                try:
                    ps = fa.validate_probe_serial(probe_serial)
                except PermissionError as e:
                    return ToolResult(False, str(e))
                approved, ticket = fa.consume_or_request(
                    tenant_id=tenant_id,
                    action="cubeprog_flash",
                    target_path=target_path,
                    probe_serial=ps,
                    load_addr=addr,
                    expected_chip_id=(expected_chip_id or "").strip(),
                    requested_by=requested_by,
                )
                if not approved:
                    return ToolResult(
                        False,
                        f"需要人工审批（已生成私有快照与待审批单 {ticket['id']}，绑定 SHA-256={ticket['file_sha256'][:16]}…"
                        + (f"，探针={ps}" if ps else "，未指定探针序列号")
                        + "）。请管理员在界面「烧录审批」面板或 /api/flash/approve 明确批准后再重试；模型无权自行确认烧录。",
                        {"status": "pending_approval", "approval": ticket},
                    )
                lk = fa.probe_lock(ps, tenant_id=tenant_id)
                if not lk.acquire(blocking=False):
                    fa.record_result(ticket["id"], tenant_id, requested_by, False, "探针并发锁定")
                    return ToolResult(False, f"探针 {ps or 'global-swd'} 正在执行其他烧录任务，已拒绝并发烧录。")
                try:
                    exe = probe.get("cubeprog")
                    if not exe:
                        fa.record_result(ticket["id"], tenant_id, requested_by, False, "未找到 STM32_Programmer_CLI")
                        return ToolResult(False, "未找到 STM32_Programmer_CLI。")
                    # 严格单参数列表传参（彻底禁止 .split() 拼接导致 CLI 选项注入，N1）
                    conn_args = ["port=SWD"]
                    if ps:
                        conn_args.append(f"sn={ps}")
                    # 仅烧录服务端私有只读快照（彻底消除 N4 TOCTOU 竞态）
                    snap_path = Path(ticket["snapshot_path"])
                    cmd = [str(exe), "-c", *conn_args, "-w", str(snap_path)]
                    if snap_path.suffix.lower() == ".bin":
                        cmd.append(addr or "0x08000000")
                    cmd.extend(["-v", "-rst"])
                    proc = _run_cli(cmd, snap_path.parent)
                    out = (proc.stdout or "") + (proc.stderr or "")
                    ok = proc.returncode == 0
                    fa.record_result(ticket["id"], tenant_id, requested_by, ok, f"exit={proc.returncode}")
                    return ToolResult(
                        ok,
                        out[-3000:],
                        {
                            "returncode": proc.returncode,
                            "approval_id": ticket["id"],
                            "snapshot_sha256": ticket["file_sha256"],
                        },
                    )
                finally:
                    lk.release()

            if act == "cubemx_gen":
                exe = probe.get("cubemx")
                if not exe:
                    return ToolResult(False, "未找到 STM32CubeMX。")
                if target_path.suffix.lower() != ".ioc" or not target_path.is_file():
                    return ToolResult(False, f"cubemx_gen 需要有效的 .ioc 文件：{target_path}")
                with tempfile.NamedTemporaryFile("w", suffix=".script", delete=False, encoding="utf-8") as sf:
                    sf.write(f'config load "{target_path}"\nproject generate\nexit\n')
                    sp = Path(sf.name)
                try:
                    proc = _run_cli([str(exe), "-q", str(sp)], target_path.parent)
                    out = (proc.stdout or "") + (proc.stderr or "")
                    return ToolResult(proc.returncode == 0, out[-3000:], {"returncode": proc.returncode})
                finally:
                    sp.unlink(missing_ok=True)

            if act == "cubeide_build":
                exe = probe.get("cubeide")
                if not exe:
                    return ToolResult(False, "未找到 STM32CubeIDE (stm32cubeidec)。")
                with tempfile.TemporaryDirectory(prefix="gk-cube-ws-") as ws:
                    cmd = [
                        str(exe),
                        "--launcher.suppressErrors",
                        "-nosplash",
                        "-application",
                        "org.eclipse.cdt.managedbuilder.core.headlessbuild",
                        "-data",
                        ws,
                        "-import",
                        str(target_path),
                        "-build",
                        "all",
                    ]
                    proc = _run_cli(cmd, target_path if target_path.is_dir() else target_path.parent)
                    out = (proc.stdout or "") + (proc.stderr or "")
                    return ToolResult(proc.returncode == 0, out[-3500:], {"returncode": proc.returncode})

            return ToolResult(
                False,
                f"不支持的 cube_cli action={act!r}（支持：probe_info / cubeprog_flash / cubemx_gen / cubeide_build）",
            )

        box.register(
            Tool(
                "stm32_toolchain_status",
                "查看本机 Keil5/CubeMX/CubeIDE/CubeProgrammer/pyOCD/OpenOCD 与授权工程目录状态。",
                {"type": "object", "properties": {}},
                _tc_status,
            )
        )
        box.register(
            Tool(
                "stm32_scan_project",
                "扫描授权目录中的 Keil(.uvprojx)、CubeMX(.ioc)、CubeIDE(.cproject)、CMake 与编译产物。",
                {"type": "object", "properties": {"root_path": {"type": "string"}}},
                _scan_project,
            )
        )
        box.register(
            Tool(
                "stm32_read_ext_file",
                "按行号读取外部授权 STM32 工程内的源码或配置文件。",
                {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "start_line": {"type": "integer"},
                        "end_line": {"type": "integer"},
                    },
                    "required": ["path"],
                },
                _read_ext,
            )
        )
        box.register(
            Tool(
                "stm32_write_ext_file",
                "修改外部授权 STM32 工程内的 C/H/汇编/链接脚本文件。",
                {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                    "required": ["path", "content"],
                },
                _write_ext,
            )
        )
        box.register(
            Tool(
                "keil_build",
                "调用桌面 Keil5 (UV4.exe) 编译 .uvprojx 工程并返回结构化报错与 Flash/RAM 占用（如需烧录请使用产出固件调用 cube_cli(action='cubeprog_flash')）。",
                {
                    "type": "object",
                    "properties": {
                        "uvprojx_path": {"type": "string"},
                        "target": {"type": "string"},
                        "rebuild": {"type": "boolean"},
                    },
                    "required": ["uvprojx_path"],
                },
                _keil_build,
            )
        )
        # A-8：已下架永远返回失败的僵尸工具 keil_flash，避免模型空耗调用轮次
        cube_actions = ["probe_info", "cubemx_gen", "cubeide_build"]
        cube_desc = "调用 STM32Cube 工具链：probe_info / cubemx_gen / cubeide_build（未注入审批服务，已禁用烧录）。"
        if approvals is not None:
            cube_actions.append("cubeprog_flash")
            cube_desc = "调用 STM32Cube 工具链：probe_info / cubemx_gen / cubeide_build / cubeprog_flash（烧录只读私有快照并走服务端人工审批单）。"
        box.register(
            Tool(
                "cube_cli",
                cube_desc,
                {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": cube_actions,
                        },
                        "path": {"type": "string"},
                        "probe_serial": {"type": "string", "description": "可选：严格校验的探针序列号"},
                        "load_addr": {"type": "string", "description": "可选：.bin 烧录起始地址（默认 0x08000000）"},
                        "expected_chip_id": {"type": "string", "description": "可选：期望核对的芯片 ID"},
                    },
                    "required": ["action"],
                },
                _cube_cli,
            )
        )

    # 3. 挂载外部开源 MCP Server 暴露的工具（mcp__<server>__<tool>）
    if mcp_manager is not None:
        for mt in mcp_manager.mounted.values():

            def _make_fn(ename: str):
                def _call(**kwargs) -> ToolResult:
                    res = mcp_manager.call(
                        ename,
                        kwargs,
                        tenant_id=tenant_id or "default",
                        requested_by=requested_by or "agent",
                    )
                    return ToolResult(
                        bool(res.get("ok")), str(res.get("text") or ""), {"mcp_tool": ename, "raw": res.get("raw")}
                    )

                return _call

            box.register(Tool(mt.exposed_name, mt.description, mt.parameters, _make_fn(mt.exposed_name)))

    return box
