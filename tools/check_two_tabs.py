"""阶段 5-L：真实双标签页并发测试（两个 EventSource 并行跑同一项目）。

与 tools/check_sandbox.py 的线程并发不同，这里走完整的 HTTP + SSE 路径：
    标签页 A → POST /api/run/ticket → EventSource /api/run?session=sA
    标签页 B → POST /api/run/ticket → EventSource /api/run?session=sB

真实浏览器里两个标签页的差异：
  1. sessionStorage 各自独立 → session id 不同
  2. 两条 SSE 流同时开着，服务端是两个线程
  3. 两者都会回写 projects/<id>/agent.st（跨 session 共享文件）

用 stub LLM 让两边的候选版内容不同，这样能验证有没有互相覆盖。
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


# ---------------------------------------------------------------- stub -----
# stub LLM 按 session 决定候选版内容 —— 这样两个标签页的 agent.st 不同，
# 能验证有没有互相覆盖。session 从调用栈里取（runner 把它传进 run_task_blocking）。
STUB_SOURCE = '''
import inspect
import os
import sys
from pathlib import Path

# 本文件写在 out/ 下，仓库根是上一级 —— 必须插仓库根才能 import webapp
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import webapp.runner as R
import llm as _llm


class _Cfg:
    base_url = "http://stub"
    api_key = "stub"
    model = "stub"
    temperature = 0.0
    max_tokens = 100
    name = "stub"


def _session_of():
    """找 runner 传进来的 session_id。

    run_task_blocking 的参数名是 session_id，但 sandbox 已经把 work_dir 换掉，
    栈里可能拿不到。改从 webapp.state 的 _LAST_CODE 键反推不可靠 ——
    最稳的办法：runner 在 q.put start 事件里带了 session，这里用全局变量
    记录最近一次调用的 session（stub 是单进程的，两条流分属两个线程，
    用 threading.local 按线程记）。
    """
    return getattr(_TLS, "session", "unknown")


import threading as _th
_TLS = _th.local()


class _Stub:
    """桩 LLM：每个线程用不同 TAG，候选版内容就不同。

    不用 session_id —— run_task_blocking 是位置传参，栈里 f_locals 可能拿不到
    那个名字。改用线程序号：两条 SSE 流是两个线程，序号不同就够验证「没互相覆盖」。
    """

    _counter = [0]
    _lock = _th.Lock()

    def __init__(self):
        self.turns_used = 1
        self.tool_calls_total = 1
        self.usage_total = {"total_tokens": 10}

    def __call__(self, messages, tools=None):
        from llm import StreamDone, ToolCallRequest
        with _Stub._lock:
            _Stub._counter[0] += 1
            tag = f"T{_Stub._counter[0]}"

        async def gen():
            src = ("PROGRAM Main\\nVAR\\n  x : INT;\\nEND_VAR\\n"
                   f"  x := {tag};\\nEND_PROGRAM\\n")
            yield StreamDone(text="写好了", tool_calls=[
                ToolCallRequest(id="c1", name="save_file",
                                arguments={"name": "agent.st", "source": src})],
                usage={"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10})
        return gen()


# 探针：patch Sandbox.destroy，报告每次调用
import webapp.sandbox as _SB
_orig_destroy = _SB.Sandbox.destroy
def _traced_destroy(self):
    ok = _orig_destroy(self)
    print(f"[stub] destroy {self.path.name} -> {ok} exists={self.path.exists()}", flush=True)
    return ok
_SB.Sandbox.destroy = _traced_destroy

_orig_archive = _SB.Sandbox.archive
def _traced_archive(self, rel, archive_dir=None):
    r = _orig_archive(self, rel, archive_dir)
    print(f"[stub] archive {rel} -> {r}", flush=True)
    return r
_SB.Sandbox.archive = _traced_archive


_llm.LlmConfig.load = staticmethod(lambda _r: _Cfg())
_llm.make_stream_fn = lambda _cfg: _Stub()
R.llm = _llm

import webapp.server as S
S.main()
'''


def start_server(port: int) -> tuple[subprocess.Popen, Path, Path]:
    """起一个带 stub LLM 的服务实例。返回 (进程, 日志, stub 路径)。"""
    stub = ROOT / "out" / "_stub_tabs.py"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(STUB_SOURCE, encoding="utf-8")
    log = ROOT / "out" / "tab-shared.log"
    lf = log.open("w", encoding="utf-8", buffering=1)
    env = dict(os.environ)
    env["DSH_AUTH"] = "off"
    p = subprocess.Popen([PY, "-u", str(stub), f"--port={port}"],
                         cwd=str(ROOT), stdout=lf, stderr=subprocess.STDOUT, env=env)
    return p, log, stub


def get(base: str, path: str, timeout: float = 20):
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def post(base: str, path: str, body: dict, token: str, timeout: float = 30):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-CSRF-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, str(e)


def wait_up(base: str, timeout: float = 40) -> str:
    t0 = time.time()
    while time.time() - t0 < timeout:
        st, _ = get(base, "/api/auth/status", timeout=5)
        if st == 200:
            break
        time.sleep(0.3)
    import re
    st, html = get(base, "/")
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html or "")
    return m.group(1) if m else ""


def read_sse(base: str, task: str, ticket: str, session: str,
             out: "queue.Queue", tag: str, timeout: float = 120) -> None:
    """像浏览器一样读 EventSource 直到流结束。"""
    url = (f"{base}/api/run?task={task}&ticket={ticket}"
           f"&direction=plc&session={session}")
    events: list[dict] = []
    try:
        req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                events.append(ev)
                if ev.get("kind") in ("finish", "fatal"):
                    break
    except Exception as e:  # noqa: BLE001
        out.put({"tag": tag, "error": f"{type(e).__name__}: {e}", "events": events})
        return
    out.put({"tag": tag, "error": None, "events": events})


def main() -> int:
    task = "q1"
    cand = ROOT / "projects" / task / "agent.st"
    bak = ROOT / "projects" / task / "agent.prev.st.bak"
    main_before = (ROOT / "projects" / task / "main.st").read_text(encoding="utf-8")

    for p in (cand, bak):
        if p.exists():
            p.unlink()
    # 沙箱必须先清干净 —— 上一轮失败运行留下的残留不是本次的产物，
    # 会让「沙箱都销毁」这条断言误报。
    shutil.rmtree(ROOT / "out" / "sandbox", ignore_errors=True)
    shutil.rmtree(ROOT / "out" / "tenants", ignore_errors=True)
    runs = ROOT / "out" / "runs"
    if runs.exists():
        shutil.rmtree(runs, ignore_errors=True)
    print(f"  测试前清理：沙箱已清空、候选版已删、归档已清")

    procs: list[subprocess.Popen] = []
    stubs: list[Path] = []
    logs: list[Path] = []
    try:
        # 两个标签页连同一个服务 —— 所以只起一个服务实例，
        # stub 按 session 决定候选版内容。
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        p, log, stub = start_server(port)
        procs.append(p); stubs.append(stub); logs.append(log)
        token = wait_up(base)
        check("服务起来了（拿到 CSRF token）", bool(token), f"token={token[:12]}...")
        if not token:
            # 服务起不来时保留日志，否则没法定位
            print("\n=== 服务日志 ===")
            try:
                print(log.read_text(encoding="utf-8", errors="replace")[-2500:])
            except OSError as e:
                print(f"  读不到日志：{e}")
            raise RuntimeError("服务没起来，保留日志后退出")

        # ---------- 1. 两个标签页各拿 ticket ----------
        st_a, body_a = post(base, "/api/run/ticket", {}, token)
        st_b, body_b = post(base, "/api/run/ticket", {}, token)
        ta = json.loads(body_a).get("ticket") if st_a == 200 else ""
        tb = json.loads(body_b).get("ticket") if st_b == 200 else ""
        check("两个标签页都拿到 ticket", bool(ta and tb), f"A={bool(ta)} B={bool(tb)}")

        # ---------- 2. 两条 SSE 流并行 ----------
        out: "queue.Queue" = queue.Queue()
        sess_a, sess_b = "tabA-1111", "tabB-2222"
        th_a = threading.Thread(target=read_sse,
                                args=(base, task, ta, sess_a, out, "A"), daemon=True)
        th_b = threading.Thread(target=read_sse,
                                args=(base, task, tb, sess_b, out, "B"), daemon=True)
        th_a.start(); time.sleep(0.3); th_b.start()
        th_a.join(timeout=150); th_b.join(timeout=150)

        res = {}
        while not out.empty():
            r = out.get()
            res[r["tag"]] = r

        check("两条 SSE 流都结束", set(res) == {"A", "B"}, f"{sorted(res)}")
        for t in ("A", "B"):
            r = res.get(t) or {}
            check(f"标签页 {t} 无连接错误", r.get("error") is None, f"{r.get('error')}")
            kinds = [e.get("kind") for e in (r.get("events") or [])]
            check(f"标签页 {t} 收到 finish", "finish" in kinds, f"{kinds[-4:]}")

        # ---------- 3. 候选版不互相覆盖 ----------
        # 两条流都完成后，agent.st 只能是其中一方的（last-write-wins），
        # 但两个归档里必须各自完整 —— 验证没丢。
        # 同样等归档稳定（finally 里的归档在 finish 之后才跑完）。
        deadline = time.time() + 30
        arch: list[Path] = []
        while time.time() < deadline:
            arch = sorted(runs.glob("*/agent.st")) if runs.exists() else []
            if len(arch) >= 2:
                break
            time.sleep(0.5)
        contents = [p.read_text(encoding="utf-8") for p in arch]
        # 两条流的候选版内容必须不同（stub 按线程序号给不同 TAG）
        distinct = {c.split("x := ")[1].split(";")[0] for c in contents
                    if "x := " in c}
        check("两个标签页的候选版都归档了", len(arch) >= 2 and len(distinct) >= 2,
              f"归档 {len(arch)} 份，不同 TAG {len(distinct)} 个：{sorted(distinct)}")
        check("归档内容各自完整（没互相覆盖）",
              all("PROGRAM Main" in c and "END_PROGRAM" in c for c in contents),
              f"{[c[:40] for c in contents]}")

        # ---------- 4. 沙箱全部销毁 ----------
        # 时序：SSE 的 finish 事件在 destroy 之前 put（finally 里先 destroy 再 q.put(None)），
        # 但 destroy 是删整个目录，需要时间。读到 finish 后立刻断言会误报残留。
        # 等沙箱清空（最多 30 秒）再断言。
        sb = ROOT / "out" / "sandbox"
        deadline = time.time() + 30
        left = []
        while time.time() < deadline:
            left = [d.name for d in sb.iterdir()] if sb.exists() else []
            if not left:
                break
            time.sleep(0.5)
        if left:
            print("\n=== 服务日志（定位沙箱残留）===")
            try:
                tail = log.read_text(encoding="utf-8", errors="replace")
                for ln in tail.splitlines()[-30:]:
                    print("  " + str(ln)[:200])
            except Exception as e:  # noqa: BLE001
                print(f"  读不到日志：{e}")
        check("两个标签页的沙箱都销毁", not left, f"残留 {left}")

        # ---------- 5. agent.st 回写（只有最新完成的才写） ----------
        check("agent.st 已回写（接受流程入口）",
              cand.is_file() and "PROGRAM Main" in cand.read_text(encoding="utf-8"),
              f"exists={cand.is_file()}")

        # ---------- 6. main.st 不被污染 ----------
        check("main.st 未被改动",
              (ROOT / "projects" / task / "main.st").read_text(encoding="utf-8") == main_before)

        # ---------- 7. session 状态隔离（服务还在跑）----------
        st, body = get(base, f"/api/code?task={task}&session={sess_a}")
        check("标签页 A 能读自己的代码状态", st == 200, f"{st}")
        st, body = get(base, f"/api/code?task={task}&session={sess_b}")
        check("标签页 B 能读自己的代码状态", st == 200, f"{st}")

        # ---------- 8. 两个标签页各自的运行记录 ----------
        st, body = get(base, f"/api/runs?session={sess_a}")
        runs_a = json.loads(body).get("runs", []) if st == 200 else []
        check("运行记录可查", st == 200, f"{st} n={len(runs_a)}")

        # ---------- 9. 主动停服务，再看一次 —— 优雅关闭不应该留残留 ----------
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
        procs.clear()
        left2 = [d.name for d in sb.iterdir()] if sb.exists() else []
        check("优雅关闭后没有新残留", not left2, f"残留 {left2}")
    finally:
        # 优雅关闭：先 terminate（SIGTERM）让 daemon 线程跑完 finally，
        # 再用 taskkill 兜底。直接 taskkill /F 会强杀 daemon 线程，
        # finally 不执行 → 沙箱残留 —— 那是测试造出来的假象，不是生产 bug。
        for p in procs:
            p.terminate()
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
        for s in stubs:
            s.unlink(missing_ok=True)
        for p in (cand, bak):
            if p.exists():
                p.unlink()
        shutil.rmtree(ROOT / "out" / "sandbox", ignore_errors=True)
        shutil.rmtree(ROOT / "out" / "tenants", ignore_errors=True)
        if runs.exists():
            for d in runs.iterdir():
                if d.is_dir() and d.name.startswith("q1-"):
                    shutil.rmtree(d, ignore_errors=True)
        # 日志最后删（子进程可能还占着句柄）。
        # 失败时保留 —— 否则没法定位。
        time.sleep(0.5)
        if fails:
            print(f"  （失败：保留日志 {[str(lg) for lg in logs]}）")
        else:
            for lg in logs:
                try:
                    lg.unlink(missing_ok=True)
                except OSError:
                    pass

    print("=" * 68)
    if fails:
        print(f"双标签页验收 FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("双标签页验收 OK：两条 SSE 并行不串、候选版各自归档、沙箱都销毁")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
