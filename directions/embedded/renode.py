"""Renode 模拟器接入：把 .resc 脚本执行结果变成可判定的证据。

为什么需要
----------
嵌入式方向的验收器需要「测试在模拟器里通过」的证据。两条路：
  1. pio test（native 平台，纯逻辑单元测试）—— 已接好
  2. renode（真实 ARM 固件 + 外设模型）—— 本模块

第 2 条是「模拟器缺所需外设模型就判未判定」这条规则的实现基础：
只有真跑一次，才知道平台有没有这个外设模型。

无头环境注意
------------
- showAnalyzer 需要图形后端，无头（--disable-xwt）下会报错，不能用
- 读外设状态用 `sysbus.<peripheral> ReadDoubleWord <offset>`
- Renode 的 WARNING（未建模寄存器）是正常的，不算失败
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

RENODE_TIMEOUT = 300.0

# STM32 外设名 → Renode 里的外设实例名（stm32f4_discovery-kit.repl 实测）
PERIPHERAL_ALIASES = {
    "gpio": "gpioPortA",
    "gpioa": "gpioPortA",
    "gpiob": "gpioPortB",
    "gpioc": "gpioPortC",
    "gpiod": "gpioPortD",
    "gpioe": "gpioPortE",
    "uart": "usart1",
    "usart1": "usart1",
    "usart2": "usart2",
    "usart3": "usart3",
    "uart4": "uart4",
    "uart5": "uart5",
    "tim": "timer2",
    "tim2": "timer2",
    "tim3": "timer3",
    "tim4": "timer4",
    "timer2": "timer2",
    "timer3": "timer3",
    "spi": "spi1",
    "spi1": "spi1",
    "i2c": "i2c1",
    "i2c1": "i2c1",
}

# Renode 平台模型里实际存在的外设类型（实测 stm32f4_discovery-kit.repl）
RENODE_MODEL_TYPES = frozenset(
    {
        "STM32_GPIOPort",
        "STM32_UART",
        "STM32_Timer",
        "STM32SPI",
        "STM32F1_I2C",
        "STM32F4_EXTI",
        "STM32F4_RCC",
        "STM32F4_RTC",
        "STM32F4_FlashController",
        "STM32_CRC",
        "STM32_PWR",
        "STM32_RNG",
        "STM32_IndependentWatchdog",
        "STM32DMA",
        "STMCAN",
        "NVIC",
        "CortexM",
        "SystemBus",
        "MappedMemory",
        "LED",
        "Button",
        "BitBanding",
        "SynopsysEthernetMAC",
        "EthernetPhysicalLayer",
    }
)

# 平台描述文件（相对 Renode 安装目录）
PLATFORM_FILES = {
    "stm32f4": "platforms/boards/stm32f4_discovery-kit.repl",
    "stm32f103": "platforms/boards/stm32f103.repl",
    "stm32h7": "platforms/boards/stm32h7_renode_reference_platform.repl",
}

# Renode 输出里表示「外设模型缺失」的关键词
_MISSING_PATTERNS = (
    "no such peripheral",
    "not found in the platform",
    "unknown peripheral",
    "no backend found for",
    "cannot find peripheral",
)


def _renode_bin() -> str | None:
    """找 renode：RENODE_BIN > PATH > 常见安装位置。"""
    env = (os.environ.get("RENODE_BIN") or "").strip()
    if env and Path(env).exists():
        return env
    for c in ("renode", "renode.sh"):
        p = shutil.which(c)
        if p:
            return p
    home = Path.home()
    for c in (
        home / "renode" / "renode",
        home / "renode" / "renode.sh",
        Path("/opt/renode/renode"),
        Path("/usr/share/renode/renode"),
    ):
        if c.exists():
            return str(c)
    return None


def renode_status() -> dict:
    """Renode 可用性与版本。"""
    exe = _renode_bin()
    if not exe:
        return {"ok": False, "reason": "missing", "path": None, "version": None}
    import runtime as _rt

    try:
        r = _rt.exec_cmd([exe, "--version"], timeout=60.0, env=_rt.minimal_env())
        if r.timed_out:
            return {"ok": False, "reason": "timeout", "path": exe, "version": None}
        out = (r.stdout or "") + (r.stderr or "")
        m = re.search(r"Renode\s+v?([\d.]+)", out)
        return {"ok": True, "reason": None, "path": exe, "version": m.group(1) if m else "unknown"}
    except OSError as e:
        return {"ok": False, "reason": f"unusable: {e}", "path": exe, "version": None}


def resolve_peripheral(name: str) -> str | None:
    """把「gpio」「tim2」这类通用名解析成 Renode 里的实例名。"""
    return PERIPHERAL_ALIASES.get((name or "").strip().lower())


def list_peripherals(platform: str = "stm32f4") -> dict:
    """列出平台模型里的外设实例与类型（用于判断「模拟器有没有这个外设」）。"""
    # 先校验平台名：配置错误比「Renode 没装」更该先报出来
    repl = PLATFORM_FILES.get(platform)
    if not repl:
        return {
            "ok": False,
            "reason": f"unknown platform {platform}",
            "peripherals": [],
            "types": [],
            "known_platforms": sorted(PLATFORM_FILES),
        }
    st = renode_status()
    if not st["ok"]:
        return {
            "ok": False,
            "reason": st["reason"],
            "peripherals": [],
            "types": [],
            "known_platforms": sorted(PLATFORM_FILES),
        }
    script = f'mach create "probe"\nmachine LoadPlatformDescription @{repl}\nperipherals\nquit\n'
    out = _run_script(st["path"], script)
    if out is None:
        return {"ok": False, "reason": "run_failed", "peripherals": [], "types": []}
    # 形如：├── gpioPortA (STM32_GPIOPort)
    found = re.findall(r"([A-Za-z_][\w]*)\s*\(([A-Za-z_][\w]*)\)", out)
    peripherals = [{"name": n, "type": t} for n, t in found]
    return {
        "ok": True,
        "reason": None,
        "peripherals": peripherals,
        "types": sorted({t for _, t in found}),
        "raw_tail": out[-800:],
    }


def _run_script(exe: str, script: str, cwd: Path | None = None) -> str | None:
    """执行一段 .resc 脚本，返回输出。失败返回 None。"""
    with tempfile.NamedTemporaryFile("w", suffix=".resc", delete=False, encoding="utf-8") as f:
        f.write(script)
        path = Path(f.name)
    import runtime as _rt

    try:
        r = _rt.exec_cmd(
            [exe, "--disable-xwt", "--console", "-e", f"include @{path}"],
            cwd=cwd,
            timeout=float(RENODE_TIMEOUT),
            env=_rt.minimal_env(),
        )
        if r.timed_out:
            return None
        return (r.stdout or "") + (r.stderr or "")
    except OSError:
        return None
    finally:
        path.unlink(missing_ok=True)


def run_firmware(
    elf: Path,
    *,
    platform: str = "stm32f4",
    run_for_s: float = 1.0,
    probes: list[dict] | None = None,
) -> dict:
    """在模拟器里跑 ARM 固件并读取外设状态。

    probes: [{"peripheral": "gpio", "offset": "0x14", "name": "ODR"}]
            offset 是外设寄存器偏移（不是绝对地址）
    返回：
        ok                 跑成功没有
        missing_peripherals 模拟器缺的外设（要判未判定）
        readings           每个探针读到的值
        warnings          Renode 的 WARNING（未建模寄存器，正常）
    """
    # 校验顺序：平台名 → ELF 存在 → Renode 可用。
    # 配置错误（平台名写错、ELF 路径错）比「Renode 没装」更该先报出来。
    repl = PLATFORM_FILES.get(platform)
    if not repl:
        return {
            "ok": False,
            "reason": f"unknown platform {platform}",
            "missing_peripherals": [],
            "readings": [],
            "warnings": [],
            "known_platforms": sorted(PLATFORM_FILES),
        }
    if not Path(elf).exists():
        return {
            "ok": False,
            "reason": f"elf_not_found:{elf}",
            "missing_peripherals": [],
            "readings": [],
            "warnings": [],
        }
    st = renode_status()
    if not st["ok"]:
        return {
            "ok": False,
            "reason": f"renode_unavailable:{st['reason']}",
            "missing_peripherals": [],
            "readings": [],
            "warnings": [],
        }

    probes = probes or []
    lines = [
        'mach create "target"',
        f"machine LoadPlatformDescription @{repl}",
        f"sysbus LoadELF @{Path(elf).resolve()}",
        'echo "@@LOADED@@"',
        f'emulation RunFor "{run_for_s}"',
        'echo "@@RAN@@"',
    ]
    for i, p in enumerate(probes):
        inst = resolve_peripheral(p.get("peripheral", ""))
        if not inst:
            continue
        off = p.get("offset", "0x0")
        lines.append(f'echo "@@PROBE{i}@@{p.get("name", inst)}"')
        lines.append(f"sysbus.{inst} ReadDoubleWord {off}")
    lines.append('echo "@@DONE@@"')
    lines.append("quit")

    out = _run_script(st["path"], "\n".join(lines), cwd=Path(elf).parent)
    if out is None:
        return {
            "ok": False,
            "reason": "run_timeout_or_failed",
            "missing_peripherals": [],
            "readings": [],
            "warnings": [],
        }

    ok = "@@RAN@@" in out
    warnings = [ln.strip() for ln in out.splitlines() if "[WARNING]" in ln][:20]
    missing: list[str] = []
    low = out.lower()
    for pat in _MISSING_PATTERNS:
        if pat in low:
            # 抓出具体是哪个外设
            for m in re.finditer(r"(?:peripheral|for)[:\s]+([A-Za-z_][\w.]*)", out, re.I):
                missing.append(m.group(1))
            break

    readings: list[dict] = []
    for i, p in enumerate(probes):
        tag = f"@@PROBE{i}@@"
        if tag not in out:
            continue
        after = out.split(tag, 1)[1]
        name = p.get("name") or resolve_peripheral(p.get("peripheral", "")) or "?"
        # 下一个探针标记之前的内容里找数值
        seg = after.split("@@PROBE", 1)[0].split("@@DONE@@", 1)[0]
        m = re.search(r"(-?0x[0-9a-fA-F]+|-?\d+)", seg)
        readings.append(
            {
                "name": name,
                "peripheral": p.get("peripheral", ""),
                "offset": p.get("offset", "0x0"),
                "value": m.group(1) if m else None,
            }
        )

    return {
        "ok": ok,
        "reason": None if ok else "firmware_did_not_run",
        "missing_peripherals": sorted(set(missing)),
        "readings": readings,
        "warnings": warnings,
        "renode_version": st["version"],
        "platform": platform,
        "run_for_s": run_for_s,
        "raw_tail": out[-1500:],
    }


def supports(peripheral_types: list[str]) -> dict:
    """判断平台模型是否支持这些外设类型（给验收器判「缺模型 → 未判定」用）。"""
    missing = [t for t in (peripheral_types or []) if t not in RENODE_MODEL_TYPES]
    return {"ok": not missing, "missing": missing, "supported": sorted(RENODE_MODEL_TYPES)}
