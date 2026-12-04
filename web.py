"""工业智能体初级（Web 前端）。

    .venv\\Scripts\\python.exe web.py           # http://127.0.0.1:7860
    run.bat --web

项目不再写死：启动时扫描 projects/<id>/{main.st, spec.json}，三道例题只是其中三个项目；
评委拖入 .st 文件会新建项目并由 points.spec_from_st 生成点表草案（标"待确认"）。
点开左侧导航才显示对应面板；顶部控制条独立一行。

零第三方依赖：标准库 http.server + SSE，前端 web/index.html + web/app.js。
"""
from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent as agent_mod  # noqa: E402
import llm  # noqa: E402
import points  # noqa: E402
import registry  # noqa: E402
import replay  # noqa: E402
import run_plc  # noqa: E402
import trend as signal_mod  # noqa: E402  趋势预警（路线B）
import rsi as rsi_mod  # noqa: E402  递归自我改进循环（路线B）
import specgen  # noqa: E402
from tools import build_toolbox  # noqa: E402


def _qs(qs: str) -> dict:
    """解析 query string 并做 URL 解码（中文项目 id 必须解码）。
    """
    from urllib.parse import unquote

    return {unquote(k): unquote(v) for k, v in (p.split("=", 1) for p in qs.split("&") if "=" in p)}


def task_meta(task: str) -> dict:
    """题面与标签统一从 projects/<id>/spec.json 取（prompt 在 spec 里，I/O 行已由点表生成）。"""
    try:
        spec = registry.load_spec(task)
    except FileNotFoundError:
        return {"label": task, "prompt": ""}
    title = spec.get("title") or task
    label = f"{title}" + ("（例题）" if spec.get("builtin") else "")
    return {"label": label, "prompt": spec.get("prompt") or "", "inferred": bool(spec.get("inferred"))}


# 兼容旧名字：有些地方还在用 TASKS[...]
class _Tasks(dict):
    def __getitem__(self, k):  # noqa: D105
        return task_meta(k)

    def __contains__(self, k):  # noqa: D105
        try:
            registry.load_spec(k)
            return True
        except FileNotFoundError:
            return False


TASKS = _Tasks()

# ---- 大模型接口配置：config/llm.json（界面可改）；没配就走 .env / DSH 代理 ----
LLM_JSON = HERE / "config" / "llm.json"
LLM_PRESETS = [
    {"name": "DSH 代理（默认）", "base_url": "http://127.0.0.1:18080", "model": "deepseek-chat", "key": "local"},
    {"name": "DeepSeek 官方", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "key": ""},
    {"name": "通义千问", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen-plus", "key": ""},
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash", "key": ""},
    {"name": "Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k", "key": ""},
    {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "key": ""},
    {"name": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "key": "ollama"},
]


def _llm_public() -> dict:
    try:
        cfg = llm.LlmConfig.load(str(HERE))
        cur = cfg.public()
    except Exception as e:  # noqa: BLE001
        cur = {"has_key": False, "error": str(e)[:120]}
    return {"current": cur, "presets": LLM_PRESETS, "source": "llm.json" if LLM_JSON.exists() else ".env"}

PORT = 7860
HOST = "127.0.0.1"

_LAST_CODE: dict[str, str] = {}
_VIEW_BASE: set[str] = set()  # 「看工程版」：暂不显示候选版
_JOBS: dict[str, dict] = {}  # 题面→草案 的后台生成任务（每个项目最多一个）
_JOBS_LOCK = threading.Lock()

# ---- 常驻事件循环：每个请求新建 loop 会让 httpx 的 AsyncClient 在 loop 关闭后
# ---- 才 GC，触发大量 "Event loop is closed" 噪音。这里复用同一个 loop。
_LOOP = asyncio.new_event_loop()
_LOOP_THREAD = threading.Thread(target=_LOOP.run_forever, daemon=True)
_LOOP_THREAD.start()


def run_async(coro):
    """在常驻 loop 上跑协程并阻塞等待结果。"""
    return asyncio.run_coroutine_threadsafe(coro, _LOOP).result()


def _jsonable(value):
    """事件里的 data 必须能进 JSON。"""
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


HISTORY = HERE / "out" / "history.jsonl"


def append_history(row: dict) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_history(limit: int = 40) -> list[dict]:
    if not HISTORY.exists():
        return []
    rows: list[dict] = []
    for line in HISTORY.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:][::-1]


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
        avg = {
            k: round(sum(v) / len(v)) for k, v in self.tool_ms.items() if v
        }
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


AGENT_TIMEOUT = 240  # 秒：超过就切录播，别让全场等


def run_task_blocking(task_id: str, q: "queue.Queue[dict]") -> None:
    """在一个线程里跑完一道题，把每个 agent 事件塞进队列。

    通过判据（不看模型嘴上说通过）：
      sim_ok = 最后一次 validate_st 成功 且 最后一次 simulate_st 无违约 且 点表与代码一致
      ok     = sim_ok 且 agent 正常收尾（有最终文本）
    超过 AGENT_TIMEOUT 秒：取消本次运行，把该项目最近一次历史记录当"录播"回放，标 degraded。
    """

    tracker = FaultTracker()
    started = time.time()
    sim_state = {"validate_ok": None, "sim_ok": None, "sim_cycles": 0, "violations": [], "src": ""}

    def emit(ev) -> None:
        payload = {"kind": ev.kind, "t": round(time.time() * 1000)}
        for k, v in ev.data.items():
            if k == "content":
                payload["content"] = (v or "")[:4000]
            else:
                payload[k] = _jsonable(v)
        # 记录最后一次 ST 源码，供右侧代码面板显示
        if ev.kind == "tool_call" and ev.data.get("name") in ("validate_st", "simulate_st"):
            src = (ev.data.get("args") or {}).get("source")
            if src:
                _LAST_CODE[task_id] = src
                payload["source"] = src
        if ev.kind == "tool_result":
            tracker.feed(
                ev.kind,
                ev.data.get("name", ""),
                bool(ev.data.get("ok")),
                ev.data,
                ev.data.get("content", ""),
            )
            payload["faults"] = tracker.summary()
            name = ev.data.get("name")
            ok = bool(ev.data.get("ok"))
            data = ev.data.get("data") or {}
            if name == "validate_st":
                sim_state["validate_ok"] = ok
                if ok and _LAST_CODE.get(task_id) != sim_state["src"]:  # 代码又变了，之前的仿真结果作废
                    sim_state["sim_ok"] = None
            elif name == "simulate_st":
                sim_state["sim_ok"] = ok and not (data.get("violations") or [])
                sim_state["src"] = _LAST_CODE.get(task_id)
                sim_state["violations"] = data.get("violations") or []
                sim_state["sim_cycles"] = data.get("cycles") or sim_state["sim_cycles"]
                payload["sim_ok"] = sim_state["sim_ok"]
            # agent 跑 simulate_st 出现断言违约 → 写入故障台账（source=agent）
            if name == "simulate_st" and not ok:
                viol = data.get("violations") or []
                try:
                    replay.log_faults(replay.agent_violation_rows(task_id, viol))
                except Exception:  # noqa: BLE001 - 台账写失败不能影响主流程
                    pass
        q.put(payload)

    stats: dict = {}

    async def main() -> str:
        cfg = llm.LlmConfig.load(str(HERE))
        box = build_toolbox(registry.PROJECTS_DIR / task_id, run_plc)  # 锁到当前项目目录
        ag = agent_mod.build_agent(llm.make_stream_fn(cfg), box, emit, max_turns=20)
        stats["ag"] = ag
        stats["box"] = box
        prompt = task_meta(task_id)["prompt"]
        feat = signal_mod.agent_context()      # 路线B 6.1：可选把趋势特征摘要喂给模型（默认关）
        if feat:
            prompt += feat
            q.put({"kind": "signal_ctx", "summary": feat.strip()})
        return await ag.run(prompt)

    try:
        meta = task_meta(task_id)
        _VIEW_BASE.discard(task_id)
        q.put({"kind": "start", "task": task_id, "label": meta["label"], "inferred": meta["inferred"]})

        fut = asyncio.run_coroutine_threadsafe(main(), _LOOP)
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

        # 真实通过判据：最后代码必须过了校验 + 仿真无违约 + 与点表一致
        src = _LAST_CODE.get(task_id) or registry.agent_source(task_id) or ""
        cons_ok = True
        if src:
            try:
                cons_ok = bool(points.check_consistency(registry.load_spec(task_id), src).get("ok"))
            except Exception:  # noqa: BLE001
                cons_ok = False
        sim_ok = bool(src) and sim_state["validate_ok"] is not False and sim_state["sim_ok"] is True and cons_ok
        if degraded:
            hist = next((r for r in read_history(200) if r.get("task") == task_id), None)
            row = {
                "task": task_id, "label": meta["label"], "ok": bool(hist and hist.get("ok")),
                "sim_ok": bool(hist and hist.get("sim_ok")), "turns": getattr(ag, "turns_used", 0),
                "tool_calls": getattr(ag, "tool_calls_total", 0), "seconds": secs,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"), "faults": tracker.summary(),
                "audit": len(getattr(box, "audit", []) or []), "tokens": getattr(ag, "usage_total", {}).get("total_tokens", 0),
                "degraded": True, "replay_of": hist,
            }
            append_history(row)
            q.put({"kind": "finish", "ok": row["ok"], "sim_ok": row["sim_ok"], "turns": row["turns"], "tool_calls": row["tool_calls"],
                   "seconds": secs, "text": "【录播】" + ((hist or {}).get("label") or "") + " 最近一次：" + ("通过" if row["ok"] else "未通过"),
                   "faults": row["faults"], "degraded": True, "replay_of": hist})
            return

        row = {
            "task": task_id,
            "label": meta["label"],
            "ok": bool(text) and sim_ok,
            "sim_ok": sim_ok,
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
        q.put(
            {
                "kind": "finish",
                "ok": row["ok"],
                "sim_ok": sim_ok,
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
        q.put(None)


def faults_summary(tracker: "FaultTracker", sim_state: dict) -> dict:
    s = tracker.summary()
    s["sim_ok"] = sim_state["sim_ok"]
    s["last_violations"] = (sim_state["violations"] or [])[:5]
    return s


def run_selftest_blocking(q: "queue.Queue[dict]") -> None:
    """离线自检：直接调工具，不经过模型。"""
    try:
        box = build_toolbox(HERE / "projects", run_plc)
        q.put({"kind": "start", "task": "selftest", "label": "离线自检（8 项）"})

        def step(name: str, ok: bool, detail: str = "") -> None:
            q.put({"kind": "check", "name": name, "ok": ok, "detail": detail})

        import llvmlite  # noqa: F401

        step("编译器 plc.exe", box.plc_exe.exists(), str(box.plc_exe.name))
        step("llvmlite", True, "JIT 可用")
        names = [s["function"]["name"] for s in box.schemas()]
        step("工具集", len(names) == 6, ", ".join(names))

        good = "PROGRAM Main\nVAR\n Start : BOOL;\n Motor : BOOL;\nEND_VAR\n Motor := Start;\nEND_PROGRAM"
        bad = "PROGRAM Main\nVAR\n Start : BOOL;\nEND_VAR\n Start :=\nEND_PROGRAM"
        r1 = box.call("validate_st", {"source": good})
        step("正确代码校验", r1.ok, "PASS")
        r2 = box.call("validate_st", {"source": bad})
        step("错误代码应失败", not r2.ok, (r2.content or "")[:120])
        _LAST_CODE["selftest"] = good
        q.put({"kind": "tool_call", "name": "validate_st", "args": {"source": good}, "source": good, "t": 0})

        sim = box.call(
            "simulate_st",
            {
                "source": good,
                "cycles": 6,
                "inputs": {"2": {"Start": 1}, "3": {"Start": 0}, "5": {"Start": 0}},
                "expect": {"2": {"Motor": 1}},
            },
        )
        step("布尔联锁仿真", sim.ok, (sim.content or "").split("\n")[0])
        q.put(
            {
                "kind": "tool_result",
                "name": "simulate_st",
                "ok": sim.ok,
                "ms": 0,
                "content": sim.content,
                "data": _jsonable(sim.data),
                "t": 0,
            }
        )

        escape = box.call("save_file", {"name": "..\\..\\escape.st", "source": good})
        step("越界路径拦截", not escape.ok, (escape.content or "")[:80])

        q.put({"kind": "finish", "ok": True, "turns": 0, "tool_calls": 3, "seconds": None, "text": "自检完成（离线，未调用模型）"})
    except Exception as exc:  # noqa: BLE001
        q.put({"kind": "fatal", "message": f"{type(exc).__name__}: {exc}"})
    finally:
        q.put(None)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        sys.stderr.write(f"[web] {fmt % args}\n")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            html = (HERE / "web" / "index.html").read_bytes()
            self._send(200, html, "text/html; charset=utf-8")
            return
        if path in ("/app.js",):
            js = (HERE / "web" / "app.js").read_bytes()
            self._send(200, js, "application/javascript; charset=utf-8")
            return
        if path == "/api/run":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            params = _qs(qs)
            task = params.get("task", "q1")
            self._stream(task)
            return
        if path == "/api/history":
            rows = read_history(40)
            body = json.dumps({"rows": rows}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/stats":
            rows = read_history(200)
            total = len(rows)
            passed = sum(1 for r in rows if r.get("ok"))
            by_task: dict[str, dict] = {}
            for r in rows:
                k = r.get("task", "?")
                s = by_task.setdefault(k, {"runs": 0, "pass": 0, "secs": [], "turns": [], "tools": [], "faults": 0})
                s["runs"] += 1
                if r.get("ok"):
                    s["pass"] += 1
                s["secs"].append(r.get("seconds") or 0)
                s["turns"].append(r.get("turns") or 0)
                s["tools"].append(r.get("tool_calls") or 0)
                s["faults"] += (r.get("faults") or {}).get("total_faults", 0)
            for k, s in by_task.items():
                n = s["runs"] or 1
                s["avg_secs"] = round(sum(s["secs"]) / n, 1)
                s["avg_turns"] = round(sum(s["turns"]) / n, 1)
                s["avg_tools"] = round(sum(s["tools"]) / n, 1)
                s.pop("secs"); s.pop("turns"); s.pop("tools")
            body = json.dumps(
                {"total": total, "passed": passed, "by_task": by_task},
                ensure_ascii=False,
            ).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/projects":
            body = json.dumps({"projects": registry.list_projects()}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/llm/config":
            body = json.dumps(_llm_public(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/draft/status":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            pid = _qs(qs).get("id", "")
            with _JOBS_LOCK:
                job = dict(_JOBS.get(pid) or {})
            running = bool(job) and not job.get("done") and not job.get("cancelled")
            body = json.dumps({
                "running": running, "cancelled": bool(job.get("cancelled")) and not job.get("done"),
                "elapsed": round(time.time() - job["t0"], 1) if job else 0,
                "done": bool(job.get("done")), "error": job.get("error"),
                "draft": job.get("draft"), "diff": job.get("diff"),
            }, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/draft":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            pid = _qs(qs).get("id", "")
            try:
                cur = registry.load_spec(pid)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown project"}', "application/json; charset=utf-8")
                return
            draft = registry.load_draft(pid)
            body = json.dumps({
                "id": pid, "task_text": registry.load_task_text(pid), "draft": draft,
                "diff": specgen.diff_sections(cur, draft) if draft else None,
                "has_spec_bak": (registry.PROJECTS_DIR / pid / "spec.json.bak").exists(),
            }, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/points":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            task = _qs(qs).get("task", "q1")
            try:
                spec = registry.load_spec(task)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown task"}', "application/json; charset=utf-8")
                return
            src = _LAST_CODE.get(task) or registry.load_source(task)
            demo = replay.DEMO.get(task) or spec.get("demo") or {"cycles": 200, "injections": {}}
            body = json.dumps(
                {
                    **spec,
                    "consistency": points.check_consistency(spec, src),
                    "code_source": "agent" if _LAST_CODE.get(task) else "project",
                    "demo": demo,
                    "fault_rows": replay.read_faults(task, 50),
                    "has_spec_bak": (registry.PROJECTS_DIR / task / "spec.json.bak").exists(),
                    "has_tests": bool(spec.get("tests")),
                    "test_results": registry.load_test_results(task),
                    "spec_hash": registry.spec_hash(spec),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/code":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            task = _qs(qs).get("task", "q1")
            try:
                cand = None if task in _VIEW_BASE else (_LAST_CODE.get(task) or registry.agent_source(task))
                base = registry.load_source(task)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown task"}', "application/json; charset=utf-8")
                return
            src = cand or base
            body = json.dumps(
                {
                    "task": task, "source": src, "code_source": "agent" if cand else "project",
                    "base": base if cand else None, "has_backup": (registry.PROJECTS_DIR / task / "main.st.bak").exists(),
                    "builtin": bool(registry.load_spec(task).get("builtin")),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/faults":
            qs = self.path.split("?", 1)[1] if "?" in self.path else ""
            params = _qs(qs)
            task = params.get("task") or None
            limit = int(params.get("limit", "200"))
            body = json.dumps({"rows": replay.read_faults(task, limit)}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        # ---- 趋势预警（路线B）：纯计算接口，不调模型、不碰 PLC 主链路 ----
        if path == "/api/signal/datasets":
            body = json.dumps(
                {"datasets": [{"kind": k, **v} for k, v in signal_mod.DATASETS.items()],
                 "points": signal_mod.POINTS, "sample_s": signal_mod.SAMPLE_S,
                 "frames": {k: signal_mod.load_dataset(k) for k in signal_mod.DATASETS},
                 "harness": {k: v for k, v in signal_mod.current_harness().items() if k != "templates"},
                 "kept_rounds": rsi_mod.public_state()["kept_rounds"],
                 "inject": signal_mod.INJECT_ENABLED},
                ensure_ascii=False,
            ).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/signal/scan":
            body = json.dumps({"rows": signal_mod.scan_params(), "confirm_rows": signal_mod.scan_confirm()},
                              ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/rsi/state":
            body = json.dumps(rsi_mod.public_state(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        self._send(404, b'{"error":"not found"}', "application/json")

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except (ValueError, json.JSONDecodeError):
            self._send(400, b'{"error":"bad json"}', "application/json; charset=utf-8")
            return
        if path == "/api/replay":
            self._replay(req)
            return
        # ---- 趋势预警（路线B）----
        if path == "/api/signal/analyze":
            kind = str(req.get("dataset") or "failure")
            if kind not in signal_mod.DATASETS:
                self._send(400, json.dumps({"error": f"unknown dataset {kind}"}).encode(), "application/json; charset=utf-8")
                return
            try:
                cursor = int(req.get("cursor", 0))
            except (TypeError, ValueError):
                cursor = 0
            res = signal_mod.analyze(kind, cursor)
            res.pop("frames", None)          # 整段原始帧走 /api/signal/datasets 一次性拉，这里只回特征
            body = json.dumps(res, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/signal/inject":
            signal_mod.INJECT_ENABLED = bool(req.get("on"))
            body = json.dumps({"inject": signal_mod.INJECT_ENABLED}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        # ---- 递归自我改进（路线B RSI）----
        if path == "/api/rsi/start":
            try:
                rounds = max(1, min(10, int(req.get("rounds", 6))))
            except (TypeError, ValueError):
                rounds = 6
            body = json.dumps(rsi_mod.start(rounds, str(req.get("from", "naive"))), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/rsi/reset":
            body = json.dumps(rsi_mod.reset(), ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/faults/clear":
            task = req.get("task") or None
            body = json.dumps({"removed": replay.clear_faults(task)}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/code/reset":
            task = req.get("task") or ""
            _LAST_CODE.pop(task, None)
            if req.get("view") == "base":
                _VIEW_BASE.add(task)  # 只看不删候选版
            body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/llm/config":
            # 保存：{name, base_url, model, api_key?, temperature?, max_tokens?}；api_key 为 "••••****" 或空表示沿用
            cur = {}
            if LLM_JSON.exists():
                try:
                    cur = json.loads(LLM_JSON.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    cur = {}
            new = {k: req.get(k, cur.get(k)) for k in ("name", "base_url", "model", "temperature", "max_tokens")}
            key = (req.get("api_key") or "").strip()
            if key and not key.startswith("••••"):
                new["api_key"] = key
            elif cur.get("api_key"):
                new["api_key"] = cur["api_key"]
            else:
                try:
                    new["api_key"] = llm.LlmConfig.from_env(str(HERE / ".env")).api_key
                except RuntimeError:
                    new["api_key"] = ""
            if not (new.get("base_url") and new.get("model")):
                self._send(400, b'{"error":"base_url and model required"}', "application/json; charset=utf-8")
                return
            LLM_JSON.parent.mkdir(exist_ok=True)
            LLM_JSON.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
            body = json.dumps({"ok": True, **_llm_public()}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/llm/config/reset":
            LLM_JSON.unlink(missing_ok=True)
            body = json.dumps({"ok": True, **_llm_public()}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/llm/test":
            try:
                cfg = llm.LlmConfig.load(str(HERE))
                r = llm.test_connection(cfg)
            except Exception as e:  # noqa: BLE001
                r = {"ok": False, "error": str(e)[:160]}
            body = json.dumps(r, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/task/save":
            pid = req.get("id") or ""
            try:
                registry.load_source(pid)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown project"}', "application/json; charset=utf-8")
                return
            text = (req.get("text") or "").strip()
            if not text:
                self._send(400, json.dumps({"error": "题面为空"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            registry.save_task_text(pid, text)
            body = json.dumps({"ok": True, "id": pid}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/draft/start":
            # 题面 → LLM 结构化草案：后台线程跑，前端轮询 /api/spec/draft/status，可取消
            pid = req.get("id") or ""
            try:
                src = registry.load_source(pid)
                cur = registry.load_spec(pid)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown project"}', "application/json; charset=utf-8")
                return
            text = (req.get("text") or "").strip() or registry.load_task_text(pid)
            if not text:
                self._send(400, json.dumps({"error": "没有题面：请在弹窗里粘贴题面文字"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            if (req.get("text") or "").strip():
                registry.save_task_text(pid, req["text"])
            with _JOBS_LOCK:
                old = _JOBS.get(pid)
                if old and not old.get("done"):
                    self._send(409, json.dumps({"error": "这个项目正在生成，等它完成或先取消"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                    return
                job = {"pid": pid, "t0": time.time(), "done": False, "cancelled": False, "draft": None, "error": None}
                _JOBS[pid] = job

            def _work(job=job, pid=pid, text=text, src=src, cur=cur):
                try:
                    draft = specgen.draft_from_task(text, src, cur)
                    if job["cancelled"]:
                        return
                    registry.save_draft(pid, draft)
                    job["draft"] = draft
                    job["diff"] = specgen.diff_sections(cur, draft)
                except Exception as e:  # noqa: BLE001 - 模型/JSON 错误原样回给界面
                    job["error"] = f"{type(e).__name__}: {str(e)[:300]}"
                finally:
                    job["done"] = True

            threading.Thread(target=_work, daemon=True).start()
            body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/draft/cancel":
            pid = req.get("id") or ""
            with _JOBS_LOCK:
                job = _JOBS.get(pid)
                if job and not job.get("done"):
                    job["cancelled"] = True
            body = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/draft/clear":
            pid = req.get("id") or ""
            registry.clear_draft(pid)
            self._send(200, b'{"ok":true}', "application/json; charset=utf-8")
            return
        if path == "/api/tests/run":
            # 试跑用例（草案里的或 spec 里的）+ 变异自检；不写任何文件
            pid = req.get("id") or ""
            # 跑哪份代码：agent 候选版（agent.st，重启后也在）> 工程版
            try:
                cand = registry.agent_source(pid)
                src = cand or registry.load_source(pid)
                spec = registry.load_spec(pid)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown project"}', "application/json; charset=utf-8")
                return
            tests = req.get("tests") or spec.get("tests") or []
            try:
                res = specgen.run_tests(src, tests, spec)
                cov = specgen.coverage(res, spec)
                rec = registry.save_test_results(pid, res, cov, "agent" if cand else "project", spec)
            except Exception as e:  # noqa: BLE001
                self._send(500, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            body = json.dumps({"ok": True, "results": res, "coverage": cov, "at": rec["at"]}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/tests/clear":
            pid = req.get("id") or ""
            (registry.PROJECTS_DIR / pid / "tests.last.json").unlink(missing_ok=True)
            self._send(200, b'{"ok":true}', "application/json; charset=utf-8")
            return
        if path == "/api/spec/restore":
            pid = req.get("id") or ""
            try:
                saved = registry.restore_spec(pid)
            except FileNotFoundError as e:
                self._send(404, json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            body = json.dumps({"ok": True, "spec": saved, "id": pid}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/spec/apply":
            # 逐项确认后：把勾选的行合并进 spec.json（save_spec 内部先留 spec.json.bak）
            pid = req.get("id") or ""
            draft = registry.load_draft(pid)
            if not draft:
                self._send(404, json.dumps({"error": "没有草案"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            try:
                cur = registry.load_spec(pid)
                new = specgen.apply_sections(cur, draft, req.get("accept") or {})
                # 点表变了要重新和 ST 核对一遍，缺的报出来
                chk = points.check_consistency(new, registry.load_source(pid))
                saved = registry.save_spec(pid, new)
                saved["consistency"] = chk
            except ValueError as e:  # 勾了不能用的联锁
                self._send(400, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            except Exception as e:  # noqa: BLE001
                self._send(500, json.dumps({"error": str(e)[:300]}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            body = json.dumps({"ok": True, "spec": saved, "id": pid}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/import":
            # 拖拽导入：{name?, filename?, content}
            content = req.get("content") or ""
            check = registry.validate_st(content)
            if not check["ok"]:
                body = json.dumps({"error": "；".join(check["issues"]), "issues": check["issues"]}, ensure_ascii=False)
                self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")
                return
            info = registry.create_project(req.get("name"), req.get("filename"), content)
            body = json.dumps({"ok": True, **info, "projects": registry.list_projects()}, ensure_ascii=False)
            self._send(200, body.encode("utf-8"), "application/json; charset=utf-8")
            return
        if path == "/api/spec/save":
            # 把界面里改过的点表/步序/联锁写回 projects/<id>/spec.json（= 用户确认）
            pid = req.get("id") or ""
            spec = req.get("spec") or {}
            if not pid or not spec:
                self._send(400, b'{"error":"id and spec required"}', "application/json; charset=utf-8")
                return
            # 安全规则的写法/变量在保存前就校验，别等回放时才发现永远触发不到
            bad = []
            stvars = points.parse_st_vars(registry.load_source(pid))
            for r in spec.get("safety") or []:
                p = points.parse_safety(r.get("rule", ""))
                if not p:
                    bad.append(f"「{r.get('name')}」写法不对")
                elif [v for v, _ in p[0] if v not in stvars]:
                    bad.append(f"「{r.get('name')}」变量不在 ST 里")
            if bad:
                self._send(400, json.dumps({"error": "安全规则有问题：" + "；".join(bad)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            try:
                registry.save_spec(pid, spec)
                saved = registry.load_spec(pid)  # 回给界面的就是文件里的那份
            except Exception as e:  # noqa: BLE001
                self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            body = json.dumps({"ok": True, "id": pid, "inferred": bool(saved.get("inferred")), "spec": saved}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/api/code/save":
            # 人在代码页手改后写回 main.st；例题不允许覆盖（例题的修改走 agent.st 候选版）
            pid = req.get("id") or req.get("task") or ""
            source = req.get("source") or ""
            try:
                spec = registry.load_spec(pid)
                base = registry.load_source(pid)
            except FileNotFoundError:
                self._send(404, b'{"error":"unknown project"}', "application/json; charset=utf-8")
                return
            if spec.get("builtin"):
                self._send(403, json.dumps({"error": "例题不允许直接覆盖；可让 agent 生成候选版再接受"}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            if source.strip() and source.strip() != base.strip():
                registry.save_source(pid, source)  # 内部留 main.st.bak
            _LAST_CODE.pop(pid, None)
            body = json.dumps({"ok": True, "id": pid}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        for act in ("accept", "rollback", "restore"):
            if path == "/api/code/" + act:
                pid = req.get("id") or req.get("task") or ""
                try:
                    fn = {"accept": registry.accept_agent_code, "rollback": registry.rollback_agent_code, "restore": registry.restore_backup}[act]
                    r = fn(pid)
                except FileNotFoundError as e:
                    self._send(404, json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                    return
                _LAST_CODE.pop(pid, None)
                _VIEW_BASE.discard(pid)
                body = json.dumps(r, ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
                return
        if path == "/api/project/delete":
            pid = req.get("id") or ""
            try:
                ok = registry.delete_project(pid)
            except PermissionError as e:
                self._send(403, json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
                return
            if ok:
                replay.clear_faults(pid)  # 项目没了，台账里它的记录也一起清，别留旧账
            body = json.dumps({"ok": ok, "projects": registry.list_projects()}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        self._send(404, b'{"error":"not found"}', "application/json")

    def _replay(self, req: dict) -> None:
        """手操台 / 回放：{task, cycles, injections, code?} → trace + 汇总，并落故障台账。"""
        task = req.get("task", "q1")
        try:
            registry.load_spec(task)
        except FileNotFoundError:
            self._send(404, b'{"error":"unknown task"}', "application/json; charset=utf-8")
            return
        cycles = max(1, min(int(req.get("cycles") or 600), 5000))
        code = req.get("code") or _LAST_CODE.get(task) or registry.load_source(task)
        try:
            r = replay.run(task, code, cycles, req.get("injections") or {})
        except Exception as e:  # noqa: BLE001 - 编译错误/注入错误都回给前端显示
            body = json.dumps({"error": str(e)[:2000]}, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")  # 走 200，前端按 error 字段处理
            return
        try:
            r["logged"] = replay.log_faults(replay.rows_from_summary(task, r["summary"]))
        except Exception:  # noqa: BLE001
            r["logged"] = 0
        body = json.dumps(r, ensure_ascii=False).encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8")

    def _stream(self, task: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        q: "queue.Queue[dict]" = queue.Queue()
        started = time.perf_counter()

        if task == "selftest":
            t = threading.Thread(target=run_selftest_blocking, args=(q,), daemon=True)
        elif task in TASKS:
            t = threading.Thread(target=run_task_blocking, args=(task, q), daemon=True)
        else:
            self.wfile.write(b'data: {"kind":"fatal","message":"unknown task"}\n\n')
            return
        t.start()

        try:
            while True:
                try:
                    item = q.get(timeout=5)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break
                if item.get("kind") == "finish":
                    item["seconds"] = round(time.perf_counter() - started, 1)
                    item["source"] = _LAST_CODE.get(task, "")
                self.wfile.write(("data: " + json.dumps(item, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def main() -> int:
    port = PORT
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
    srv = ThreadingHTTPServer((HOST, port), Handler)
    print(f"工业智能体初级: http://{HOST}:{port}")
    print("Ctrl+C 退出")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())