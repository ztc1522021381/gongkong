"""agent 运行与离线自检：把每个事件塞进队列，由 server.py 以 SSE 推给界面。

通过判据（不看模型嘴上说）：
  sim_ok = 最后一次 validate_st 成功
           且 最后一次 simulate_st 无违约
           且 点表与代码一致
           且（点表里有联锁或安全规则时）独立判定真的执行了
  ok     = sim_ok 且 agent 正常收尾（有最终文本）

超过 AGENT_TIMEOUT：取消本次运行，把该项目最近一次"完整跑完"的历史当录播回放。
录播不是本次结论：ok / sim_ok 一律 False，界面显示「录播（未验证）」，统计也不进通过率。
"""
from __future__ import annotations

import asyncio
import queue
import sys
import time
from pathlib import Path

import agent as agent_mod
import llm
import points
import registry
import replay
import run_plc
import selftest
import trend as signal_mod
from tools import build_toolbox

from .common import jsonable, task_meta
from .history import AUDIT, append_history, read_history
from .state import LAST_CODE, LOOP, VIEW_BASE

ROOT = Path(__file__).resolve().parent.parent
AGENT_TIMEOUT = 240  # 秒：超过就切录播，别让全场等

_NO_PROMPT = "按当前项目的点表（I/O 点表页可见）写一份完整的 ST 程序，用 validate_st / simulate_st 验证后保存。"


class FaultTracker:
    """从 agent 事件流里数出「故障」：校验失败、仿真违约、越界拦截、工具异常。"""

    def __init__(self) -> None:
        self.validate_fail = 0
        self.sim_violations = 0        # 违约条目总数
        self.sim_fail_runs = 0         # 失败的仿真次数
        self.blocked = 0               # 治理层拦截
        self.tool_errors = 0           # 其它工具失败
        self.detail: list[dict] = []   # 最近几条，给左侧面板显示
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
    return s


def resolve_prompt(task_id: str, prompt: str | None) -> str:
    """这次运行用什么题面：用户在首页输入的优先，其次项目题面，最后一句兜底。"""
    text = (prompt or "").strip()[:4000]
    if text:
        return text
    return task_meta(task_id)["prompt"] or registry.load_task_text(task_id) or _NO_PROMPT


def run_task_blocking(task_id: str, q: "queue.Queue[dict]", prompt: str | None = None) -> None:
    tracker = FaultTracker()
    started = time.time()
    sim_state: dict = {"validate_ok": None, "sim_ok": None, "sim_cycles": 0, "violations": [], "src": "", "independent": None}

    def emit(ev) -> None:
        payload = {"kind": ev.kind, "t": round(time.time() * 1000)}
        for k, v in ev.data.items():
            if k == "content":
                payload["content"] = (v or "")[:4000]
            else:
                payload[k] = jsonable(v)
        # 记录最后一次 ST 源码，供右侧代码面板显示
        if ev.kind == "tool_call" and ev.data.get("name") in ("validate_st", "simulate_st"):
            src = (ev.data.get("args") or {}).get("source")
            if src:
                LAST_CODE[task_id] = src
                payload["source"] = src
        if ev.kind == "tool_result":
            tracker.feed(ev.kind, ev.data.get("name", ""), bool(ev.data.get("ok")), ev.data, ev.data.get("content", ""))
            payload["faults"] = tracker.summary()
            name = ev.data.get("name")
            ok = bool(ev.data.get("ok"))
            data = ev.data.get("data") or {}
            if name == "validate_st":
                sim_state["validate_ok"] = ok
                if ok and LAST_CODE.get(task_id) != sim_state["src"]:  # 代码又变了，之前的仿真结果作废
                    sim_state["sim_ok"] = None
            elif name == "simulate_st":
                sim_state["sim_ok"] = ok and not (data.get("violations") or [])
                sim_state["src"] = LAST_CODE.get(task_id)
                sim_state["violations"] = data.get("violations") or []
                sim_state["sim_cycles"] = data.get("cycles") or sim_state["sim_cycles"]
                sim_state["independent"] = data.get("independent") or sim_state["independent"]
                payload["sim_ok"] = sim_state["sim_ok"]
                payload["independent"] = sim_state["independent"]
            # agent 跑 simulate_st 出现断言违约 → 写入故障台账（source=agent）
            if name == "simulate_st" and not ok:
                viol = data.get("violations") or []
                try:
                    replay.log_faults(replay.agent_violation_rows(task_id, viol))
                except Exception as e:  # noqa: BLE001 - 台账写失败不能影响主流程，但要留痕
                    sys.stderr.write(f"[web] 写故障台账失败：{type(e).__name__}: {e}\n")
        q.put(payload)

    stats: dict = {}

    async def main() -> str:
        cfg = llm.LlmConfig.load(str(ROOT))
        box = build_toolbox(registry.project_dir(task_id), run_plc)  # 锁到当前项目目录（已过白名单）
        ag = agent_mod.build_agent(llm.make_stream_fn(cfg), box, emit, max_turns=20)
        stats["ag"] = ag
        stats["box"] = box
        text_prompt = resolve_prompt(task_id, prompt)
        feat = signal_mod.agent_context()      # 路线B 6.1：可选把趋势特征摘要喂给模型（默认关）
        if feat:
            text_prompt += feat
            q.put({"kind": "signal_ctx", "summary": feat.strip()})
        return await ag.run(text_prompt)

    try:
        meta = task_meta(task_id)
        VIEW_BASE.discard(task_id)
        q.put({"kind": "start", "task": task_id, "label": meta["label"], "inferred": meta["inferred"],
               "prompt": (prompt or "").strip()[:200]})

        fut = asyncio.run_coroutine_threadsafe(main(), LOOP)
        degraded = False
        try:
            text = fut.result(timeout=AGENT_TIMEOUT)
        except TimeoutError:
            fut.cancel()
            degraded = True
            text = ""
            q.put({"kind": "degrade", "message": f"agent 超过 {AGENT_TIMEOUT}s 未完成，已切到该项目最近一次历史记录（录播）"})
        except Exception as exc:  # noqa: BLE001 - 模型/网络错误也要有结论
            fut.cancel()
            raise exc
        ag = stats.get("ag")
        box = stats.get("box")
        secs = round(time.time() - started, 1)
        if box is not None:
            try:
                box.dump_audit(AUDIT)   # 审计真的落盘（run.bat 里提示的就是这个文件）
            except OSError as e:
                sys.stderr.write(f"[web] 写审计文件失败：{e}\n")

        # 真实通过判据：最后代码必须过了校验 + 仿真无违约 + 与点表一致 + 独立判定跑过
        src = LAST_CODE.get(task_id) or registry.agent_source(task_id) or ""
        spec: dict | None = None
        cons_ok = False
        if src:
            try:
                spec = registry.load_spec(task_id)
                cons_ok = bool(points.check_consistency(spec, src).get("ok"))
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 读点表失败，按未通过算：{type(e).__name__}: {e}\n")
        ind = sim_state.get("independent") or {}
        needs_ind = bool(spec and ((spec.get("interlocks") or []) or (spec.get("safety") or [])))
        ind_ok = (not needs_ind) or bool(ind.get("ran"))
        sim_ok = bool(src) and sim_state["validate_ok"] is not False and sim_state["sim_ok"] is True and cons_ok and ind_ok

        if degraded:
            # 录播：只回放上一次"完整跑完"的记录，本次没有结论 —— ok / sim_ok 一律 False
            hist = next((r for r in read_history(200) if r.get("task") == task_id and not r.get("degraded")), None)
            row = {
                "task": task_id, "label": meta["label"],
                "ok": False, "sim_ok": False, "verified": False, "degraded": True,
                "turns": getattr(ag, "turns_used", 0), "tool_calls": getattr(ag, "tool_calls_total", 0),
                "seconds": secs, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "faults": tracker.summary(), "audit": len(getattr(box, "audit", []) or []),
                "tokens": getattr(ag, "usage_total", {}).get("total_tokens", 0),
                "reason": f"agent 超过 {AGENT_TIMEOUT}s 未完成", "replay_of": hist,
            }
            append_history(row)
            last = "通过" if (hist or {}).get("ok") else "未通过"
            q.put({
                "kind": "finish", "ok": False, "sim_ok": False, "verified": False, "degraded": True,
                "turns": row["turns"], "tool_calls": row["tool_calls"], "seconds": secs,
                "text": f"【录播 · 本次未验证】{meta['label']} 上一次完整运行：{last}",
                "faults": row["faults"], "replay_of": hist,
            })
            return

        row = {
            "task": task_id,
            "label": meta["label"],
            "ok": bool(text) and sim_ok,
            "sim_ok": sim_ok,
            "verified": True,
            "independent": ind,
            "consistency_ok": cons_ok,
            "turns": getattr(ag, "turns_used", 0),
            "tool_calls": getattr(ag, "tool_calls_total", 0),
            "seconds": secs,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "faults": faults_summary(tracker, sim_state),
            "audit": len(getattr(box, "audit", []) or []),
            "tokens": getattr(ag, "usage_total", {}),
            "candidate": bool(registry.agent_source(task_id)),
        }
        append_history(row)
        q.put({
            "kind": "finish",
            "ok": row["ok"],
            "sim_ok": sim_ok,
            "verified": True,
            "independent": ind,
            "turns": row["turns"],
            "tool_calls": row["tool_calls"],
            "seconds": secs,
            "text": (text or "")[-1200:],
            "faults": row["faults"],
            "tokens": row["tokens"],
            "candidate": row["candidate"],
        })
    except Exception as exc:  # noqa: BLE001
        q.put({"kind": "fatal", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        q.put(None)


def run_selftest_blocking(q: "queue.Queue[dict]") -> None:
    """离线自检：直接调工具，不经过模型。任何一项失败，finish.ok 就是 False。"""
    try:
        q.put({"kind": "start", "task": "selftest", "label": "离线自检（不联网）"})
        results = selftest.run_checks()
        for r in results:
            q.put({"kind": "check", "name": r["name"], "ok": r["ok"], "detail": r["detail"]})
        bad = selftest.failed(results)
        q.put({
            "kind": "finish",
            "ok": not bad,
            "sim_ok": not bad,
            "verified": True,
            "turns": 0,
            "tool_calls": len(results),
            "seconds": None,
            "text": f"自检完成（离线，未调用模型）：{len(results) - len(bad)}/{len(results)} 项通过"
                    + ("；失败：" + "、".join(r["name"] for r in bad) if bad else ""),
            "faults": {
                "validate_fail": 0, "sim_violations": 0, "sim_fail_runs": 0, "blocked": 0, "tool_errors": 0,
                "detail": [{"kind": "自检失败", "detail": r["name"] + "：" + r["detail"], "tool": "selftest"} for r in bad],
                "tool_avg_ms": {}, "total_faults": len(bad),
            },
        })
    except Exception as exc:  # noqa: BLE001
        q.put({"kind": "fatal", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        q.put(None)
