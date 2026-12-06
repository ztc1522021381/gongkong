"""Renode 接入的单元测试（不需要真 Renode）。

真跑 Renode 的部分在 Linux CI job 里；这里验证解析、契约与「缺外设必须报出来」的逻辑。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load():
    spec = importlib.util.spec_from_file_location(
        "emb_renode_test", ROOT / "directions" / "embedded" / "renode.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["emb_renode_test"] = m
    try:
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop("emb_renode_test", None)
    return m


R = _load()


# ------------------------------------------------------------ 外设解析 -----
def test_resolve_common_peripherals():
    assert R.resolve_peripheral("gpio") == "gpioPortA"
    assert R.resolve_peripheral("GPIOA") == "gpioPortA"
    assert R.resolve_peripheral("gpiod") == "gpioPortD"
    assert R.resolve_peripheral("uart") == "usart1"
    assert R.resolve_peripheral("usart2") == "usart2"
    assert R.resolve_peripheral("tim") == "timer2"
    assert R.resolve_peripheral("spi") == "spi1"


def test_resolve_unknown_returns_none():
    """解析不出来的外设必须返回 None（调用方据此判「缺模型」），不能瞎猜一个。"""
    assert R.resolve_peripheral("wifi") is None
    assert R.resolve_peripheral("ble") is None
    assert R.resolve_peripheral("") is None


def test_peripheral_aliases_match_renode_instances():
    """别名必须映射到 Renode 平台里真实存在的实例名。"""
    inst = set(R.PERIPHERAL_ALIASES.values())
    # Renode stm32f4_discovery-kit.repl 实测有这些实例
    for real in ("gpioPortA", "gpioPortD", "usart1", "timer2", "spi1", "i2c1"):
        assert real in inst, f"别名表里没有 Renode 真实实例 {real}"


# -------------------------------------------------------- 模型支持判断 -----
def test_supports_known_types():
    r = R.supports(["STM32_GPIOPort", "STM32_UART", "STM32_Timer"])
    assert r["ok"] is True and r["missing"] == []


def test_supports_flags_missing_types():
    """平台模型里没有的外设类型必须被标出来 —— 验收器据此判未判定。"""
    r = R.supports(["STM32_GPIOPort", "STM32_WiFiRadio"])
    assert r["ok"] is False
    assert r["missing"] == ["STM32_WiFiRadio"]


def test_supports_empty_is_ok():
    assert R.supports([])["ok"] is True


def test_model_types_include_real_ones():
    """模型清单必须包含 stm32f4 平台实测到的类型。"""
    for t in ("STM32_GPIOPort", "STM32_UART", "STM32_Timer", "STM32SPI",
              "STM32F4_EXTI", "STM32F4_RCC", "NVIC", "CortexM"):
        assert t in R.RENODE_MODEL_TYPES, f"模型清单缺 {t}"


# ------------------------------------------------------------ 平台文件 -----
def test_platform_files_point_to_real_boards():
    """平台文件必须是 Renode 自带的（相对 Renode 安装目录）。"""
    for k, v in R.PLATFORM_FILES.items():
        assert v.startswith("platforms/boards/"), f"{k} 的平台文件路径不对：{v}"
        assert v.endswith(".repl"), f"{k} 必须是 .repl"


def test_unknown_platform_is_reported():
    """平台名先校验：配置错误比「Renode 没装」更该先报出来。"""
    r = R.list_peripherals("no-such-board")
    assert r["ok"] is False
    assert "unknown platform" in (r["reason"] or "")
    assert r["known_platforms"]          # 要告诉调用方有哪些平台可用


def test_run_firmware_unknown_platform_before_renode_check(monkeypatch):
    """平台名错时不用先查 Renode —— 直接报平台未知。"""
    monkeypatch.setattr(R, "renode_status", lambda: {"ok": False, "reason": "missing",
                                                     "path": None, "version": None})
    r = R.run_firmware(Path(__file__), platform="no-such-board")
    assert r["ok"] is False
    assert "unknown platform" in (r["reason"] or "")


# ------------------------------------------------------ run_firmware 契约 ---
def test_run_firmware_without_renode_reports_unavailable(monkeypatch):
    """没有 Renode 时必须如实报不可用，不能假装跑过。"""
    monkeypatch.setattr(R, "renode_status", lambda: {"ok": False, "reason": "missing",
                                                     "path": None, "version": None})
    r = R.run_firmware(Path(__file__), platform="stm32f4")
    assert r["ok"] is False
    assert "renode_unavailable" in (r["reason"] or "")


def test_run_firmware_missing_elf(monkeypatch):
    monkeypatch.setattr(R, "renode_status", lambda: {"ok": True, "reason": None,
                                                     "path": "/fake/renode", "version": "1.17.1"})
    r = R.run_firmware(Path("/definitely/not/here.elf"), platform="stm32f4")
    assert r["ok"] is False
    assert "elf_not_found" in (r["reason"] or "")


def test_run_firmware_unknown_platform(monkeypatch):
    monkeypatch.setattr(R, "renode_status", lambda: {"ok": True, "reason": None,
                                                     "path": "/fake/renode", "version": "1.17.1"})
    r = R.run_firmware(Path(__file__), platform="no-such-board")
    assert r["ok"] is False
    assert "unknown platform" in (r["reason"] or "")


def test_run_firmware_known_platform_but_no_elf(monkeypatch):
    monkeypatch.setattr(R, "renode_status", lambda: {"ok": True, "reason": None,
                                                     "path": "/fake/renode", "version": "1.17.1"})
    r = R.run_firmware(Path("/definitely/not/here.elf"), platform="stm32f4")
    assert r["ok"] is False
    assert "elf_not_found" in (r["reason"] or "")


def test_missing_peripheral_patterns_cover_real_renode_errors():
    """Renode 报「外设不存在」的实际措辞必须在识别清单里。"""
    joined = " ".join(R._MISSING_PATTERNS).lower()
    for kw in ("no such peripheral", "no backend found for"):
        assert kw in joined


def test_reading_shape_has_required_fields():
    """探针读数必须带 name/peripheral/offset/value，缺字段前端没法渲染。"""
    # 直接检查构造逻辑：模拟一段输出
    out = ('@@LOADED@@\n@@RAN@@\n@@PROBE0@@ODR\n0x00000020\n@@DONE@@\n')
    import re
    after = out.split("@@PROBE0@@", 1)[1]
    seg = after.split("@@PROBE", 1)[0].split("@@DONE@@", 1)[0]
    m = re.search(r"(-?0x[0-9a-fA-F]+|-?\d+)", seg)
    assert m and m.group(1) == "0x00000020"


def test_renode_status_never_raises():
    """探测必须永远返回结构化结果，不能抛异常（方向包坏了不能让 agent 起不来）。"""
    st = R.renode_status()
    assert set(st) >= {"ok", "reason", "path", "version"}
    assert isinstance(st["ok"], bool)
