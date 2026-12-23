"""PLC agent 的工具集。

设计原则（这些会写进答辩材料）：
1. 语义级工具，不是 bash。agent 拿不到任意命令执行权。
2. 每个工具都返回「可定位」的信息：文件/行/列/周期号。
3. 刻意不支持的危险操作，在 TOOL_ALLOWLIST 之外直接拒绝。
4. 所有工具同步实现，由 agent loop 用 asyncio.to_thread 包起来 ——
   因为 plc.exe 是阻塞子进程，硬 async 化只会自找麻烦。
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# 这些操作永远不会出现在工具表里。答辩时的设计声明。
FORBIDDEN = frozenset(
    {
        "write_plc",  # 直接写真实 PLC
        "force_device",  # 强制设备点位
        "mouse_click",  # 模拟鼠标
        "keyboard_input",  # 模拟键盘
        "delete_file",  # 删文件
        "shell",  # 任意命令
    }
)

# 仿真周期数上限：和手操台回放同一个口径，防止模型一句 cycles=10**9 把机器跑死。
MAX_SIM_CYCLES = 5000


class SpecError(RuntimeError):
    """点表 spec.json 存在但读不出来。

    独立判定（不看模型自己写的 expect）是核心判据，点表读失败必须报错，
    不能像以前那样 except 掉当没发生。
    """


@dataclass
class ToolResult:
    ok: bool
    content: str  # 给模型看的
    data: dict = field(default_factory=dict)  # 给 UI / 断言看的

    def as_message(self, call_id: str, name: str) -> dict:
        return {
            "role": "tool",
            "tool_call_id": call_id,
            "name": name,
            "content": self.content,
        }


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema
    fn: Callable[..., ToolResult]

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolBox:
    """工具注册表 + 工作区守卫。"""

    def __init__(self, project_dir: Path, plc_exe: Path | None = None):
        self.project_dir = Path(project_dir).resolve()
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.plc_exe = Path(plc_exe) if plc_exe else self._find_plc()
        self.tools: dict[str, Tool] = {}
        self.audit: list[dict] = []
        self.current_source: str = ""
        self.current_name: str = "program.st"
        # 最近一次 simulate_st 的三态结论（pass / fail / undetermined / None）
        self.last_sim_verdict: str | None = None
        self.last_sim_source_sha256: str | None = None
        self._sim_lock = threading.Lock()
        self._snapshots: list[tuple[str, str]] = []
        self._audit_dumped = 0

    # ---------------------------------------------------------- guardrails ---
    def _find_plc(self) -> Path:
        """找编译器：环境变量 PLC_EXE > bin/<平台名> > 当前目录的 bin/。

        Windows 用 bin/plc.exe，Linux 用 bin/plc —— 不能写死一个名字。
        """
        import compiler_probe

        p = compiler_probe.find_compiler(Path(__file__).parent)
        if p.exists():
            return p.resolve()
        raise FileNotFoundError(
            f"找不到编译器（{compiler_probe.compiler_name()}）：试过 {p}。"
            "请把 RuSTy 放进 bin/，或用环境变量 PLC_EXE 指定路径。"
        )

    def _safe_path(self, rel: str) -> Path:
        """把相对路径限制在项目目录内。这是治理层的第一道闸。"""
        p = (self.project_dir / rel).resolve()
        if not p.is_relative_to(self.project_dir):
            raise PermissionError(f"路径越界，拒绝访问项目目录外: {rel}")
        return p

    def resolve_spec(self) -> tuple[dict | None, str]:
        """取用于独立判定的点表，返回 (spec, 来源)。

        来源三选一：
          spec.json  项目自带点表（projects/<id>/spec.json）
          inferred   没有 spec.json，但项目在 projects/ 下且有 main.st → 注册表按代码推断的草案
          none       工具根目录不是某个具体项目（例如直接指向 projects/），没有点表可用
        spec.json 存在但解析失败 → 抛 SpecError，由调用方明确报出来。
        """
        p = self.project_dir / "spec.json"
        if p.exists():
            try:
                spec = json.loads(p.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                raise SpecError(f"{p.name} 解析失败：{e}") from e
            if not isinstance(spec, dict):
                raise SpecError(f"{p.name} 顶层不是 JSON 对象")
            return spec, "spec.json"
        try:
            import registry
        except ImportError:  # pragma: no cover - 单文件分发时没有注册表
            return None, "none"
        try:
            if self.project_dir.parent == registry.PROJECTS_DIR.resolve() and (self.project_dir / "main.st").exists():
                return registry.load_spec(self.project_dir.name), "inferred"
        except (FileNotFoundError, ValueError):
            return None, "none"
        return None, "none"

    def dump_audit(self, path: Path) -> int:
        """把还没落盘的审计记录追加成 jsonl，返回本次写入条数。

        审计以前只在内存里，run.bat 却提示 projects\\audit.jsonl —— 现在真的写文件。
        """
        rows = self.audit[self._audit_dumped :]
        if not rows:
            return 0
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **row}, ensure_ascii=False) + "\n")
        self._audit_dumped = len(self.audit)
        return len(rows)

    def _log(self, tool: str, args: dict, ok: bool, note: str = "") -> None:
        self.audit.append({"tool": tool, "args": args, "ok": ok, "note": note})

    # ------------------------------------------------------------ register ---
    def register(self, tool: Tool) -> bool:
        import policy as _pol

        raw = (tool.name or "").strip().lower()
        tail = raw.split("__", 2)[-1] if raw.startswith("mcp__") else raw
        blocked = raw in FORBIDDEN or tail in FORBIDDEN or _pol.is_forbidden_tool(raw)
        if blocked:
            if raw.startswith("mcp__"):
                # 单个外部 MCP 工具命中黑名单时仅跳过并记录审计，不拖垮整个工具箱
                self._log(tool.name, {}, False, "skipped_forbidden_mcp_tool")
                return False
            raise ValueError(f"禁止注册危险工具: {tool.name}")
        self.tools[tool.name] = tool
        return True

    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def call(self, name: str, args: dict) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(False, f"未知工具 {name!r}，可用: {list(self.tools)}")
        try:
            result = tool.fn(**args)
        except TypeError as e:
            result = ToolResult(False, f"参数错误: {e}")
        except PermissionError as e:
            self._log(name, args, False, str(e))
            return ToolResult(False, f"被治理层拒绝: {e}")
        except Exception as e:  # noqa: BLE001
            result = ToolResult(False, f"{type(e).__name__}: {e}")
        self._log(name, args, result.ok)
        return result


# ============================================================== tools impl ==
def build_toolbox(project_dir: Path, run_plc_module, plc_exe: Path | None = None) -> ToolBox:
    """run_plc_module 是 run_plc.py，用于复用校验/JIT 逻辑。

    plc_exe 可显式指定（测试里用一个假路径，就能在没有编译器的机器上测治理层）。
    """
    box = ToolBox(project_dir, plc_exe=plc_exe)

    def _ensure_compiler() -> str | None:
        import compiler_probe

        st = compiler_probe.compiler_status(box.plc_exe)
        if not st.get("ok"):
            return f"编译器不可用（{st.get('reason')}）：{st.get('path')}"
        return None

    # ------------------------------------------------------- validate_st ---
    def _clean(source: str) -> str:
        """剥掉 BOM 和常见不可见前缀，避免 RuSTy 把第一个 POU 吞掉。"""
        return source.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")

    def validate_st(source: str) -> ToolResult:
        """语法 + 类型校验。不需要 linker，秒级返回。"""
        err = _ensure_compiler()
        if err:
            return ToolResult(False, err, {"errors": [{"code": "COMPILER", "message": err}]})
        source = _clean(source)
        box.current_source = source
        tmp = Path(tempfile.mkdtemp(prefix="plc-val-"))
        try:
            f = tmp / "check.st"
            f.write_text(source, encoding="utf-8")
            diag = run_plc_module.check_st(f, box.plc_exe)
            if diag.ok:
                return ToolResult(True, "OK：语法与类型检查全部通过。", {"errors": []})

            errors = []
            for line in diag.raw.splitlines():
                line = line.strip()
                if "error[" not in line and ": error" not in line:
                    continue
                # 形如 `\\?\E:\...\check.st:6:12:{6:12-6:17}: error[E007]: msg`
                # 注意：Windows 路径本身含冒号，所以必须从右往左定位
                code = ""
                if "error[" in line:
                    pre, _, tail = line.partition("error[")
                    code, _, after = tail.partition("]")
                    msg = after.lstrip(": ").strip()
                    line = pre + msg
                else:
                    msg = line
                loc: dict = {}
                if code:
                    # `{6:12-6:17}` 是最可靠的坐标，优先用它
                    m = re.search(r"\{(\d+):(\d+)-", line)
                    if m:
                        loc = {"line": int(m.group(1)), "col": int(m.group(2))}
                errors.append({"code": code, **loc, "message": msg})

            summary = "\n".join(
                f"- {e.get('line', '?')}:{e.get('col', '?')} [{e['code']}] {e['message']}" for e in errors[:12]
            )
            return ToolResult(
                False,
                f"校验失败，共 {len(errors)} 个错误：\n{summary}",
                {"errors": errors},
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    box.register(
        Tool(
            name="validate_st",
            description=(
                "校验 IEC 61131-3 结构化文本（ST）代码的语法与类型。"
                "失败时返回带行列号的错误码。改完代码必须调用本工具确认。"
            ),
            parameters={
                "type": "object",
                "properties": {"source": {"type": "string", "description": "完整的 ST 源码"}},
                "required": ["source"],
            },
            fn=validate_st,
        )
    )

    # ------------------------------------------------------ explain_error ---
    def explain_error(code: str) -> ToolResult:
        """RuSTy 自带的错误码解释，白捡的知识库。"""
        err = _ensure_compiler()
        if err:
            return ToolResult(False, err)
        import runtime as _rt

        res = _rt.exec_cmd([str(box.plc_exe), "explain", code], timeout=30.0, env=_rt.minimal_env())
        if res.timed_out:
            return ToolResult(False, f"plc.exe explain {code} 超过 30s 未返回，已终止")
        out = (res.stdout or "") + (res.stderr or "")
        return ToolResult(res.returncode == 0, out.strip() or f"没有 {code} 的解释")

    box.register(
        Tool(
            name="explain_error",
            description="解释 RuSTy 编译器的一个错误码（如 E007、E052）的含义和常见原因。",
            parameters={
                "type": "object",
                "properties": {"code": {"type": "string", "description": "错误码，如 E007"}},
                "required": ["code"],
            },
            fn=explain_error,
        )
    )

    # ------------------------------------------------------- simulate_st ---
    def simulate_st(
        source: str,
        cycles: int = 20,
        inputs: dict | None = None,
        expect: dict | None = None,
    ) -> ToolResult:
        """跑真实扫描周期。底层：plc.exe --ir -> llvmlite JIT -> 循环调用 Main()。

        inputs: {"cycle_number": {"VAR": value}} —— 在指定周期前写入输入
        expect: {"cycle_number": {"VAR": value}} —— 在指定周期后断言
        """
        source = _clean(source)
        box.current_source = source
        with box._sim_lock:
            box.last_sim_verdict = None
            box.last_sim_source_sha256 = None
        try:
            cycles = int(cycles)
        except (TypeError, ValueError):
            return ToolResult(False, f"cycles 必须是整数，收到 {cycles!r}", {"violations": []})
        if not 1 <= cycles <= MAX_SIM_CYCLES:
            return ToolResult(False, f"cycles 必须在 1–{MAX_SIM_CYCLES} 之间，收到 {cycles}", {"violations": []})
        err = _ensure_compiler()
        if err:
            return ToolResult(False, err, {"violations": [], "independent": {"ran": False, "error": err}})
        tmp = Path(tempfile.mkdtemp(prefix="plc-sim-"))
        try:
            st = tmp / "sim.st"
            st.write_text(source, encoding="utf-8")

            diag = run_plc_module.check_st(st, box.plc_exe)
            if not diag.ok:
                return ToolResult(False, "校验未通过，先修语法再仿真：\n" + diag.raw[:2000])

            # 子进程隔离：MCJIT 跨实例会复用可执行内存页，必须隔进程序跑。
            result = run_plc_module.simulate_in_subprocess(st, cycles, inputs or {}, box.plc_exe)
            if "error" in result:
                return ToolResult(False, f"仿真失败: {result['error']}")

            pou = result["pou"]
            trace = result["trace"]

            # 断言
            violations = []
            if expect:
                by_cycle = {t["cycle"]: t["state"] for t in trace}
                for cyc, wanted in expect.items():
                    cur = by_cycle.get(int(cyc))
                    if cur is None:
                        violations.append({"cycle": cyc, "error": "该周期不存在"})
                        continue
                    for var, want in wanted.items():
                        got = _lookup(cur, var)
                        if got != want:
                            violations.append({"cycle": int(cyc), "var": var, "expected": want, "actual": got})

            # 独立判据（阶段 C）：不看 agent 自己写的 expect，按点表里的联锁规则和安全规则扫全程。
            # 点表读不出来必须报错，不能静默跳过 —— 否则「不看模型自己说」这条规则就不成立。
            try:
                spec, spec_src = box.resolve_spec()
            except SpecError as e:
                return ToolResult(
                    False,
                    f"点表不可用，独立判定无法执行：{e}",
                    {"violations": [], "independent": {"ran": False, "error": str(e)}},
                )
            import points as _points
            import verdict as _verdict

            independent: dict = {"ran": False, "source": spec_src}
            rule_recs: list[dict] = []
            if spec is None:
                independent["note"] = "工具根目录没有绑定具体项目（没有 spec.json），独立联锁/安全判定未执行"
                independent.update(_verdict.rule_counts([]))
            else:
                try:
                    rule_recs = _points.rule_records(trace, spec)
                    il_events = _points.interlock_events(trace, spec)
                    sf_events = _points.safety_events(trace, spec)
                except Exception as e:  # noqa: BLE001 - 规则写坏了要报出来，不能当通过
                    return ToolResult(
                        False,
                        f"独立判定执行失败：{type(e).__name__}: {e}",
                        {"violations": [], "independent": {"ran": False, "source": spec_src, "error": str(e)}},
                    )
                for e in il_events:
                    if e["severity"] == "violation" and e["fails"]:
                        f = e["fails"][0]
                        violations.append(
                            {
                                "cycle": e["cycle"],
                                "kind": "interlock",
                                "name": e["name"],
                                "var": f["tag"],
                                "expected": f["expected"],
                                "actual": f["actual"],
                            }
                        )
                for s in sf_events:
                    if s.get("severity") == "violation":
                        if s.get("error"):  # 规则里的变量不在轨迹里：这条规则永远触发不到，算违约报出来
                            violations.append(
                                {
                                    "cycle": s["cycle"],
                                    "kind": "safety_rule",
                                    "name": s.get("name") or "安全规则",
                                    "var": "",
                                    "expected": "规则可执行",
                                    "actual": s["error"],
                                }
                            )
                        else:
                            violations.append(
                                {
                                    "cycle": s["cycle"],
                                    "kind": "safety",
                                    "name": s["name"],
                                    "var": "/".join((s.get("actual") or {}).keys()),
                                    "expected": "不允许出现",
                                    "actual": "、".join(f"{k}={v}" for k, v in (s.get("actual") or {}).items()),
                                }
                            )
                # ran 只表示「判定器被调用过」，绝不再作为「验证成立」的充分条件
                independent.update({"ran": True})
                independent.update(_verdict.rule_counts(rule_recs))
                independent["rules_line"] = _verdict.rules_line(rule_recs)
                independent["blocking"] = _verdict.has_blocking_rule_state(rule_recs)
                independent["rules"] = rule_recs

            ok = not violations
            # 压缩 trace：只保留状态变化的周期 + 关键帧
            compact = _compress_trace(trace)
            counts = _verdict.rule_counts(rule_recs)
            blocking = _verdict.has_blocking_rule_state(rule_recs)
            # 结论三态：有 unparseable/uncovered 绝不返回「仿真通过」
            if not independent["ran"]:
                sim_verdict = _verdict.UNDETERMINED
            elif violations:
                sim_verdict = _verdict.FAIL
            elif blocking:
                sim_verdict = _verdict.UNDETERMINED
            else:
                sim_verdict = _verdict.PASS
            independent["verdict"] = sim_verdict
            independent["verdict_cn"] = _verdict.VERDICT_CN[sim_verdict]
            with box._sim_lock:
                box.last_sim_verdict = sim_verdict
                box.last_sim_source_sha256 = _verdict.sha256_text(source)
            ind_line = (
                _verdict.rules_line(rule_recs)
                if independent["ran"]
                else "独立判定：未执行（"
                + str(independent.get("note") or independent.get("error") or "没有点表")
                + "）"
            )

            if ok and not blocking:
                msg = f"仿真通过：{cycles} 个扫描周期，无违约。\n{ind_line}\n关键轨迹：\n{_fmt_trace(compact)}"
            elif ok and blocking:
                msg = (
                    f"未判定：{cycles} 个扫描周期没有抓到违约，但规则没有被完整执行，禁止当成通过。\n"
                    f"{ind_line}\n"
                    f"要把规则打到，需要在 inputs 里注入触发信号（含持续时间），或改用场景用例。\n"
                    f"关键轨迹：\n{_fmt_trace(compact)}"
                )
            else:
                msg = (
                    f"仿真失败：{len(violations)} 处违约。\n"
                    + "\n".join(
                        f"- 周期 {v['cycle']} {('联锁「' + v['name'] + '」') if v.get('kind') == 'interlock' else ('安全规则「' + v['name'] + '」') if v.get('kind') in ('safety', 'safety_rule') else ''}变量 {v.get('var')} 期望 {v.get('expected')} 实际 {v.get('actual')}"
                        for v in violations[:10]
                    )
                    + f"\n{ind_line}\n关键轨迹：\n{_fmt_trace(compact)}"
                )
            return ToolResult(
                ok and not blocking,
                msg,
                {
                    "trace": compact,
                    "violations": violations,
                    "pou": pou,
                    "cycles": cycles,
                    "independent": independent,
                    "verdict": sim_verdict,
                    "rules": rule_recs,
                    "rules_summary": counts,
                    "rules_blocking": blocking,
                },
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    box.register(
        Tool(
            name="simulate_st",
            description=(
                "按 IEC 扫描周期真实运行 ST 程序（编译成机器码后逐周期执行），"
                "返回变量轨迹与断言结果。用于验证逻辑是否正确。"
                "如果不给 expect，则只返回轨迹供你观察。"
                "返回里有规则四态：有 unparseable（规则无法解析）或 uncovered（触发条件从未成立）时，"
                "结论是「未判定」，绝不等于通过 —— 要拿到通过，必须在 inputs 里注入让每条规则触发条件成立的激励。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "完整的 ST 源码"},
                    "cycles": {"type": "integer", "description": f"扫描周期数，1–{MAX_SIM_CYCLES}，默认 20"},
                    "inputs": {
                        "type": "object",
                        "description": '按周期注入输入，如 {"2": {"Start": 1}} 表示第 2 周期前把 Start 置 1',
                    },
                    "expect": {
                        "type": "object",
                        "description": '按周期断言输出，如 {"5": {"Motor": 1}} 表示第 5 周期后 Motor 应为 1',
                    },
                },
                "required": ["source"],
            },
            fn=simulate_st,
        )
    )

    # --------------------------------------------------------- save_file ---
    def save_file(name: str = "agent.st", source: str = "") -> ToolResult:
        """agent 的成果只能落到当前项目的 agent.st（候选版），不直接覆盖 main.st。

        界面上由人决定「接受」（agent.st → main.st，留 .bak）或「回滚」（删 agent.st）。
        name 参数保留兼容但被忽略：一个项目只有一份候选代码。
        保存候选版不等于验收通过：未判定也可以存，但必须明说「候选未验收」。
        """
        p = box.project_dir / "agent.st"
        if p.exists() and p.read_text(encoding="utf-8") != source:
            (box.project_dir / "agent.prev.st.bak").write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
        p.write_text(source, encoding="utf-8")
        box.current_name = "agent.st"
        box.current_source = source
        import verdict as _verdict

        src_sha = _verdict.sha256_text(source)
        with box._sim_lock:
            last_sha = box.last_sim_source_sha256
            last_verdict = box.last_sim_verdict
        matched_sim = last_sha == src_sha
        last = last_verdict if matched_sim else None
        if not matched_sim:
            tail = "当前保存的源码与最近一次 simulate_st 仿真的源码不一致（未验证），不要向用户宣称已完成或已验证。"
        elif last == "pass":
            tail = "最近一次 simulate_st 结论为「通过」（源码哈希匹配），但最终验收仍以界面上的验收包为准。"
        elif last == "fail":
            tail = "最近一次 simulate_st 结论为「未通过」，这是候选未验收，不要向用户宣称已完成。"
        else:
            tail = "最近一次 simulate_st 结论为「未判定」，这是候选未验收，不要向用户宣称已完成或已验证。"
        return ToolResult(
            True,
            f"已保存到 {p.name}（{len(source)} 字符）。这是候选版，界面点「接受修改」才会替换 main.st。{tail}",
            {
                "path": str(p),
                "candidate": True,
                "last_sim_verdict": last,
                "sim_source_matched": matched_sim,
                "accepted_verified": bool(matched_sim and last == "pass"),
            },
        )

    box.register(
        Tool(
            name="save_file",
            description="把 ST 源码保存为当前项目的候选版 agent.st（界面接受后才替换 main.st）。只需传 source。",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "可省略，固定保存为 agent.st"},
                    "source": {"type": "string", "description": "完整源码"},
                },
                "required": ["source"],
            },
            fn=save_file,
        )
    )

    # --------------------------------------------------------- read_file ---
    def read_file(name: str) -> ToolResult:
        p = box._safe_path(name)
        if not p.exists():
            return ToolResult(False, f"文件不存在: {name}")
        text = p.read_text(encoding="utf-8-sig")
        return ToolResult(True, text, {"path": str(p)})

    box.register(
        Tool(
            name="read_file",
            description="读取当前项目目录下的文件，如 main.st（当前工程版）或 agent.st（候选版）。",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string", "description": "文件名"}},
                "required": ["name"],
            },
            fn=read_file,
        )
    )

    # ------------------------------------------------------ lookup_docs ---
    def lookup_docs(topic: str) -> ToolResult:
        docs = _DOCS
        key = topic.strip().lower()
        for k, v in docs.items():
            if key in k or k in key:
                return ToolResult(True, v, {"topic": k})
        return ToolResult(
            True,
            "可查的主题：" + "、".join(docs) + "\n\n" + _DOCS["syntax"],
            {"topics": list(docs)},
        )

    box.register(
        Tool(
            name="lookup_docs",
            description="查 IEC 61131-3 ST 语法速查（syntax / timer / counter / grammar）。",
            parameters={
                "type": "object",
                "properties": {"topic": {"type": "string", "description": "主题关键词"}},
                "required": ["topic"],
            },
            fn=lookup_docs,
        )
    )

    return box


# ------------------------------------------------------------------ helper ---
def _compact(state: dict) -> dict:
    out = {}
    for k, v in state.items():
        if isinstance(v, dict):
            out[k] = {kk: vv for kk, vv in v.items() if not kk.startswith("__")}
        else:
            out[k] = v
    return out


def _lookup(state: dict, dotted: str) -> Any:
    cur: Any = state
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _compress_trace(trace: list[dict]) -> list[dict]:
    """只保留状态发生变化的周期，避免把 200 周期全塞进 context。"""
    if not trace:
        return []
    kept = [trace[0]]
    for item in trace[1:]:
        if item["state"] != kept[-1]["state"]:
            kept.append(item)
    # 保证最后一个周期存在
    if kept[-1]["cycle"] != trace[-1]["cycle"]:
        kept.append(trace[-1])
    return kept


def _fmt_trace(trace: list[dict]) -> str:
    lines = []
    for t in trace[:20]:
        flat = []
        for k, v in t["state"].items():
            if isinstance(v, dict):
                inner = ",".join(f"{kk}={vv}" for kk, vv in v.items() if kk in ("Q", "ET", "CV"))
                flat.append(f"{k}{{{inner}}}" if inner else "")
            else:
                flat.append(f"{k}={v}")
        lines.append(f"  c{t['cycle']}: " + " ".join(x for x in flat if x))
    if len(trace) > 20:
        lines.append(f"  ... 共 {len(trace)} 个变化点")
    return "\n".join(lines)


# -------------------------------------------------------------- ST 速查表 ---
_DOCS = {
    "syntax": """IEC 61131-3 ST 基本语法

PROGRAM Main
VAR
    Start : BOOL;      (* 输入 *)
    Motor : BOOL;      (* 输出 *)
    n     : INT;
END_VAR
    Motor := Start AND NOT Stop;   (* := 是赋值，= 是比较 *)
    IF Start THEN
        n := n + 1;
    ELSIF n > 10 THEN
        n := 0;
    ELSE
        n := n;
    END_IF;
END_PROGRAM

注意：
- 赋值用 :=，比较用 =
- 每条语句以分号结尾
- END_IF / END_FOR / END_WHILE 必须有分号
- 布尔运算：AND OR NOT XOR
""",
    "timer": """TON（延时导通）—— RuSTy 自带标准库缺失时，用 ST 自己实现：

FUNCTION_BLOCK TON
VAR_INPUT
    IN : BOOL;
    PT : TIME;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    ET : TIME;
END_VAR
VAR
    running : BOOL;
END_VAR
    IF NOT IN THEN
        running := FALSE; Q := FALSE; ET := T#0s;
    ELSE
        running := TRUE;
        IF ET < PT THEN
            ET := ET + T#10ms;
        ELSE
            Q := TRUE;
        END_IF;
    END_IF;
END_FUNCTION_BLOCK

调用：T1(IN := Start, PT := T#3s);  然后读 T1.Q / T1.ET
注意：ET 的推进量取决于你的扫描周期设定。
""",
    "counter": """CTU（加计数）：

FUNCTION_BLOCK CTU
VAR_INPUT
    CU : BOOL;
    RESET : BOOL;
    PV : INT;
END_VAR
VAR_OUTPUT
    Q : BOOL;
    CV : INT;
END_VAR
VAR
    last : BOOL;
END_VAR
    IF RESET THEN
        CV := 0; Q := FALSE;
    ELSIF CU AND NOT last THEN
        CV := CV + 1;
        IF CV >= PV THEN Q := TRUE; END_IF;
    END_IF;
    last := CU;
END_FUNCTION_BLOCK
""",
    "grammar": """支持的语句：
- 赋值：x := expr;
- IF ... THEN ... ELSIF ... ELSE ... END_IF;
- CASE n OF 1: ...; 2: ...; ELSE ...; END_CASE;
- FOR i := 1 TO 10 BY 1 DO ... END_FOR;
- WHILE cond DO ... END_WHILE;
- REPEAT ... UNTIL cond END_REPEAT;

数据类型：BOOL INT DINT REAL TIME
字面量：T#3s  T#500ms  T#1m30s  16#FF  1.5

不支持（会报错）：
- 数组 / 结构体 / 指针
- STRING
- 自定义 FB 继承
""",
}
