"""嵌入式金样例的结构完整性（不需要工具链）。

真跑金样例（编译 + 测试）需要 PlatformIO，在 Linux CI job 里跑；
这里只验证「金样例结构没被破坏」，这样 Windows 上也能守住护栏。

冻结的内容（架构方案 7.1 指定的三个样例）：
    gpio_blink   GPIO 闪灯
    uart_echo    UART 回显 + 超时保护
    timer_irq    定时器中断

每个样例必须：
  1. requirements.json 里的每条需求都列了 test_ids
  2. 每个 test_id 在 test/*.c 里真的被 RUN_TEST 了（防止写了个不存在的测试名）
  3. 被测代码在 lib/ 下（pio test 只链 lib/ 与 test/，不链 src/）
  4. src/ 存在（pio run / pio check 需要）
  5. 声明的外设都在 Renode 支持清单里
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SAMPLES = ROOT / "directions" / "embedded" / "samples"
GOLDEN = ("gpio_blink", "uart_echo", "timer_irq")


def _load_tools():
    spec = importlib.util.spec_from_file_location(
        "emb_tools_samples", ROOT / "directions" / "embedded" / "tools.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["emb_tools_samples"] = m
    try:
        spec.loader.exec_module(m)
    finally:
        sys.modules.pop("emb_tools_samples", None)
    return m


T = _load_tools()


def _reqs(name: str) -> list[dict]:
    p = SAMPLES / name / "requirements.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    return data["requirements"]


def _run_tests(name: str) -> set[str]:
    """test/*.c 里被 RUN_TEST 的测试名。"""
    out: set[str] = set()
    for f in (SAMPLES / name / "test").glob("*.c"):
        out |= set(re.findall(r"RUN_TEST\s*\(\s*(\w+)\s*\)", f.read_text(encoding="utf-8")))
    return out


def _defined_tests(name: str) -> set[str]:
    """test/*.c 里定义的测试函数名。"""
    out: set[str] = set()
    for f in (SAMPLES / name / "test").glob("*.c"):
        out |= set(re.findall(r"^\s*void\s+(test_\w+)\s*\(\s*void\s*\)", f.read_text(encoding="utf-8"), re.M))
    return out


def test_three_golden_samples_exist():
    """架构方案 7.1 指定三个样例，缺一个就是护栏缺口。"""
    for n in GOLDEN:
        assert (SAMPLES / n).is_dir(), f"缺金样例 {n}"
    assert sorted(p.name for p in SAMPLES.iterdir() if p.is_dir()) == sorted(GOLDEN)


@pytest.mark.parametrize("name", GOLDEN)
def test_sample_structure_complete(name):
    d = SAMPLES / name
    for rel in ("platformio.ini", "requirements.json", "src/main.c", "test"):
        assert (d / rel).exists(), f"{name} 缺 {rel}"
    libs = list((d / "lib").rglob("*.c")) if (d / "lib").is_dir() else []
    assert libs, f"{name} 被测代码必须在 lib/ 下（pio test 不链 src/）"


@pytest.mark.parametrize("name", GOLDEN)
def test_every_requirement_has_tests(name):
    reqs = _reqs(name)
    assert reqs, f"{name} 零需求 —— 零需求会被判未判定，金样例就没意义了"
    for r in reqs:
        assert r.get("id"), f"{name} 需求缺 id"
        assert r.get("text"), f"{name} 需求 {r.get('id')} 缺文本"
        assert r.get("test_ids"), f"{name} 需求 {r['id']} 没有列 test_ids"


@pytest.mark.parametrize("name", GOLDEN)
def test_referenced_tests_actually_run(name):
    """requirements.json 引用的测试必须真的被 RUN_TEST，否则是空引用。"""
    run = _run_tests(name)
    for r in _reqs(name):
        for tid in r["test_ids"]:
            assert tid in run, f"{name}/{r['id']} 引用的 {tid} 没有被 RUN_TEST（实际跑了 {sorted(run)}）"


@pytest.mark.parametrize("name", GOLDEN)
def test_no_orphan_tests(name):
    """定义了但没 RUN_TEST 的测试 = 摆设，删掉或接上。"""
    defined = _defined_tests(name)
    run = _run_tests(name)
    orphan = defined - run
    assert not orphan, f"{name} 有测试定义了但没跑：{sorted(orphan)}"
    undefined = run - defined
    assert not undefined, f"{name} RUN_TEST 了不存在的测试：{sorted(undefined)}"


@pytest.mark.parametrize("name", GOLDEN)
def test_all_declared_tests_are_linked_to_requirements(name):
    """每个跑了的测试都该挂在某条需求上 —— 否则「覆盖」是假的。"""
    declared = {tid for r in _reqs(name) for tid in r["test_ids"]}
    run = _run_tests(name)
    unlinked = run - declared
    assert not unlinked, f"{name} 有测试没挂到任何需求上：{sorted(unlinked)}"


@pytest.mark.parametrize("name", GOLDEN)
def test_peripherals_are_supported(name):
    """声明的外设必须在 Renode 支持清单里 —— 不支持就得判未判定。"""
    for r in _reqs(name):
        for p in r.get("peripherals") or []:
            assert p.lower() in T.RENODE_PERIPHERALS, \
                f"{name}/{r['id']} 声明了平台不支持的外设 {p}"


@pytest.mark.parametrize("name", GOLDEN)
def test_platformio_ini_uses_native_platform(name):
    """金样例必须能在无工具链的 CI 上跑 —— 用 native 平台。"""
    txt = (SAMPLES / name / "platformio.ini").read_text(encoding="utf-8")
    assert "platform = native" in txt, f"{name} 必须用 native 平台（真机平台需要下载工具链）"
    assert "test_framework = unity" in txt


def test_uart_sample_covers_overflow_and_timeout():
    """UART 样例必须覆盖缓冲溢出与超时（架构方案 7.1 的两个硬要求）。"""
    text = "\n".join(f.read_text(encoding="utf-8")
                     for f in (SAMPLES / "uart_echo").rglob("*")
                     if f.suffix in (".c", ".h"))
    assert "ECHO_BUF_MAX" in text, "必须定义缓冲区上限"
    assert "echo_push" in text and "return 0" in text, "缓冲满必须拒绝（不越界写）"
    assert "ECHO_TIMEOUT_TICKS" in text, "必须有超时保护"
    assert "echo_timed_out" in text, "必须能报超时"


def test_gpio_sample_is_tick_based_not_accumulator():
    """GPIO 闪灯必须按 tick 计算，不能用累加计数器（溢出与漏调都会错）。"""
    text = (SAMPLES / "gpio_blink" / "lib" / "app" / "app.c").read_text(encoding="utf-8")
    assert "BLINK_TICKS" in text
    assert "tick /" in text, "必须用 tick / 周期，而不是累加计数器"
    assert "static" not in text.split("int led_state_at")[0], "不要用静态累加器（漏调会永久错位）"


def test_timer_sample_resets_counter_before_flip():
    """定时器翻转时必须先清零再翻转，否则会漏一次。"""
    text = (SAMPLES / "timer_irq" / "lib" / "app" / "app.c").read_text(encoding="utf-8")
    body = text.split("int irq_on_timer")[1]
    assert "ms_since_flip = 0" in body, "翻转时必须清零计数器"
    # 清零必须在翻转之前
    assert body.index("ms_since_flip = 0") < body.index("s->led = s->led ? 0 : 1"), \
        "必须先清零再翻转（否则漏一拍）"
