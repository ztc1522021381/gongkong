"""agent 运行与离线自检：把每个事件塞进队列，由 server.py 以 SSE 推给界面。

结论口径（写死，与 tools.py / history.py / 界面共用 verdict.py）：
  规则级四态  executed_pass / executed_fail / unparseable / uncovered
  整次三态    pass / fail / undetermined

  sim_ok 已废弃为「通过」别名：现在只有 verdict == pass 才算通过。
  independent.ran 只表示「判定器被调用过」，绝不驱动结论。

验收包：每次运行结束落盘 out/runs/<run_id>/acceptance.json，
「接受候选版」之前界面必须展示它。

超过 AGENT_TIMEOUT：取消本次运行，把该项目最近一次"完整跑完"的历史当录播回放。
录播不是本次结论：verdict 一律 undetermined，界面显示「录播 · 本次未验证」，统计也不进通过率。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import sys
import threading
import time
from pathlib import Path

import agent as agent_mod
import compiler_probe
import llm
import mcp_client
import points
import registry
import replay
import run_plc
import selftest
import specgen
import trend as signal_mod
import verdict as V
from tools import Tool, ToolResult, build_toolbox

from . import state
from .common import jsonable, task_meta
from .history import AUDIT, append_history
from .state import LOOP

ROOT = Path(__file__).resolve().parent.parent
AGENT_TIMEOUT = 240  # 秒：超过就切录播，别让全场等

_NO_PROMPT = "按当前项目的点表（I/O 点表页可见）写一份完整的 ST 程序，用 validate_st / simulate_st 验证后保存。"
_EMB_NO_PROMPT = (
    "请根据当前已配置的嵌入式工具链（模拟器或外部 STM32 MCP / Keil5 / Cube 工具链）完成开发、编译或在线调试。"
)


def _audit_plugin_lock_drift(ctx, plugin_id: str, reason: str) -> None:
    """记录插件未锁定或 schema 哈希漂移审计事件（P-1 fail-closed）。"""
    try:
        from . import identity as _I

        eff_ctx = ctx or _I.anonymous_context("local")
        _I.audit(eff_ctx, "plugin_lock_drift", plugin_id, reason[:500])
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[web] 记录 plugin_lock_drift 审计失败：{e}\n")


def _collect_mcp_configs(
    direction_id: str | None,
    tenant_id: str | None = None,
    target_id: str | None = None,
    *,
    ctx=None,
    drift_notes: list[str] | None = None,
    audit_drift: bool = True,
) -> list[mcp_client.McpServerConfig]:
    did = (direction_id or "plc").strip() or "plc"
    bridge = mcp_client.load_bridge_config(ROOT, tenant_id=tenant_id)
    import plugins as _plugins

    plugin_ids = _plugins.plugin_mcp_ids(ROOT, tenant_id=tenant_id)
    cfgs: list[mcp_client.McpServerConfig] = []
    for c in _plugins.effective_mcp_configs(ROOT, tenant_id=tenant_id):
        if not c.matches_target(did, target_id):
            continue
        if c.id in plugin_ids:
            ok_lock, lock_reason = _plugins.verify_lock(ROOT, c.id, None, tenant_id=tenant_id)
            if not ok_lock:
                msg = f"undetermined: 插件 {c.id} 锁校验未通过，拒绝挂载（{lock_reason}）"
                sys.stderr.write(f"[web] {msg}\n")
                if audit_drift:
                    _audit_plugin_lock_drift(ctx, c.id, lock_reason)
                if drift_notes is not None:
                    drift_notes.append(msg)
                continue
        mc = mcp_client.inject_comsol_env(c, bridge, fallback_root=ROOT)
        try:
            mcp_client.validate_mcp_command(mc, root=ROOT)
        except (PermissionError, ValueError) as e:
            sys.stderr.write(f"[web] 跳过未通过白名单校验的 MCP 服务 {mc.id}: {e}\n")
            continue
        cfgs.append(mc)
    try:
        import directions as _D

        d = _D.get(did)
        seen = {c.id for c in cfgs}
        for raw in d.manifest.get("mcp_servers") or []:
            if not isinstance(raw, dict):
                continue
            mc = mcp_client.McpServerConfig.from_dict({"direction": did, **raw})
            if mc.matches_target(did, target_id) and mc.id not in seen:
                mc = mcp_client.inject_comsol_env(mc, bridge, fallback_root=ROOT)
                try:
                    mcp_client.validate_mcp_command(mc, root=ROOT)
                except (PermissionError, ValueError) as e:
                    sys.stderr.write(f"[web] 跳过未通过白名单校验的方向 MCP 服务 {mc.id}: {e}\n")
                    continue
                seen.add(mc.id)
                cfgs.append(mc)
    except Exception:  # noqa: BLE001
        pass
    return cfgs


def _finalize_embedded_run(
    *,
    task_id: str,
    started: float,
    started_iso: str,
    timed_out: bool,
    text: str,
    ag,
    emb_state: dict,
    direction_id: str,
    work_dir: Path | None = None,
    run_timeout_s: int | None = None,
) -> tuple[str, list[str], list[dict], dict, dict, bool, dict, list[dict]]:
    """把嵌入式/STM32 运行结果汇总为平台统一三态 verdict + 验收包 + 产物（阶段 1.2 绑定工程级哈希）。"""
    import results as _R
    from . import evidence as _evidence

    pio_data = emb_state.get("pio_data") or {}
    rule_recs = list(pio_data.get("rules") or [])
    tests = list(pio_data.get("tests") or [])
    bundle_files: list[dict[str, str]] = []
    bundle_sha = ""
    if work_dir is not None and Path(work_dir).is_dir():
        bundle_files, bundle_sha = _evidence.bundle(Path(work_dir))

    eff_timeout = int(run_timeout_s if run_timeout_s is not None else AGENT_TIMEOUT)
    stop_reason = "timeout" if timed_out else str(getattr(ag, "stop_reason", "completed") or "completed")
    pio_bundle_sha = str(pio_data.get("bundle_sha256") or "")
    if timed_out:
        verdict = V.UNDETERMINED
        reasons = [f"run_timeout:agent 超过 {eff_timeout}s 未完成"]
    elif stop_reason != "completed":
        verdict = V.UNDETERMINED
        reasons = [f"{stop_reason}:模型循环未正常完成（stop_reason={stop_reason}）"]
    elif pio_data.get("verdict") in (V.PASS, V.FAIL, V.UNDETERMINED):
        verdict = pio_data["verdict"]
        reasons = list(pio_data.get("verdict_reason") or [])
        if verdict == V.PASS and pio_bundle_sha and bundle_sha and pio_bundle_sha != bundle_sha:
            verdict = V.UNDETERMINED
            reasons = ["bundle_changed_after_test:测试通过后工程文件被修改，旧结论已失效"]
    else:
        verdict = V.FAIL if emb_state.get("tool_errors") else V.UNDETERMINED
        reasons = list(emb_state.get("tool_errors") or [])
        if not text:
            reasons.append("agent_empty_output:模型没有输出最终结论")
        if verdict == V.UNDETERMINED and not reasons:
            reasons.append("no_sim_regression:外部 STM32 工具链 / MCP 已完成操作，未经过自动化模拟器回归")

    scenes = {
        "ran": bool(tests),
        "reason": "" if tests else "本次未调用 pio_test 模拟器回归",
        "results": tests,
        "strength": "requirement_tests",
        "mutants": {"ran": False, "killed": 0, "tried": 0, "note": "判别力来自需求测试，没有做变异"},
    }
    tc = mcp_client.probe_stm32_toolchains(mcp_client.load_bridge_config(ROOT))
    compiler = {
        "ok": bool(tc["available"].get("keil_uv4") or tc["available"].get("arm_gdb") or tc["available"].get("cubeide")),
        "reason": None,
        "toolchains": tc["available"],
    }
    run_id = V.new_run_id(task_id, started)
    files = emb_state.get("files") or {}
    last_path, last_code = next(reversed(list(files.items())), ("", ""))
    artifacts = {
        "code_path": last_path,
        "code_sha256": V.sha256_text(last_code) if last_code else "",
        "files": bundle_files,
        "bundle_sha256": bundle_sha or pio_bundle_sha,
        "strength": "requirement_tests",
    }
    pkg = V.build_acceptance(
        run_id=run_id,
        project_id=task_id,
        started_at=started_iso,
        finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        verdict=verdict,
        verdict_reason=reasons,
        artifacts=artifacts,
        rules=rule_recs,
        scenes=scenes,
        consistency={"ok": True, "error": None, "detail": {}},
        validate={"ok": verdict == V.PASS},
        agent={
            "turns": getattr(ag, "turns_used", 0),
            "tool_calls": getattr(ag, "tool_calls_total", 0),
            "timed_out": timed_out,
            "finished": bool(text),
        },
        expected_rule_count=len(rule_recs),
        vertical={"id": direction_id},
    )
    arts: list[dict] = []
    for fpath, fcontent in list(files.items())[-4:]:
        arts.append(_R.make("code", f"固件源码 {Path(fpath).name}", language="c", path=fpath, content=fcontent))
    if emb_state.get("logs"):
        arts.append(_R.make("log", "STM32 / MCP 工具执行日志", lines=list(emb_state["logs"])[-120:]))
    arts.append(_R.make("verdict", "结论", verdict=verdict, reasons=reasons, rules=rule_recs))
    arts.append(
        _R.make(
            "acceptance",
            "验收包",
            acceptance_id=run_id,
            summary={
                k: pkg.get(k)
                for k in (
                    "verdict",
                    "verdict_cn",
                    "verdict_reason",
                    "rules_summary",
                    "rules_declared",
                    "content_sha256",
                    "acceptance_version",
                )
            },
            path="",
        )
    )
    return verdict, reasons, rule_recs, scenes, compiler, True, pkg, arts


class FaultTracker:
    """从 agent 事件流里数出「故障」：校验失败、仿真违约、越界拦截、工具异常。"""

    def __init__(self) -> None:
        self.validate_fail = 0
        self.sim_violations = 0  # 违约条目总数
        self.sim_fail_runs = 0  # 失败的仿真次数
        self.blocked = 0  # 治理层拦截
        self.tool_errors = 0  # 其它工具失败
        self.detail: list[dict] = []  # 最近几条，给左侧面板显示
        self.tool_ms: dict[str, list[int]] = {}

    def feed(self, kind: str, name: str, ok: bool, data: dict, content: str) -> None:
        if kind == "tool_result":
            self.tool_ms.setdefault(name, []).append(int(data.get("ms") or 0))
            if ok:
                return
            if name == "validate_st":
                self.validate_fail += 1
                n = len((data.get("data") or {}).get("errors") or []) or 1
                self._note("语法/类型错误", f"{n} 处", name)
            elif name == "simulate_st":
                self.sim_fail_runs += 1
                viol = (data.get("data") or {}).get("violations") or []
                self.sim_violations += len(viol) or 1
                if viol:
                    v = viol[0]
                    head = f"周期 {v.get('cycle')} {v.get('var')} 期望 {v.get('expected')} 实际 {v.get('actual')}"
                else:
                    # 没有结构化违约时，用返回文本的首行（通常是编译/运行错误）
                    head = (content or "仿真失败").strip().split("\n")[0][:70]
                self._note("仿真违约", head, name)
            elif "拒绝" in (content or "") or "越界" in (content or ""):
                self.blocked += 1
                self._note("治理层拦截", (content or "")[:60], name)
            else:
                self.tool_errors += 1
                self._note("工具失败", (content or "")[:60], name)

    def _note(self, kind: str, detail: str, tool: str) -> None:
        self.detail.append({"kind": kind, "detail": detail, "tool": tool})
        self.detail = self.detail[-8:]

    def summary(self) -> dict:
        avg = {k: round(sum(v) / len(v)) for k, v in self.tool_ms.items() if v}
        return {
            "validate_fail": self.validate_fail,
            "sim_violations": self.sim_violations,
            "sim_fail_runs": self.sim_fail_runs,
            "blocked": self.blocked,
            "tool_errors": self.tool_errors,
            "detail": self.detail,
            "tool_avg_ms": avg,
            "total_faults": self.validate_fail + self.sim_violations + self.blocked + self.tool_errors,
        }


def faults_summary(tracker: FaultTracker, sim_state: dict) -> dict:
    s = tracker.summary()
    s["sim_ok"] = sim_state["sim_ok"]
    s["last_violations"] = (sim_state["violations"] or [])[:5]
    s["independent"] = sim_state.get("independent") or {}
    s["verdict"] = sim_state.get("verdict")
    s["rules_summary"] = sim_state.get("rules_summary")
    return s


def resolve_prompt(task_id: str, prompt: str | None, direction_id: str | None = None) -> str:
    """这次运行用什么题面：用户在首页输入的优先，其次项目题面，最后一句兜底。"""
    text = (prompt or "").strip()[:4000]
    if text:
        return text
    if direction_id == "embedded":
        return _EMB_NO_PROMPT
    return task_meta(task_id)["prompt"] or registry.load_task_text(task_id) or _NO_PROMPT


from . import settings as _settings

_RUN_CONCURRENCY_SEM = threading.BoundedSemaphore(_settings.PlatformSettings.from_env().max_concurrent_runs)


def run_task_blocking(
    task_id: str,
    q: "queue.Queue[dict]",
    prompt: str | None = None,
    direction_id: str | None = None,
    session_id: str | None = None,
    ctx=None,
    target_id: str | None = None,
) -> None:
    """跑一次 agent。

    direction_id：按方向读提示词与工具清单；不给就用默认方向（PLC）。
    target_id：可选目标设备/官方软件（如 siemens-tia / mitsubishi-gxw2 / stm32-keil / offline）。
    session_id：状态按 (session, task) 隔离，几个人同时用不串。
    ctx：身份上下文（阶段 5）。None 时退化成匿名上下文 —— 平台默认模型就是这样。
        决定产物落哪个租户目录、收尾扣谁的额度。
    循环本身不随方向变化 —— 三个方向共用同一个运行时内核。
    """
    from . import identity as _I

    if ctx is None:
        ctx = _I.anonymous_context(session_id or "local")
    if not _RUN_CONCURRENCY_SEM.acquire(blocking=False):
        q.put({"kind": "fatal", "message": "并发运行数已达上限，请稍后再试"})
        return
    try:
        _run_task_blocking_inner(task_id, q, prompt, direction_id, session_id, ctx, target_id)
    finally:
        _RUN_CONCURRENCY_SEM.release()


def _run_task_blocking_inner(
    task_id: str,
    q: "queue.Queue[dict]",
    prompt: str | None = None,
    direction_id: str | None = None,
    session_id: str | None = None,
    ctx=None,
    target_id: str | None = None,
) -> None:
    tracker = FaultTracker()
    started = time.time()
    started_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started))
    # 沙箱目录名用的 run 标识（真正的 run_id 在收尾时由 V.new_run_id 生成）。
    # 必须带随机后缀：秒级时间戳在并发时会撞名，两个线程的归档目录会互相覆盖。
    import secrets as _secrets

    run_id_hint = f"{task_id}-{int(started)}-{_secrets.token_hex(4)}"
    is_embedded = direction_id == "embedded"
    sim_state: dict = {
        "validate_ok": None,
        "sim_ok": None,
        "sim_cycles": 0,
        "violations": [],
        "src": "",
        "independent": None,
        "rules": [],
        "rules_summary": None,
        "rules_blocking": False,
        "verdict": None,
    }
    emb_state: dict = {"pio_data": None, "logs": [], "files": {}, "tool_errors": []}
    mcp_mgr: mcp_client.McpManager | None = None

    def emit(ev) -> None:
        payload = {"kind": ev.kind, "t": round(time.time() * 1000)}
        for k, v in ev.data.items():
            if k == "content":
                payload["content"] = (v or "")[:4000]
            else:
                payload[k] = jsonable(v)
        # 记录最后一次 ST 源码，供右侧代码面板显示（按 session+task 隔离）
        if ev.kind == "tool_call" and ev.data.get("name") in ("validate_st", "simulate_st"):
            src = (ev.data.get("args") or {}).get("source")
            if src:
                state.set_code(session_id, task_id, src)
                payload["source"] = src
        if ev.kind == "tool_call" and is_embedded and ev.data.get("name") in ("save_file", "stm32_write_ext_file"):
            args = ev.data.get("args") or {}
            if args.get("path") and args.get("content") is not None:
                emb_state["files"][str(args["path"])] = str(args["content"])
        if ev.kind == "tool_result":
            tracker.feed(ev.kind, ev.data.get("name", ""), bool(ev.data.get("ok")), ev.data, ev.data.get("content", ""))
            payload["faults"] = tracker.summary()
            name = ev.data.get("name")
            ok = bool(ev.data.get("ok"))
            data = ev.data.get("data") or {}
            if is_embedded:
                line = f"[{name}] {'OK' if ok else 'ERR'}: {(ev.data.get('content') or '')[:300]}"
                emb_state["logs"].append(line)
                if name == "pio_test":
                    emb_state["pio_data"] = data
                elif not ok and str(name).startswith(("keil_", "cube_", "mcp__", "pio_")):
                    emb_state["tool_errors"].append(f"{name}:{(ev.data.get('content') or '')[:160]}")
            if name == "validate_st":
                sim_state["validate_ok"] = ok
                if ok and state.get_code(session_id, task_id) != sim_state["src"]:  # 代码又变了，之前的仿真结果作废
                    sim_state["sim_ok"] = None
                    sim_state["rules"] = []
                    sim_state["rules_summary"] = None
                    sim_state["rules_blocking"] = False
                    sim_state["verdict"] = None
            elif name == "simulate_st":
                sim_state["sim_ok"] = ok and not (data.get("violations") or [])
                sim_state["src"] = state.get_code(session_id, task_id)
                sim_state["violations"] = data.get("violations") or []
                sim_state["sim_cycles"] = data.get("cycles") or sim_state["sim_cycles"]
                sim_state["independent"] = data.get("independent") or sim_state["independent"]
                sim_state["rules"] = data.get("rules") or []
                sim_state["rules_summary"] = data.get("rules_summary")
                sim_state["rules_blocking"] = bool(data.get("rules_blocking"))
                sim_state["verdict"] = data.get("verdict")
                payload["sim_ok"] = sim_state["sim_ok"]
                payload["independent"] = sim_state["independent"]
                payload["verdict"] = sim_state["verdict"]
                payload["rules_summary"] = sim_state["rules_summary"]
                payload["rules_blocking"] = sim_state["rules_blocking"]
            # agent 跑 simulate_st 出现断言违约 → 写入故障台账（source=agent）
            if name == "simulate_st" and not ok:
                viol = data.get("violations") or []
                try:
                    replay.log_faults(replay.agent_violation_rows(task_id, viol))
                except Exception as e:  # noqa: BLE001 - 台账写失败不能影响主流程，但要留痕
                    sys.stderr.write(f"[web] 写故障台账失败：{type(e).__name__}: {e}\n")
        q.put(payload)

    stats: dict = {}
    # 运行沙箱：每次运行一个独占工作区，结束销毁（阶段 5-I/J）。
    # 避免两个标签页跑同一项目时互相覆盖 agent.st，也避免上次残留污染本次。
    sandbox = None
    run_id: str | None = None
    work_dir = registry.project_dir(task_id)

    async def main() -> str:
        nonlocal mcp_mgr
        cfg = llm.LlmConfig.load(str(ROOT))
        tid = getattr(ctx, "tenant_id", None)
        drift_notes: list[str] = []
        mcp_cfgs = _collect_mcp_configs(
            direction_id, tenant_id=tid, target_id=target_id, ctx=ctx, drift_notes=drift_notes
        )
        if drift_notes:
            q.put({"kind": "message_end", "text": " | ".join(drift_notes)})
        if mcp_cfgs:
            import plugins as _plugins

            plugin_ids = _plugins.plugin_mcp_ids(ROOT, tenant_id=tid)
            mcp_mgr = mcp_client.McpManager(mcp_cfgs, strict_allowlist=True, root=ROOT)
            mounted = await asyncio.to_thread(mcp_mgr.connect_all)
            # 运行时工具 schema 哈希二次校验（P-1：防上游静默篡改工具定义）
            for sid in list(mcp_mgr.clients):
                if sid not in plugin_ids:
                    continue
                live_tools = mcp_mgr.live_tools_by_server.get(sid) or []
                ok_lock, lock_reason = _plugins.verify_lock(ROOT, sid, live_tools, tenant_id=tid)
                if not ok_lock:
                    msg = f"undetermined: 插件 {sid} 运行时工具 schema 校验失败，已卸载（{lock_reason}）"
                    sys.stderr.write(f"[web] {msg}\n")
                    mcp_mgr.unmount_server(sid, lock_reason)
                    _audit_plugin_lock_drift(ctx, sid, lock_reason)
                    drift_notes.append(msg)
                    q.put({"kind": "message_end", "text": msg})
            mounted = list(mcp_mgr.mounted.values())
            if mounted or mcp_mgr.errors:
                summary_parts = []
                if mounted:
                    summary_parts.append(f"已挂载 MCP 工具 {len(mounted)} 个（{', '.join(sorted(mcp_mgr.clients))}）")
                if mcp_mgr.errors:
                    summary_parts.append("MCP 连接失败：" + "；".join(f"{k}: {v}" for k, v in mcp_mgr.errors.items()))
                q.put({"kind": "message_end", "text": " | ".join(summary_parts)})

        if is_embedded:
            import importlib.util as _iu  # noqa: PLC0415

            _spec = _iu.spec_from_file_location(
                "embedded_desktop_bridge",
                ROOT / "directions" / "embedded" / "desktop_bridge.py",
            )
            _emb_bridge = _iu.module_from_spec(_spec)
            sys.modules["embedded_desktop_bridge"] = _emb_bridge
            try:
                _spec.loader.exec_module(_emb_bridge)
            finally:
                sys.modules.pop("embedded_desktop_bridge", None)
            bridge_cfg = mcp_client.load_bridge_config(ROOT, tenant_id=tid)
            box = _emb_bridge.build_embedded_toolbox(
                work_dir,
                root_dir=ROOT,
                mcp_manager=mcp_mgr,
                bridge_cfg=bridge_cfg,
                tenant_id=tid or "default",
                requested_by=getattr(ctx, "user_id", "agent"),
            )
        else:
            # 显式传入编译器路径：缺编译器时不阻塞 ToolBox 初始化，收尾统一写未判定验收包
            box = build_toolbox(work_dir, run_plc, plc_exe=run_plc.PLC_EXE)  # 锁到工作区（沙箱或项目目录）
            if mcp_mgr is not None:
                for mt in mcp_mgr.mounted.values():

                    def _mk_mcp_fn(ename: str):
                        def _fn(**kwargs) -> ToolResult:
                            res = mcp_mgr.call(
                                ename,
                                kwargs,
                                tenant_id=tid or "default",
                                requested_by=getattr(ctx, "user_id", "agent"),
                            )
                            return ToolResult(
                                bool(res.get("ok")),
                                str(res.get("text") or ""),
                                {"mcp_tool": ename, "raw": res.get("raw")},
                            )

                        return _fn

                    box.register(Tool(mt.exposed_name, mt.description, mt.parameters, _mk_mcp_fn(mt.exposed_name)))

        # 提示词按方向读 directions/<id>/prompt.md；循环本身不动
        ag = agent_mod.build_agent(llm.make_stream_fn(cfg), box, emit, max_turns=20, direction_id=direction_id)
        stats["ag"] = ag
        stats["box"] = box
        text_prompt = resolve_prompt(task_id, prompt, direction_id=direction_id)
        feat = signal_mod.agent_context() if not is_embedded else ""  # 路线B 6.1：仅工控方向喂趋势摘要
        if feat:
            text_prompt += feat
            q.put({"kind": "signal_ctx", "summary": feat.strip()})
        return await ag.run(text_prompt)

    reserved_credits: float | None = None
    try:
        meta = task_meta(task_id)
        state.discard_view_base(session_id, task_id)

        # 建沙箱（失败直接返回 undetermined，绝不静默回退直接写项目目录）
        try:
            from . import sandbox as _sb

            sandbox = _sb.Sandbox(
                run_id_hint,
                registry.project_dir(task_id),
                tenant_id=getattr(ctx, "tenant_id", None),
            ).create()
            work_dir = sandbox.path
        except Exception as e:  # noqa: BLE001
            err_msg = f"sandbox_failed: 创建隔离沙箱失败：{type(e).__name__}: {e}"
            sys.stderr.write(f"[web] {err_msg}\n")
            q.put(
                {
                    "kind": "finish",
                    "ok": False,
                    "sim_ok": False,
                    "verified": False,
                    "timed_out": False,
                    "verdict": V.UNDETERMINED,
                    "verdict_cn": V.VERDICT_CN[V.UNDETERMINED],
                    "verdict_reason": [err_msg],
                    "run_id": run_id_hint,
                    "vertical": direction_id or "plc",
                    "tenant_id": ctx.tenant_id,
                    "text": err_msg,
                }
            )
            return

        # 原子预占额度（N11）：防止并发运行双花透支；匿名模式自动跳过
        try:
            from . import credits as _C
            from . import llm_scope as _scope

            if _scope.needs_identity(str(ROOT)) and not ctx.is_anonymous:
                reserved_credits = _C.reserve(ctx, _C.MIN_TO_START, run_id_hint)
        except Exception as e:  # noqa: BLE001
            q.put({"kind": "fatal", "message": f"额度预占失败：{e}"})
            return

        q.put(
            {
                "kind": "start",
                "task": task_id,
                "label": meta["label"],
                "inferred": meta["inferred"],
                "prompt": (prompt or "").strip()[:200],
                "sandbox": bool(sandbox),
            }
        )

        # 若本次挂载了 COMSOL 等长耗时仿真 MCP，允许单轮运行超时放宽到其配置上限（测试把 AGENT_TIMEOUT 调小时保持尊重）
        mcp_pre = _collect_mcp_configs(
            direction_id,
            tenant_id=getattr(ctx, "tenant_id", None),
            target_id=target_id,
            audit_drift=False,
        )
        has_comsol_mcp = any(c.id.lower().startswith("comsol") for c in mcp_pre)
        run_timeout = (
            max(AGENT_TIMEOUT, int(max((c.timeout_s for c in mcp_pre), default=0)))
            if (has_comsol_mcp and AGENT_TIMEOUT >= 60)
            else AGENT_TIMEOUT
        )

        fut = asyncio.run_coroutine_threadsafe(main(), LOOP)
        state.set_active_run(session_id, fut, ctx=ctx)
        timed_out = False
        run_cancelled = False
        try:
            text = fut.result(timeout=run_timeout)
        except concurrent.futures.CancelledError:
            run_cancelled = True
            q.put({"kind": "fatal", "message": "已手动停止 Agent 运行"})
            return
        except (TimeoutError, concurrent.futures.TimeoutError):
            # 超时就是未判定 —— 不再回放旧记录（那是比赛演示逻辑，工作台里会误导人）
            fut.cancel()
            timed_out = True
            text = ""
            q.put({"kind": "degrade", "message": f"agent 超过 {run_timeout}s 未完成，本次结论为未判定"})
        except Exception as exc:  # noqa: BLE001 - 模型/网络错误也要有结论
            fut.cancel()
            raise exc
        finally:
            state.clear_active_run(session_id, fut, ctx=ctx)
        ag = stats.get("ag")
        box = stats.get("box")
        secs = round(time.time() - started, 1)
        if box is not None:
            try:
                box.dump_audit(AUDIT)  # 审计真的落盘（run.bat 里提示的就是这个文件）
            except OSError as e:
                sys.stderr.write(f"[web] 写审计文件失败：{e}\n")

        if is_embedded:
            verdict, reasons, rule_recs, scenes, compiler, cons_ok, pkg, arts = _finalize_embedded_run(
                task_id=task_id,
                started=started,
                started_iso=started_iso,
                timed_out=timed_out,
                text=text,
                ag=ag,
                emb_state=emb_state,
                direction_id=direction_id or "embedded",
                work_dir=work_dir,
                run_timeout_s=run_timeout,
            )
            run_id = pkg["run_id"]
            cand = None
            try:
                from . import store as _store

                pkg_path = _store.write_acceptance(ctx, run_id, pkg)
            except Exception as e:  # noqa: BLE001
                pkg_path = None
                sys.stderr.write(f"[web] 写验收包失败：{type(e).__name__}: {e}\n")
            artifact_metas = []
            try:
                from . import store as _store

                pkg["_path"] = str(pkg_path) if pkg_path else ""
                for a in arts:
                    if a.get("type") == "acceptance":
                        a["data"]["path"] = pkg["_path"]
                    try:
                        artifact_metas.append(_store.write_artifact(ctx, run_id, a))
                    except Exception as e:  # noqa: BLE001
                        sys.stderr.write(f"[web] 产物 {a.get('type')} 落盘失败：{e}\n")
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 写嵌入式产物失败：{type(e).__name__}: {e}\n")
        else:
            # ---------------- 结论：规则四态 + 场景用例 + 变异 + 编译器（阶段 1.1） ----------------
            # 收尾只认沙箱中冻结的不可变 Subject（agent.st），绝不退回内存记录或工程目录旧文件，
            # 也不把模型运行过程中的 sim_state 规则结果带进结论。
            from . import evidence as _evidence

            spec: dict | None = None
            spec_text = ""
            cons_ok = None
            cons_detail: dict = {}
            cons_error: str | None = None
            spec_error: str | None = None
            try:
                spec = registry.load_spec(task_id)
                spec_text = _evidence.canonical_spec_text(spec)
            except Exception as e:  # noqa: BLE001
                cons_ok = False
                cons_error = f"{type(e).__name__}: {e}"
                spec_error = cons_error
                sys.stderr.write(f"[web] 读点表失败：{cons_error}\n")

            compiler = compiler_probe.compiler_status(run_plc.PLC_EXE)
            subject = _evidence.freeze_plc(sandbox, spec_text, compiler)
            src = subject.source if subject is not None else ""
            subject_sha = subject.source_sha256 if subject is not None else None

            if subject is None:
                cons_ok = False
                cons_error = cons_error or "no_candidate_saved:本次运行没有在沙箱中保存 agent.st"
                rule_recs: list[dict] = []
                validate_ok: bool | None = None
                scenes = {
                    "ran": False,
                    "reason": "本次运行没有保存候选版 agent.st",
                    "results": [],
                    "mutants": {"ran": False, "killed": 0, "tried": 0},
                }
            else:
                if spec is not None:
                    try:
                        cons_detail = points.check_consistency(spec, src)
                        cons_ok = bool(cons_detail.get("ok"))
                    except Exception as e:  # noqa: BLE001
                        cons_ok = False
                        cons_error = f"{type(e).__name__}: {e}"
                        spec_error = cons_error
                        sys.stderr.write(f"[web] 点表一致性校验失败：{cons_error}\n")
                else:
                    cons_ok = False

                # 收尾用冻结的 subject.source 重新执行语法校验与基准仿真（只认这一份代码）
                rule_recs = []
                validate_ok = None
                if compiler.get("ok"):
                    try:
                        box2 = build_toolbox(work_dir, run_plc, plc_exe=run_plc.PLC_EXE)
                        vr = box2.call("validate_st", {"source": src})
                        validate_ok = bool(vr.ok)
                        sr = box2.call(
                            "simulate_st", {"source": src, "cycles": max(20, int(sim_state.get("sim_cycles") or 200))}
                        )
                        raw_rules = (sr.data or {}).get("rules") or []
                        rule_recs = [{**r, "source_sha256": subject_sha} for r in raw_rules if isinstance(r, dict)]
                    except Exception as e:  # noqa: BLE001
                        sys.stderr.write(f"[web] 收尾重跑独立判定失败：{type(e).__name__}: {e}\n")

                # 场景用例 + 变异必须进主闭环（改进方案 6.2）：不是旁路按钮
                scenes = {"ran": False, "reason": "", "results": [], "mutants": {"ran": False, "killed": 0, "tried": 0}}
                tests = (spec or {}).get("tests") or []
                if not tests:
                    scenes["reason"] = "spec.tests 为空（没有任何场景用例）"
                elif not compiler.get("ok"):
                    scenes["reason"] = f"编译器不可用：{compiler.get('reason')}"
                else:
                    try:
                        raw_res = specgen.run_tests(src, tests, spec)
                        res = [{**r, "source_sha256": subject_sha} for r in raw_res]
                        cov = specgen.coverage(res, spec)
                        scenes = {
                            "ran": True,
                            "reason": "",
                            "results": [
                                {
                                    "name": r.get("name"),
                                    "verdict": r.get("verdict"),
                                    "killed": r.get("killed", 0),
                                    "mutants": r.get("mutants", 0),
                                    "detail": r.get("detail", ""),
                                    "source_sha256": subject_sha,
                                }
                                for r in res
                            ],
                            "coverage": cov,
                            "mutants": {"ran": True, "killed": cov.get("killed", 0), "tried": cov.get("mutants", 0)},
                        }
                        try:
                            clean_res = [{k: v for k, v in item.items() if k != "rule_records"} for item in res]
                            registry.save_test_results(task_id, clean_res, cov, "agent", spec, code_text=src)
                        except Exception as e:  # noqa: BLE001
                            sys.stderr.write(f"[web] 留档用例结果失败：{type(e).__name__}: {e}\n")
                        # 把场景用例中的规则判定结果与 stimulus_test_ids 融合进规则四态（强制同哈希）
                        base_for_merge = (
                            rule_recs
                            if rule_recs
                            else (
                                [{**r, "source_sha256": subject_sha} for r in points.rule_records([], spec)]
                                if spec is not None
                                else []
                            )
                        )
                        if base_for_merge:
                            rule_recs = points.merge_stimulus_rules(base_for_merge, res, source_sha256=subject_sha)
                    except Exception as e:  # noqa: BLE001
                        scenes["reason"] = f"用例执行异常：{type(e).__name__}: {e}"

            # 规格声明的规则条数：判定器交回的记录数必须与之相等，否则未判定
            expected = len((spec or {}).get("interlocks") or []) + len((spec or {}).get("safety") or [])
            stop_reason = "timeout" if timed_out else str(getattr(ag, "stop_reason", "completed") or "completed")
            if timed_out:
                # 超时如实标未判定，写实际时限（阶段 1.6）
                dec = {"verdict": V.UNDETERMINED, "reasons": [f"run_timeout:agent 超过 {run_timeout}s 未完成"]}
            elif stop_reason != "completed":
                dec = {
                    "verdict": V.UNDETERMINED,
                    "reasons": [f"{stop_reason}:模型循环未正常完成（stop_reason={stop_reason}）"],
                }
            elif subject is None:
                dec = {
                    "verdict": V.UNDETERMINED,
                    "reasons": ["no_candidate_saved:本次运行没有在沙箱中保存 agent.st"],
                }
            else:
                dec = V.decide_verdict(
                    rules=rule_recs,
                    scenes=scenes,
                    validate_ok=validate_ok if validate_ok is not None else False,
                    consistency_ok=cons_ok,
                    consistency_error=cons_error,
                    compiler=compiler,
                    agent_ok=bool(text),
                    degraded=False,
                    spec_error=spec_error,
                    expected_rule_count=expected,
                    subject_sha256=subject_sha,
                )
            verdict = dec["verdict"]
            reasons = dec["reasons"]

            run_id = V.new_run_id(task_id, started)
            cand = subject.source if subject is not None else None
            code_path = f"projects/{task_id}/agent.st" if cand else f"projects/{task_id}/main.st"
            try:
                main_src = registry.load_source(task_id)
            except Exception:  # noqa: BLE001
                main_src = None
            artifacts_blk = compiler_probe.artifacts_block(task_id, spec, src, compiler, code_path, main_src)
            if subject is not None:
                artifacts_blk["spec_sha256"] = subject.spec_sha256
            pkg = V.build_acceptance(
                run_id=run_id,
                project_id=task_id,
                started_at=started_iso,
                finished_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                verdict=verdict,
                verdict_reason=reasons,
                artifacts=artifacts_blk,
                rules=rule_recs,
                scenes=scenes,
                consistency={"ok": cons_ok, "error": cons_error, "detail": cons_detail},
                validate={"ok": validate_ok},
                agent={
                    "turns": getattr(ag, "turns_used", 0),
                    "tool_calls": getattr(ag, "tool_calls_total", 0),
                    "timed_out": timed_out,
                    "stop_reason": stop_reason,
                    "finished": bool(text) and stop_reason == "completed",
                },
                expected_rule_count=expected,
                model={
                    "generated_by_ai": True,
                    "prompt_sha256": V.sha256_text(resolve_prompt(task_id, prompt, direction_id)),
                    "model": getattr(getattr(ag, "cfg", None), "model", None) or "",
                    "provider": getattr(getattr(ag, "cfg", None), "name", None) or "",
                },
                vertical={"id": direction_id or "plc"},
            )
            # 验收包按租户落盘（阶段 5）；老路径只用于没有上下文的情况
            try:
                from . import store as _store

                pkg_path = _store.write_acceptance(ctx, run_id, pkg)
            except Exception as e:  # noqa: BLE001 - 落盘失败不能吞结论，但要留痕
                pkg_path = None
                sys.stderr.write(f"[web] 写验收包失败：{type(e).__name__}: {e}\n")

            # 产物落盘：方向包只产出平台定义的结果类型，前端按类型渲染（阶段 2）
            artifact_metas = []
            try:
                import results as _R
                from . import store as _store

                pkg["_path"] = str(pkg_path) if pkg_path else ""
                arts = _R.plc_artifacts(
                    task_id=task_id,
                    source=src,
                    spec=spec or {},
                    trace=None,
                    acceptance=pkg,
                    verdict=verdict,
                    reasons=reasons,
                    rules=rule_recs,
                    code_path=code_path,
                )
                for a in arts:
                    try:
                        artifact_metas.append(_store.write_artifact(ctx, run_id, a))
                    except Exception as e:  # noqa: BLE001
                        sys.stderr.write(f"[web] 产物 {a.get('type')} 落盘失败：{e}\n")
            except Exception as e:  # noqa: BLE001 - 产物失败不影响结论
                sys.stderr.write(f"[web] 构造产物失败：{type(e).__name__}: {e}\n")

        # 运行记录入库（按租户）
        try:
            from . import store as _store

            _store.record_run(
                ctx,
                run_id,
                task_id,
                direction_id or "plc",
                verdict,
                "；".join(reasons)[:2000],
                started_at=started,
                finished_at=time.time(),
            )
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"[web] 写运行记录失败：{type(e).__name__}: {e}\n")

        # 结算额度（阶段 5）：与运行前的 credits.reserve 配对，退回多余部分或补扣差额
        credits_used = None
        try:
            from . import credits as _C
            from . import llm_scope as _scope

            if reserved_credits is not None and _scope.needs_identity(str(ROOT)) and not ctx.is_anonymous:
                tokens = int((getattr(ag, "usage_total", {}) or {}).get("total_tokens", 0) or 0)
                cpu_s = round(time.time() - started, 2)
                usage = _C.usage_of(tokens=tokens, cpu_seconds=cpu_s)
                _C.settle(ctx, reserved_credits, usage["total"], f"运行 {task_id}（{direction_id or 'plc'}）", run_id)
                reserved_credits = None
                credits_used = usage
        except Exception as e:  # noqa: BLE001 - 扣费失败不能改结论
            sys.stderr.write(f"[web] 结算额度失败：{type(e).__name__}: {e}\n")

        ind = sim_state.get("independent") or {}
        ind = dict(ind)
        ind.update(V.rule_counts(rule_recs))
        ind["verdict"] = verdict
        sim_ok = verdict == V.PASS  # sim_ok 只在 pass 时为真，不再是「没抓到违约」

        # 超时与正常路径走同一个出口：超时只是 verdict=undetermined，不再有「录播」分支
        row = {
            "task": task_id,
            "label": meta["label"],
            "ok": verdict == V.PASS,
            "sim_ok": sim_ok,
            "verified": not timed_out,
            "timed_out": timed_out,
            "verdict": verdict,
            "verdict_cn": V.VERDICT_CN[verdict],
            "verdict_reason": reasons,
            "acceptance_version": V.ACCEPTANCE_VERSION,
            "run_id": run_id,
            "vertical": direction_id or "plc",
            "tenant_id": ctx.tenant_id,
            "credits_used": credits_used,
            "independent": ind,
            "rules_summary": V.rule_counts(rule_recs),
            "scenes_ran": scenes.get("ran"),
            "consistency_ok": cons_ok,
            "compiler_ok": compiler.get("ok"),
            "turns": getattr(ag, "turns_used", 0),
            "tool_calls": getattr(ag, "tool_calls_total", 0),
            "seconds": secs,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "faults": faults_summary(tracker, sim_state),
            "audit": len(getattr(box, "audit", []) or []),
            "tokens": getattr(ag, "usage_total", {}),
            "candidate": bool(cand),
        }
        # 历史按租户分文件（阶段 5）；老接口读的是全局 history.jsonl，
        # 这里同时写一份以兼容 —— 但租户隔离靠 store 层，跨租户读不到。
        try:
            from . import store as _store

            _store.append_history(ctx, row)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"[web] 写租户历史失败：{type(e).__name__}: {e}\n")
        append_history(row)
        q.put(
            {
                "kind": "finish",
                "ok": row["ok"],
                "sim_ok": sim_ok,
                "verified": not timed_out,
                "timed_out": timed_out,
                "verdict": verdict,
                "verdict_cn": V.VERDICT_CN[verdict],
                "verdict_reason": reasons,
                "run_id": run_id,
                "vertical": direction_id or "plc",
                "tenant_id": ctx.tenant_id,
                "credits_used": credits_used,
                "acceptance_path": str(pkg_path) if pkg_path else None,
                "acceptance": pkg,
                "artifacts": artifact_metas,
                "rules_summary": V.rule_counts(rule_recs),
                "rules_line": V.rules_line(rule_recs),
                "independent": ind,
                "scenes": {
                    "ran": scenes.get("ran"),
                    "reason": scenes.get("reason"),
                    "mutants": scenes.get("mutants"),
                    "coverage": scenes.get("coverage"),
                },
                "turns": row["turns"],
                "tool_calls": row["tool_calls"],
                "seconds": secs,
                "text": (text or "")[-1200:],
                "faults": row["faults"],
                "tokens": row["tokens"],
                "candidate": row["candidate"],
            }
        )
    except Exception as exc:  # noqa: BLE001
        q.put({"kind": "fatal", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        if reserved_credits is not None:
            try:
                from . import credits as _C

                _C.settle(ctx, reserved_credits, 0.0, f"运行中止退回 {task_id}", run_id_hint)
            except Exception:  # noqa: BLE001
                pass
        if mcp_mgr is not None:
            try:
                mcp_mgr.close_all()
            except Exception:
                pass
        # 沙箱销毁（阶段 5-I/J）：候选版先归档，再删整个工作区。
        #
        # 销毁必须无条件执行 —— 归档/回写任何一步抛异常都不能让沙箱留下来。
        # 残留的沙箱会占磁盘，且下次 cleanup_orphans 要等 6 小时才清。
        if sandbox is not None:
            try:
                arch_dir = ROOT / "out" / "runs" / (run_id_hint or "unknown")
                for keep in ("agent.st", "spec.draft.json", "tests.last.json", "agent.prev.st.bak"):
                    try:
                        sandbox.archive(keep, arch_dir)
                    except Exception as e:  # noqa: BLE001 - 单个文件归档失败不影响其他
                        sys.stderr.write(f"[web] 归档 {keep} 失败：{e}\n")
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 归档阶段失败：{type(e).__name__}: {e}\n")
            # 候选版回写 projects/<id>/ —— 「接受候选版」读的就是
            # registry.agent_source 这个路径。
            #
            # 并发保护：两个并发运行 A、B 都会回写，后完成的覆盖先完成的。
            # A 的验收包 code_sha256 记的是 A 的代码，若 B 覆盖了 agent.st，
            # 用户看 A 的验收包点「接受」就会撞上闸门。
            # 所以回写前先比完成时间：只有「本次是该项目最新完成的运行」
            # 才写 agent.st；否则只归档（out/runs/ 里那份仍然完整）。
            try:
                from io_util import atomic_write_text, path_lock

                _writeback = True
                from . import store as _st

                my_finished_ts = time.time()
                rows = _st.list_runs(ctx, 10)
                for r in rows:
                    if r.get("project_id") != task_id or r.get("run_id") == run_id:
                        continue
                    other = r.get("finished_at") or 0
                    other_ts = 0.0
                    if isinstance(other, (int, float)):
                        other_ts = float(other)
                    elif isinstance(other, str):
                        other_ts = _st._parse_iso(other)
                    # 只有存在「比本次更晚完成」的运行才放弃回写，避免死代码 other_ts > time.time()
                    if other_ts and my_finished_ts and other_ts > my_finished_ts:
                        _writeback = False
                        sys.stderr.write(f"[web] 已有更新的运行完成，候选版只归档不回写：{r.get('run_id')}\n")
                        break
                if _writeback and not is_embedded and not locals().get("run_cancelled"):
                    proj_dir = registry.project_dir(task_id)
                    cand_content = sandbox.read("agent.st")
                    if cand_content and run_id:
                        try:
                            import verdict as _V

                            from . import evidence as _evidence

                            base_src = ""
                            try:
                                base_src = registry.load_source(task_id) or ""
                            except Exception:  # noqa: BLE001
                                base_src = ""
                            spec_sha = ""
                            try:
                                spec_sha = _V.sha256_text(_evidence.canonical_spec_text(registry.load_spec(task_id)))
                            except Exception:  # noqa: BLE001
                                spec_sha = ""
                            _st.save_candidate(
                                ctx,
                                run_id,
                                task_id,
                                content=cand_content,
                                base_sha256=_V.sha256_text(base_src) if base_src else "",
                                spec_sha256=spec_sha,
                            )
                        except Exception as e:  # noqa: BLE001
                            sys.stderr.write(f"[web] 保存按运行隔离候选版失败：{e}\n")
                    with path_lock(proj_dir / "agent.st"):
                        for name in ("agent.st", "agent.prev.st.bak"):
                            content = sandbox.read(name)
                            if content:
                                atomic_write_text(proj_dir / name, content)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 回写候选版失败：{type(e).__name__}: {e}\n")
            # 销毁单独一个 try —— 前面任何失败都不能让它跳过
            try:
                sandbox.destroy()
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 销毁沙箱失败：{type(e).__name__}: {e}\n")
        q.put(None)


def run_selftest_blocking(q: "queue.Queue[dict]") -> None:
    """离线自检：直接调工具，不经过模型。任何一项失败，finish.ok 就是 False。"""
    try:
        q.put({"kind": "start", "task": "selftest", "label": "离线自检（不联网）"})
        results = selftest.run_checks()
        for r in results:
            q.put({"kind": "check", "name": r["name"], "ok": r["ok"], "detail": r["detail"]})
        bad = selftest.failed(results)
        verdict = V.PASS if not bad else V.FAIL
        q.put(
            {
                "kind": "finish",
                "ok": not bad,
                "sim_ok": not bad,
                "verified": True,
                "verdict": verdict,
                "verdict_cn": V.VERDICT_CN[verdict],
                "verdict_reason": [f"selftest_failed:{r['name']}" for r in bad],
                "acceptance_version": V.ACCEPTANCE_VERSION,
                "turns": 0,
                "tool_calls": len(results),
                "seconds": None,
                "text": f"自检完成（离线，未调用模型）：{len(results) - len(bad)}/{len(results)} 项通过"
                + ("；失败：" + "、".join(r["name"] for r in bad) if bad else ""),
                "faults": {
                    "validate_fail": 0,
                    "sim_violations": 0,
                    "sim_fail_runs": 0,
                    "blocked": 0,
                    "tool_errors": 0,
                    "detail": [
                        {"kind": "自检失败", "detail": r["name"] + "：" + r["detail"], "tool": "selftest"} for r in bad
                    ],
                    "tool_avg_ms": {},
                    "total_faults": len(bad),
                },
            }
        )
    except Exception as exc:  # noqa: BLE001
        q.put({"kind": "fatal", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        q.put(None)
