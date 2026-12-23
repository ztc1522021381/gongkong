"""嵌入式方向的工具适配器：把 PlatformIO / Renode / cppcheck 粘合成 agent 能调的工具。

设计原则（与 PLC 方向一致）：
  1. 语义级工具，不是 bash —— agent 拿不到任意命令执行权
  2. 每个工具返回「可定位」的信息：文件/行/列
  3. 刻意不支持的危险操作在禁用清单外直接拒绝
  4. 全部带超时，子进程被杀

工具清单：
  pio_build        编译（pio run）
  pio_check        静态检查（pio check）
  pio_test         模拟器里跑单元测试（pio test）—— 返回三态 verdict
  renode_run       直接跑 Renode 脚本（调试用）
  lookup_register  查 SVD 寄存器定义
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 仿真与构建超时（秒）。PlatformIO 首次会下载工具链，可能很慢。
BUILD_TIMEOUT = 600.0
CHECK_TIMEOUT = 300.0
TEST_TIMEOUT = 600.0

# 禁止的工具名：工控/嵌入式 agent 不许碰真实硬件
FORBIDDEN = frozenset(
    {
        "flash_device",  # 刷写真实芯片
        "write_register",  # 直接写真实寄存器
        "openocd",  # 调试器直连
        "jlink",  # 同上
        "stlink",  # 同上
        "shell",  # 任意命令
        "delete_file",
    }
)

# 模型允许写入的子目录与扩展名白名单（防 extra_scripts 主机代码执行与篡改考卷/需求/测试）
_WRITABLE_SUBDIRS = frozenset({"src", "lib", "include"})
_WRITABLE_EXTS = frozenset({".c", ".h", ".cpp", ".hpp", ".cc", ".s", ".asm", ".inc"})
_FORBIDDEN_FILENAMES = frozenset(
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


def is_forbidden_tool(name: str) -> bool:
    """识别直接工具名与 mcp__<srv>__<tool> 形式的禁用危险工具。"""
    raw = (name or "").strip().lower()
    if raw in FORBIDDEN:
        return True
    if raw.startswith("mcp__"):
        parts = raw.split("__", 2)
        tail = parts[-1]
        if tail in FORBIDDEN:
            return True
    return False


class EmbeddedError(RuntimeError):
    """嵌入式工具链不可用或配置有问题。"""


class ToolResult:
    """工具返回。刻意不用 dataclass —— dataclass 在类创建时会查
    sys.modules[cls.__module__]，用 importlib 动态加载（方向包就是这么加载的）
    时会抛 AttributeError: 'NoneType' object has no attribute '__dict__'。
    """

    __slots__ = ("ok", "content", "data")

    def __init__(self, ok: bool, content: str, data: dict | None = None):
        self.ok = bool(ok)
        self.content = content or ""
        self.data = data if data is not None else {}

    def __repr__(self) -> str:
        return f"ToolResult(ok={self.ok}, content={self.content[:40]!r})"


def _which(name: str) -> str | None:
    return shutil.which(name)


def _which_renode() -> str | None:
    """找 Renode：环境变量 RENODE_BIN > PATH > 常见安装位置。

    Renode 的 portable 版解压后不在 PATH 里，部署时用 RENODE_BIN 指过去。
    """
    import os

    env = (os.environ.get("RENODE_BIN") or "").strip()
    if env and Path(env).exists():
        return env
    for c in ("renode", "renode-test"):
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


def toolchain_status() -> dict:
    """探测工具链可用性。缺哪个就明确说哪个，不能假装有。

    renode 与 cppcheck 不是硬性依赖：没有它们时平台仍能编译与跑测试，
    但没有 renode 就无法在模拟器里验证 → 验收器会判未判定。
    """
    renode = _which_renode()
    out = {
        "pio": _which("pio") or _which("platformio"),
        "renode": renode,
        "cppcheck": _which("cppcheck"),
        "gcc": _which("gcc") or _which("arm-none-eabi-gcc"),
    }
    out["available"] = {k: bool(v) for k, v in out.items()}
    out["ok"] = bool(out["pio"]) and bool(out["gcc"])
    out["missing"] = [k for k, v in out["available"].items() if not v]
    out["blocking_missing"] = [k for k in ("pio", "gcc") if not out["available"][k]]
    out["advisory_missing"] = [k for k in ("renode", "cppcheck") if not out["available"][k]]
    return out


def _run(cmd: list[str], cwd: Path, timeout: float, what: str) -> subprocess.CompletedProcess:
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import runtime as _rt

    try:
        res = _rt.exec_cmd(cmd, cwd=cwd, timeout=timeout, env=_rt.minimal_env())
    except FileNotFoundError as e:
        raise EmbeddedError(f"{what} 找不到可执行文件：{cmd[0]}（工具链没装好？）") from e
    if res.timed_out:
        raise EmbeddedError(f"{what} 超过 {timeout:.0f}s 未返回，已终止子进程")
    return subprocess.CompletedProcess(cmd, res.returncode, res.stdout, res.stderr)


def _diagnostics(text: str) -> list[dict]:
    """从编译输出里抽可定位的诊断：文件、行、列、级别、消息。

    消息用 [^\n]* 而不是 .* —— re.M 只改 ^$，不改 .，
    用 .* 会跨行吞掉下一条诊断。
    """
    out = []
    # gcc/clang 风格：path/file.c:12:5: error: message
    pat = re.compile(
        r"^(?P<file>[^\s:]+\.[ch][pp]?):(?P<line>\d+):(?:(?P<col>\d+):)?[ \t]*"
        r"(?P<sev>error|warning|note):[ \t]*(?P<msg>[^\n]*)$",
        re.M,
    )
    for m in pat.finditer(text or ""):
        out.append(
            {
                "file": m.group("file"),
                "line": int(m.group("line")),
                "col": int(m.group("col")) if m.group("col") else None,
                "severity": m.group("sev"),
                "message": m.group("msg").strip()[:300],
            }
        )
    return out


def _parse_pio_test(text: str) -> list[dict]:
    """解析 pio test 输出，抽出每个测试的结果。

    PlatformIO 6.x 的实际格式（实测）：
        test/test_app.c:15: test_add_basic	[PASSED]
        test/test_uart.c:9: test_echo	[FAILED]
    Unity 直接输出（较老版本 / verbose）可能是：
        test/test_app.c:15:test_add_basic  PASS
        test/test_spi.c:9:test_x  SKIP  (no peripheral model)

    两种都认。方括号形式优先（PlatformIO 6.x 用这个）。
    """
    out: list[dict] = []
    seen: set[str] = set()

    # 形式一：PlatformIO 6.x —— file.c:15: test_name\t[PASSED]
    # 失败时名字后带断言消息：file.c:6: test_bad: Expected 0 Was 1\t[FAILED]
    # 注意：reason 必须用 [^\n]* 而不是 .* —— re.M 只改 ^$，不改 .，
    # 用 .* 会跨行吞掉下一条测试（实测 span 跨 86 字符）。
    pat_bracket = re.compile(
        r"^(?P<file>[^\s:]+\.c(?:pp)?):(?P<line>\d+):[ \t]*(?P<name>[\w_]+)"
        r"(?::[ \t]*(?P<detail>[^\n\[]*?))?[ \t]*"
        r"\[(?P<res>PASSED|FAILED|SKIPPED|IGNORED|ERRORED)\][ \t]*(?P<reason>[^\n]*)$",
        re.M,
    )
    for m in pat_bracket.finditer(text or ""):
        res = m.group("res")
        name = m.group("name")
        if name in seen:
            continue
        seen.add(name)
        # 断言消息优先（失败原因在名字后面那个位置）
        detail = (m.group("detail") or "").strip()
        tail = (m.group("reason") or "").strip()
        out.append(
            {
                "id": name,
                "name": name,
                "file": m.group("file"),
                "line": int(m.group("line")),
                "passed": res == "PASSED",
                "skipped": res in ("SKIPPED", "IGNORED"),
                "reason": detail or tail,
                "raw_status": res,
            }
        )

    # 形式二：Unity 裸格式 —— file.c:15:test_name  PASS
    pat_bare = re.compile(
        r"^(?P<file>[^\s:]+\.c(?:pp)?):(?P<line>\d+):(?P<name>[\w_]+)[ \t]+"
        r"(?P<res>PASS|FAIL|SKIP|IGNORE)(?:[ \t]+(?P<reason>[^\n]*))?$",
        re.M,
    )
    for m in pat_bare.finditer(text or ""):
        name = m.group("name")
        if name in seen:
            continue
        seen.add(name)
        res = m.group("res")
        out.append(
            {
                "id": name,
                "name": name,
                "file": m.group("file"),
                "line": int(m.group("line")),
                "passed": res == "PASS",
                "skipped": res in ("SKIP", "IGNORE"),
                "reason": (m.group("reason") or "").strip(),
                "raw_status": res,
            }
        )
    return out


def _parse_cppcheck(text: str) -> list[dict]:
    """解析 cppcheck 的 XML 或文本输出。"""
    out = []
    # 文本风格：src/main.c:12:5: error: Uninitialized variable [uninitvar]
    # 消息用 [^\n]* —— 见 _diagnostics 的说明
    pat = re.compile(
        r"^(?P<file>[^\s:]+\.[ch][pp]?):(?P<line>\d+):(?:(?P<col>\d+):)?[ \t]*"
        r"(?P<sev>error|warning|style|performance|portability|information):[ \t]*"
        r"(?P<msg>[^\n]*?)[ \t]*(?:\[(?P<id>[\w_]+)\])?[ \t]*$",
        re.M,
    )
    for m in pat.finditer(text or ""):
        out.append(
            {
                "file": m.group("file"),
                "line": int(m.group("line")),
                "col": int(m.group("col")) if m.group("col") else None,
                "severity": m.group("sev"),
                "message": m.group("msg").strip()[:300],
                "id": m.group("id") or "",
            }
        )
    return out


def _requirements_of(project_dir: Path) -> list[dict]:
    """读项目里的需求清单 requirements.json。

    格式：{"requirements": [{"id": "REQ-1", "text": "...", "test_ids": ["test_x"]}]}
    没有这个文件就是「需求未声明」—— 由 judge 判未判定。
    """
    p = project_dir / "requirements.json"
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise EmbeddedError(f"requirements.json 读不了：{e}") from e
    reqs = data.get("requirements") if isinstance(data, dict) else data
    return [r for r in (reqs or []) if isinstance(r, dict)]


def _board_of(project_dir: Path) -> str:
    """从 platformio.ini 读取板子型号（阶段 5.2：与外设列表分离）。"""
    p = project_dir / "platformio.ini"
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^\s*board\s*=\s*(\S+)", text, re.M)
    return m.group(1).strip().lower() if m else ""


def _peripherals_of(project_dir: Path) -> set[str]:
    """读项目声明要用到的外设（阶段 5.2：仅读 requirements.json，不再把 board 型号混入外设）。"""
    want: set[str] = set()
    r = project_dir / "requirements.json"
    if r.exists():
        try:
            data = json.loads(r.read_text(encoding="utf-8"))
            for req in data.get("requirements") or []:
                for per in req.get("peripherals") or []:
                    want.add(str(per).strip().lower())
        except (json.JSONDecodeError, OSError):
            pass
    return want


# Renode 支持的外设模型（常见 STM32 系列）。平台只支持这些，缺模型必须报未判定。
RENODE_PERIPHERALS = frozenset(
    {
        "gpio",
        "uart",
        "usart",
        "tim",
        "timer",
        "spi",
        "i2c",
        "adc",
        "dac",
        "dma",
        "exti",
        "rtc",
        "wdg",
        "iwdg",
        "wwdg",
        "pwr",
        "rcc",
        "flash",
        "nvic",
        "syscfg",
        "crc",
        "rng",
        "usb",
        "can",
        "sdio",
    }
)


def build(project_dir: Path, env: str | None = None) -> ToolResult:
    """编译。返回可定位的诊断。"""
    st = toolchain_status()
    if not st["ok"]:
        return ToolResult(False, f"工具链不完整，缺：{', '.join(st['blocking_missing'])}", {"toolchain": st})
    cmd = ["pio", "run"]
    if env:
        cmd += ["-e", env]
    try:
        proc = _run(cmd, project_dir, BUILD_TIMEOUT, "pio run")
    except EmbeddedError as e:
        return ToolResult(False, str(e), {"toolchain": st})
    out = (proc.stdout or "") + (proc.stderr or "")
    diags = _diagnostics(out)
    ok = proc.returncode == 0 and not any(d["severity"] == "error" for d in diags)
    errors = [d for d in diags if d["severity"] == "error"]
    if ok:
        msg = f"编译通过。{len(diags)} 条诊断（{len(errors)} 个错误）。"
    else:
        head = "\n".join(
            f"  {d['file']}:{d['line']}" + (f":{d['col']}" if d.get("col") else "") + f"  {d['message']}"
            for d in errors[:15]
        )
        msg = f"编译失败：{len(errors)} 个错误。\n{head}"
    return ToolResult(
        ok,
        msg,
        {
            "returncode": proc.returncode,
            "diagnostics": diags[:100],
            "errors": len(errors),
            "toolchain": st,
            "raw_tail": out[-1500:],
        },
    )


def _which_cppcheck() -> str | None:
    """找 cppcheck：PATH > PlatformIO 装的 tool-cppcheck。

    PlatformIO 把 cppcheck 放在 ~/.platformio/packages/tool-cppcheck/，不在 PATH 里。
    """
    p = _which("cppcheck")
    if p:
        return p
    import os

    for base in (os.environ.get("PLATFORMIO_CORE_DIR"), str(Path.home() / ".platformio"), "/root/.platformio"):
        if not base:
            continue
        cand = Path(base) / "packages" / "tool-cppcheck" / "cppcheck"
        if cand.exists():
            return str(cand)
    return None


def check(project_dir: Path, env: str | None = None) -> ToolResult:
    """静态检查。返回按级别分类的发现。

    关键：pio check 默认只扫 src/，**不扫 lib/** —— 而被测代码通常在 lib/ 下
    （pio test 只链 lib/ 与 test/，不链 src/）。实测漏掉未初始化变量就是这个原因。
    所以这里除了 pio check，还直接用 cppcheck 补扫 lib/ 与 test/。
    """
    st = toolchain_status()
    if not st["ok"]:
        return ToolResult(False, f"工具链不完整，缺：{', '.join(st['blocking_missing'])}", {"toolchain": st})
    findings: list[dict] = []
    raw_parts: list[str] = []

    # 1. pio check（扫 src/，配置来自 platformio.ini）
    pio_ran = False
    cppcheck_ran = False
    cmd = ["pio", "check"]
    if env:
        cmd += ["-e", env]
    try:
        proc = _run(cmd, project_dir, CHECK_TIMEOUT, "pio check")
        pio_ran = True
        out = (proc.stdout or "") + (proc.stderr or "")
        raw_parts.append(out)
        findings.extend(_parse_cppcheck(out))
    except EmbeddedError as e:
        raw_parts.append(str(e))

    # 2. 补扫 lib/ 与 test/（pio check 覆盖不到）
    extra_dirs = [d for d in ("lib", "test") if (project_dir / d).is_dir()]
    cc = _which_cppcheck()
    if extra_dirs and cc:
        try:
            proc = _run(
                [cc, "--enable=warning,style,performance,portability", "--error-exitcode=0", *extra_dirs],
                project_dir,
                CHECK_TIMEOUT,
                "cppcheck",
            )
            cppcheck_ran = True
            out = (proc.stdout or "") + (proc.stderr or "")
            raw_parts.append(out)
            findings.extend(_parse_cppcheck(out))
        except EmbeddedError as e:
            raw_parts.append(str(e))

    # 去重（pio check 与补扫可能都报同一处）
    seen: set[tuple] = set()
    uniq: list[dict] = []
    for f in findings:
        key = (f.get("file"), f.get("line"), f.get("id") or f.get("message"))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(f)
    findings = uniq

    blocking = [f for f in findings if f["severity"] == "error"]
    ok = not blocking
    if ok:
        msg = f"静态检查通过：{len(findings)} 条发现，0 个高危。"
    else:
        head = "\n".join(
            f"  {f['file']}:{f['line']} [{f['id'] or f['severity']}] {f['message']}" for f in blocking[:15]
        )
        msg = f"静态检查发现 {len(blocking)} 个高危问题，必须修：\n{head}"
    return ToolResult(
        ok,
        msg,
        {
            "ran": bool(pio_ran or cppcheck_ran),
            "pio_ran": pio_ran,
            "cppcheck_ran": cppcheck_ran,
            "findings": findings[:200],
            "blocking": len(blocking),
            "scanned": ["src"] + extra_dirs,
            "cppcheck": cc,
            "toolchain": st,
            "raw_tail": "\n".join(raw_parts)[-1500:],
        },
    )


def test(project_dir: Path, env: str | None = None) -> ToolResult:
    """在模拟器里跑单元测试，返回三态 verdict。

    这是嵌入式方向的「simulate_st」—— 结论口径由 directions/embedded/judge.py 给出，
    工具只负责收集证据（测试结果、外设覆盖），不自己判通过。
    """
    import importlib.util

    st = toolchain_status()
    if not st["ok"]:
        return ToolResult(
            False,
            f"工具链不完整，缺：{', '.join(st['blocking_missing'])}",
            {"toolchain": st, "verdict": "undetermined"},
        )
    import policy as _pol

    if _project_uses_native(project_dir) and not _pol.flag("GK_ALLOW_NATIVE_PIO", False):
        return ToolResult(
            False,
            "安全限制：检测到 platform = native（会在宿主机直接执行模型生成的 C 代码）。"
            "默认拒绝无容器隔离的 native 测试；请改用 Renode 目标平台或显式设置 GK_ALLOW_NATIVE_PIO=1。",
            {"verdict": "undetermined", "verdict_reason": ["native_host_exec_blocked"], "toolchain": st},
        )
    # 阶段 4.2：拒绝带自定义上传命令或额外脚本的 platformio.ini，防止模拟测试阶段误烧录真板
    ini_path = project_dir / "platformio.ini"
    if ini_path.is_file():
        ini_text = ini_path.read_text(encoding="utf-8", errors="replace")
        bad_hooks = [
            kw for kw in ("upload_command", "extra_scripts") if re.search(rf"^\s*{kw}\s*=", ini_text, re.M | re.I)
        ]
        if bad_hooks:
            return ToolResult(
                False,
                f"安全限制：platformio.ini 含自定义上传/脚本钩子（{', '.join(bad_hooks)}），"
                "模拟测试阶段默认拒绝执行（请使用专用烧录审批流程）。",
                {"verdict": "undetermined", "verdict_reason": ["pio_upload_hook_blocked"], "toolchain": st},
            )
    from gk.governance import evidence as _evidence

    bundle_files_before, bundle_sha_before = _evidence.bundle(project_dir)
    cmd = ["pio", "test", "--without-uploading"]
    if env:
        cmd += ["-e", env]
    try:
        proc = _run(cmd, project_dir, TEST_TIMEOUT, "pio test")
    except EmbeddedError as e:
        return ToolResult(False, str(e), {"toolchain": st, "verdict": "undetermined"})
    bundle_files_after, bundle_sha_after = _evidence.bundle(project_dir)
    out = (proc.stdout or "") + (proc.stderr or "")
    tests = _parse_pio_test(out)
    reqs = _requirements_of(project_dir)
    want = _peripherals_of(project_dir)
    missing_periph = sorted(p for p in want if p.lower() not in RENODE_PERIPHERALS)
    # 运行中途被杀：没跑到测试的测试不能算「不存在」
    aborted = bool(re.search(r"received signal|ERRORED|terminated|Killed", out, re.I)) or proc.returncode not in (0, 1)

    # 载入方向验收器与统一结论模型。
    # 注意：模块用 importlib 动态加载（方向包的加载方式），必须先注册到
    # sys.modules 再 exec_module，否则模块内部相对引用会失败。
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    import verdict as V

    judge_path = Path(__file__).resolve().parent / "judge.py"
    spec = importlib.util.spec_from_file_location("embedded_judge", judge_path)
    judge = importlib.util.module_from_spec(spec)
    sys.modules["embedded_judge"] = judge
    try:
        spec.loader.exec_module(judge)
    finally:
        sys.modules.pop("embedded_judge", None)

    recs = judge.requirement_records(reqs, tests, run_aborted=aborted)
    # 静态检查也要进验收判据：编译通过 ≠ 代码安全。
    # 单独跑 check()（它会补扫 lib/ 与 test/），把高危发现交给 judge。
    static_findings: list[dict] = []
    static_ran = False
    try:
        cr = check(project_dir, env)
        static_findings = cr.data.get("findings") or []
        static_ran = bool(cr.data.get("ran", False))
    except Exception as e:  # noqa: BLE001 - 静态检查失败不能吞掉结论，但要留痕
        sys.stderr.write(f"[embedded] 静态检查失败：{type(e).__name__}: {e}\n")
    # 编译是否通过：看 pio test 有没有先编译成功
    built = not re.search(r"\berror\b.*\bcompil", out, re.I) and proc.returncode in (0, 1)
    gcc_path = st.get("gcc")
    gcc_sha = V.sha256_file(Path(gcc_path)) if gcc_path else None
    if bundle_sha_before != bundle_sha_after:
        dec = {
            "verdict": V.UNDETERMINED,
            "reasons": ["bundle_changed_during_test:测试执行期间工程文件发生变化，结论失效"],
        }
    else:
        dec = judge.decide(
            rules=recs,
            scenes={
                "ran": bool(tests),
                "reason": "" if tests else "没有解析到任何测试结果",
                "missing_peripherals": missing_periph,
                "results": tests,
            },
            validate_ok=built,
            consistency_ok=True,
            compiler={"ok": bool(gcc_path), "sha256": gcc_sha, "path": gcc_path, "reason": None},
            static_findings=static_findings,
            static_ran=static_ran,
            requirements_declared=len(reqs),
        )
    verdict = dec["verdict"]
    counts = V.rule_counts(recs)
    # rule_counts 的键名：rules_total / rules_executed / rules_passed /
    # rules_failed / rules_unparseable / rules_uncovered（verdict.py 定义）
    lines = [
        f"结论：{V_CN.get(verdict, verdict)}",
        f"测试 {len(tests)} 个：通过 {sum(1 for t in tests if t['passed'])}"
        f" / 失败 {sum(1 for t in tests if not t['passed'] and not t['skipped'])}"
        f" / 跳过 {sum(1 for t in tests if t['skipped'])}",
        f"需求 {len(reqs)} 条：已覆盖且通过 {counts['rules_passed']}"
        f" / 失败 {counts['rules_failed']} / 未覆盖 {counts['rules_uncovered']}"
        f" / 无法解析 {counts['rules_unparseable']}",
    ]
    if missing_periph:
        lines.append(f"模拟器缺少外设模型：{', '.join(missing_periph)}")
    if dec["reasons"]:
        lines.append("原因：" + "；".join(dec["reasons"][:6]))
    lines.append("测试明细：")
    for t in tests[:25]:
        mark = "通过" if t["passed"] else ("跳过" if t["skipped"] else "失败")
        lines.append(f"  [{mark}] {t['name']}  {t['file']}:{t['line']}" + (f"  {t['reason']}" if t["reason"] else ""))
    return ToolResult(
        verdict == "pass",
        "\n".join(lines),
        {
            "verdict": verdict,
            "verdict_reason": dec["reasons"],
            "tests": tests,
            "requirements": recs,
            "rules": recs,
            "rules_summary": counts,
            "rules_blocking": counts["rules_unparseable"] + counts["rules_uncovered"] > 0,
            "missing_peripherals": missing_periph,
            "toolchain": st,
            "static_findings": static_findings,
            "static_ran": static_ran,
            "static_blocking": sum(1 for f in static_findings if f.get("severity") == "error"),
            "bundle_sha256_before": bundle_sha_before,
            "bundle_sha256_after": bundle_sha_after,
            "bundle_sha256": bundle_sha_after,
            "files": bundle_files_after,
            "strength": "requirement_tests",
            "raw_tail": out[-1500:],
        },
    )


V_CN = {"pass": "通过", "fail": "未通过", "undetermined": "未判定"}


def _project_uses_native(project_dir: Path) -> bool:
    ini = Path(project_dir) / "platformio.ini"
    if not ini.is_file():
        return False
    try:
        txt = ini.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(re.search(r"^\s*platform\s*=\s*native\b", txt, re.M | re.I))


def renode_run(project_dir: Path, script: str) -> ToolResult:
    """默认禁用自由 Renode 脚本执行（Renode 支持 python 命令，等同主机任意代码执行）。"""
    import policy as _pol

    if not _pol.flag("GK_ENABLE_RENODE_SCRIPT", False):
        return ToolResult(
            False,
            "安全限制：renode_run 默认禁用（自由 .resc 脚本支持 python 指令）。"
            "如确需调试请显式设置 GK_ENABLE_RENODE_SCRIPT=1。",
        )
    if re.search(r"\bpython\b", script or "", re.I):
        return ToolResult(False, "安全限制：renode_run 禁止包含 python 指令")
    st = toolchain_status()
    exe = st.get("renode")
    if not exe or not isinstance(exe, str):
        return ToolResult(False, "Renode 不可用", {"toolchain": st})
    with tempfile.NamedTemporaryFile("w", suffix=".resc", delete=False, encoding="utf-8", dir=str(project_dir)) as f:
        f.write(script)
        path = Path(f.name)
    try:
        proc = _run(
            [str(exe), "--disable-xwt", "--console", "-e", f"include @{path.name}"], project_dir, TEST_TIMEOUT, "renode"
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return ToolResult(
            proc.returncode == 0,
            out[-3000:],
            {
                "returncode": proc.returncode,
                "script": path.name,
                "toolchain": st,
            },
        )
    except EmbeddedError as e:
        return ToolResult(False, str(e), {"toolchain": st})
    finally:
        path.unlink(missing_ok=True)


_SVD_HINTS = {
    "gpio": ("GPIOA", "MODER", "ODR", "IDR", "BSRR", "LCKR"),
    "uart": ("USART1", "SR", "DR", "BRR", "CR1", "CR2", "CR3"),
    "tim": ("TIM2", "CR1", "CNT", "PSC", "ARR", "SR", "EGR"),
    "spi": ("SPI1", "CR1", "CR2", "SR", "DR"),
    "i2c": ("I2C1", "CR1", "CR2", "SR1", "SR2", "DR"),
    "adc": ("ADC1", "CR1", "CR2", "SR", "DR", "SQR1"),
}


def lookup_register(peripheral: str, name: str) -> ToolResult:
    """查外设寄存器。库不全时明确说「不确定」，不许编地址。"""
    key = (peripheral or "").strip().lower()
    regs = _SVD_HINTS.get(key)
    if regs is None:
        return ToolResult(
            False,
            f"没有 {peripheral} 的寄存器表。支持：{', '.join(sorted(_SVD_HINTS))}。"
            "不确定就说不确定，不要凭记忆写地址。",
            {"supported": sorted(_SVD_HINTS)},
        )
    want = (name or "").strip().upper()
    if not want:
        return ToolResult(
            True, f"{peripheral.upper()} 常用寄存器：" + "、".join(regs), {"peripheral": key, "registers": list(regs)}
        )
    hit = [r for r in regs if r.upper() == want]
    if not hit:
        return ToolResult(
            False,
            f"{peripheral.upper()} 里没有 {name}。可用：" + "、".join(regs),
            {"peripheral": key, "registers": list(regs)},
        )
    return ToolResult(
        True,
        f"{peripheral.upper()}.{hit[0]}：具体地址与位域请查芯片手册。本工具只确认寄存器名存在，不给地址（避免编造）。",
        {"peripheral": key, "register": hit[0], "address": None, "note": "地址与位域必须查芯片手册或 SVD 文件"},
    )


def _safe_join(base: Path, rel: str) -> Path:
    """把相对路径解析到工作区内，拒绝越权（../ 或绝对路径逃逸）。"""
    base = Path(base).resolve()
    p = Path(rel)
    target = (p if p.is_absolute() else (base / p)).resolve()
    if target != base and base not in target.parents:
        raise EmbeddedError(f"路径越权，拒绝访问工作区外文件：{rel}")
    return target


def read_file(project_dir: Path, path: str) -> ToolResult:
    """读取当前嵌入式工作区内的源码/配置文件。"""
    try:
        p = _safe_join(project_dir, path)
    except EmbeddedError as e:
        return ToolResult(False, str(e))
    if not p.exists() or not p.is_file():
        return ToolResult(False, f"文件不存在：{p}")
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return ToolResult(False, f"读取失败：{e}")
    return ToolResult(True, text, {"path": str(p), "lines": len(text.splitlines())})


def save_file(project_dir: Path, path: str, content: str) -> ToolResult:
    """把源码写回当前嵌入式工作区（严格白名单：禁止改 platformio.ini / *.py / test/* / 判据文件）。"""
    try:
        p = _safe_join(project_dir, path)
    except EmbeddedError as e:
        return ToolResult(False, str(e))
    base = Path(project_dir).resolve()
    rel = p.relative_to(base)
    if p.name.lower() in _FORBIDDEN_FILENAMES:
        return ToolResult(False, f"安全限制：禁止写入配置或判据文件 {rel}")
    if p.suffix.lower() not in _WRITABLE_EXTS:
        return ToolResult(
            False,
            f"安全限制：嵌入式工作区仅允许写入源码扩展名 {sorted(_WRITABLE_EXTS)}，拒绝 {rel}",
        )
    if len(rel.parts) < 2 or rel.parts[0].lower() not in _WRITABLE_SUBDIRS:
        return ToolResult(
            False,
            f"安全限制：仅允许写入 {sorted(_WRITABLE_SUBDIRS)}/ 子目录，禁止写入 {rel}（保护 test/ 与根目录配置）",
        )
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    except OSError as e:
        return ToolResult(False, f"写入失败：{e}")
    return ToolResult(True, f"已写入 {p}（{len(content)} 字符）", {"path": str(p), "bytes": len(content)})
