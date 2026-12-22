#!/usr/bin/env python
"""端到端验收：真起 HTTP 服务，按真实协议走一遍。

检查：
  1. Host 白名单（DNS rebinding 被拦）
  2. 写接口三道校验（令牌 / Content-Type / Origin）
  3. /api/run 必须一次性 ticket；无 ticket / 重复 ticket 被拒
  4. /api/acceptance 返回验收包结构
  5. 未判定时 /api/code/accept 被拒；force 才放行并写审计
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PORT = 7899
BASE = f"http://127.0.0.1:{PORT}"

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not ok:
        fails.append(name)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(
    path: str, *, method: str = "GET", body: dict | None = None, headers: dict | None = None, host: str | None = None
) -> tuple[int, dict]:
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(url, data=data, method=method)
    for k, v in (headers or {}).items():
        r.add_header(k, v)
    if host:
        r.add_header("Host", host)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip().startswith("{") else {"_raw": raw[:200]})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"_raw": raw[:200]}


def main() -> int:
    port = free_port()
    global BASE
    BASE = f"http://127.0.0.1:{port}"
    log = ROOT / "out" / "e2e.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    lf = log.open("w", encoding="utf-8", buffering=1)
    # 子进程输出直接写文件：管道不读会满，改成文件就不会死锁
    proc = subprocess.Popen(
        [sys.executable, "-u", str(ROOT / "web.py"), f"--port={port}", "--admin"],
        cwd=str(ROOT),
        stdout=lf,
        stderr=subprocess.STDOUT,
    )
    token = None
    try:
        t0 = time.time()
        while time.time() - t0 < 30:
            txt = log.read_text(encoding="utf-8", errors="replace")
            for line in txt.splitlines():
                # 启动行形如：写接口令牌（...）: <token>   —— 令牌里没有空格，取最后一个冒号之后的部分
                if "X-CSRF-Token" in line and ":" in line:
                    cand = line.rsplit(":", 1)[1].strip()
                    if cand and " " not in cand and len(cand) > 20:
                        token = cand
                        break
            if token:
                break
            if proc.poll() is not None:
                raise RuntimeError("服务提前退出：\n" + txt[-1500:])
            time.sleep(0.3)
        if not token:
            raise RuntimeError("没拿到启动令牌：\n" + log.read_text(encoding="utf-8", errors="replace")[-1500:])
        print(f"服务已起：{BASE}  令牌 {token[:10]}…")
        hdr = {"Content-Type": "application/json", "X-CSRF-Token": token, "Origin": BASE}

        # 1. Host 白名单
        st, r = req("/api/projects", host="evil.example:7860")
        check("Host 白名单拦 DNS rebinding", st == 403, f"{st} {str(r)[:70]}")

        # 2. 写接口三道
        st, r = req(
            "/api/run/ticket", method="POST", body={}, headers={"Content-Type": "application/json", "Origin": BASE}
        )
        check("无令牌写请求被拒", st == 403, f"{st}")
        st, r = req(
            "/api/run/ticket",
            method="POST",
            body={},
            headers={"Content-Type": "text/plain", "Origin": BASE, "X-CSRF-Token": token},
        )
        check("非 JSON 写请求被拒", st == 403, f"{st}")
        st, r = req(
            "/api/run/ticket",
            method="POST",
            body={},
            headers={"Content-Type": "application/json", "Origin": "http://evil.example", "X-CSRF-Token": token},
        )
        check("跨站 Origin 写请求被拒", st == 403, f"{st}")
        st, r = req("/api/run/ticket", method="POST", body={}, headers=hdr)
        check("合法写请求拿到 ticket", st == 200 and bool(r.get("ticket")), f"{st} {str(r)[:70]}")
        ticket = r.get("ticket")

        # 3. /api/run 必须 ticket（拒绝路径用普通请求；放行路径用裸 socket 只读响应头，
        #    否则 urlopen 会等 SSE 流结束——那会真跑一次 agent）
        st, r = req("/api/run?task=q1", headers={"Origin": BASE})
        check("/api/run 无 ticket 被拒", st == 403, f"{st} {str(r)[:70]}")
        st, r = req("/api/run?task=q1&ticket=deadbeef", headers={"Origin": BASE})
        check("/api/run 假 ticket 被拒", st == 403, f"{st} {str(r)[:70]}")

        def sse_status(path: str) -> tuple[int, str]:
            """发一个 GET，只读到响应头就关连接。"""
            s = socket.create_connection(("127.0.0.1", port), timeout=10)
            try:
                req_txt = (
                    f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: {BASE}\r\nConnection: close\r\n\r\n"
                )
                s.sendall(req_txt.encode())
                buf = b""
                while b"\r\n\r\n" not in buf:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                head = buf.split(b"\r\n\r\n", 1)[0].decode("utf-8", "replace")
                code = int(head.split(" ", 2)[1]) if head.startswith("HTTP/") else 0
                return code, head.splitlines()[0] if head else ""
            finally:
                s.close()

        code, line = sse_status("/api/run?task=selftest&ticket=" + (ticket or "x"))
        check("/api/run 首次用 ticket 放行（进 SSE）", code == 200, f"{code} {line[:60]}")
        code, line = sse_status("/api/run?task=selftest&ticket=" + (ticket or "x"))
        check("/api/run 第二次用同一 ticket 被拒", code == 403, f"{code} {line[:60]}")

        # 4. 验收包接口
        st, r = req("/api/acceptance?task=q2", headers={"Origin": BASE})
        check("/api/acceptance 可访问", st == 200 and "package" in r, f"{st} {str(r)[:70]}")

        # 5. 接受闸门
        import registry

        pid = "q2"
        d = registry.project_dir(pid)
        cand = d / "agent.st"
        existed = cand.exists()
        if not existed:
            cand.write_text(registry.load_source(pid), encoding="utf-8")
        try:
            st, r = req("/api/code/accept", method="POST", body={"id": pid}, headers=hdr)
            check("未判定时接受被拒（403）", st == 403, f"{st} {str(r)[:90]}")
            st, r = req(
                "/api/code/accept",
                method="POST",
                body={"id": pid, "force": True, "acceptance": {"verdict": "undetermined", "run_id": "e2e"}},
                headers=hdr,
            )
            check("force 接受放行", st == 200 and r.get("forced") is True, f"{st} {str(r)[:90]}")
        finally:
            if not existed:
                # 恢复原状：把 main.st 换回去，删掉候选版
                bak = d / "main.st.bak"
                if bak.exists():
                    (d / "main.st").write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
                cand.unlink(missing_ok=True)
        audit = ROOT / "out" / "accept.jsonl"
        check(
            "强制接受写了审计",
            audit.exists() and '"forced": true' in audit.read_text(encoding="utf-8"),
            str(audit) if audit.exists() else "没有 accept.jsonl",
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        lf.close()

    print("=" * 68)
    if fails:
        print(f"E2E FAILED: {len(fails)} 项 -> " + "、".join(fails))
        return 1
    print("E2E OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
