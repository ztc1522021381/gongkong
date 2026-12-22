"""本地 OpenAI 兼容代理 —— 把任意的流式 Chat Completions 上游，暴露成
工业智能体初级 能直接用的 `/v1/chat/completions`。

用途（按优先级）：
  1. 把 DSH / 任意反代 / 自建网关 暴露出来。
  2. 没有 key 时，用 `--mock` 跑一个假的模型，验证整条 agent 链路。

启动：
  python proxy.py --upstream https://api.deepseek.com --key sk-xxx --port 18080
  python proxy.py --mock --port 18080

然后 .env 里写：
  DEEPSEEK_BASE_URL=http://127.0.0.1:18080
  DEEPSEEK_API_KEY=local
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import urllib.error
import urllib.request


# ------------------------------------------------------------------ config ---
class Config:
    upstream = ""
    key = ""
    port = 18080
    host = "127.0.0.1"
    mock = False
    dsh = False
    dsh_cli = ""
    dsh_profile = "headless"
    token = ""
    models: list[str] = ["deepseek-chat"]
    timeout: int = 480
    tool_chars: int = 6000


CFG = Config()


# --------------------------------------------------------------------- dsh ---
def dsh_render_prompt(payload: dict) -> str:
    """把 OpenAI 的 messages+tools 压成 dsh headless 能吃的单一文本任务。

    dsh headless 是「一问一答」而不是 OpenAI 的函数调用协议，所以这里做一个
    降级：把工具清单和当前对话写成一个结构化的指令，要求它在回复里用
    ```tool-call JSON``` 代码块表达工具调用，下面再解析回来。
    """
    tools = payload.get("tools") or []
    messages = payload.get("messages") or []

    parts: list[str] = []
    parts.append("你在一个自动化流水线里被调用。请严格按照下面的协议回复。\n")
    parts.append(
        "## 硬性约束（违反会浪费一轮）\n"
        "1. 你只能调用下面列出的工具。不要尝试 shell / bash / 读写文件 / 网络请求 —— "
        "它们不在清单里，调用一定失败。\n"
        "2. 不要解释你的运行环境，不要说“我先看一下目录”。直接给结论或调用工具。\n"
        "3. 工具参数里的 ST 源码用 \\n 转义写成单行 JSON 字符串。\n"
    )

    if tools:
        spec = []
        for t in tools:
            fn = t.get("function") or {}
            spec.append(
                {
                    "name": fn.get("name"),
                    "description": fn.get("description"),
                    "parameters": fn.get("parameters"),
                }
            )
        parts.append("## 你可以调用的工具")
        parts.append(json.dumps(spec, ensure_ascii=False, indent=1))
        parts.append(
            "\n## 工具调用协议\n"
            "需要调用工具时，**单独起一行**写：\n"
            '@@CALL@@ {"name": "工具名", "arguments": { ... }}\n'
            "一行一个调用，JSON 必须单行、完整、不能换行。\n"
            "不要用 markdown 代码块，不要在同一行里写别的文字。\n"
            "不需要调用工具时，直接输出自然语言结论。\n"
        )

    sys_parts = [
        str(m.get("content") or "").strip()
        for m in messages
        if m.get("role") == "system" and str(m.get("content") or "").strip()
    ]
    if sys_parts:
        parts.append("## 系统指令（最高优先级，必须遵守）\n" + "\n\n".join(sys_parts))

    parts.append("## 对话历史")
    for m in messages:
        role = m.get("role")
        if role == "system":
            continue
        content = m.get("content")
        if role == "tool":
            # 工具结果很容易上万字（trace / 错误列表），截断以免撑爆上游上下文
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            if len(text) > CFG.tool_chars:
                text = text[: CFG.tool_chars] + f"\n…（已截断，原长 {len(text)} 字符）"
            parts.append(f"### 工具结果 [{m.get('name', '')}]\n{text}")
        elif role == "assistant":
            txt = content or ""
            calls = m.get("tool_calls") or []
            if calls:
                for c in calls:
                    fn = c.get("function") or {}
                    txt += "\n@@CALL@@ " + json.dumps(
                        {"name": fn.get("name"), "arguments": _try_json(fn.get("arguments"))},
                        ensure_ascii=False,
                    )
            parts.append(f"### 助手\n{txt}")
        else:
            parts.append(f"### 用户\n{content}")

    parts.append("\n## 现在请给出你的下一步。")
    return "\n\n".join(parts)


def _try_json(s: Any) -> Any:
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}


def dsh_invoke(prompt: str) -> str:
    """调 dsh headless，返回最终文本。

    cwd 必须是中性目录，且不能在环境里带 DEEPSEEK_*：dsh 会读启动目录的
    `.env`，并拒绝其中只允许由启动环境提供的变量（如 DEEPSEEK_BASE_URL）。
    这两条一起保证 plc-lab/.env 只对 Python 侧生效。
    """
    import runtime as _rt

    cmd = [CFG.dsh_cli, "--profile", CFG.dsh_profile, "-"]
    env = _rt.minimal_env()
    last_rc = -1
    last_err = ""
    for attempt in range(3):
        t0 = time.time()
        res = _rt.exec_cmd(
            cmd,
            cwd=tempfile.gettempdir(),
            timeout=float(CFG.timeout),
            env=env,
            input_text=prompt,
        )
        if res.timed_out:
            raise RuntimeError(f"dsh headless 超过 {CFG.timeout}s 未返回（题目太长或上游卡住）")
        if res.returncode == 0:
            return res.stdout
        last_rc = res.returncode
        last_err = res.stderr
        # 只对「秒退」重试：dsh 在极短间隔内连续启动时会 0s 直接退出。
        if time.time() - t0 > 5:
            break
        if attempt < 2:
            time.sleep(1.5)
    raise RuntimeError(f"dsh headless 失败({last_rc}):\n{last_err[-1500:]}")


_TOOL_BLOCK = re.compile(r"^@@CALL@@[ \t]*(\{[^\n]*\})[ \t]*$", re.MULTILINE)
# 模型偶尔仍会写成 ```tool-call 代码块；dsh 会把它误判成工具调用而报
# MALFORMED_RESPONSE，所以这里只把它当兜底解析，协议本身已不用它。
_TOOL_FALLBACK = re.compile(r"```(?:tool-call|json)\s*(\{.*?\})\s*```", re.DOTALL)


def dsh_chunks(payload: dict) -> Iterator[dict]:
    """把 dsh 的一次回复拆成 OpenAI 风格的 content / tool 事件。"""
    text = dsh_invoke(dsh_render_prompt(payload))

    cursor = 0
    found = False
    matches = list(_TOOL_BLOCK.finditer(text)) or list(_TOOL_FALLBACK.finditer(text))
    for m in matches:
        found = True
        before = text[cursor : m.start()].strip()
        if before:
            yield {"content": before}
        try:
            call = json.loads(m.group(1))
        except json.JSONDecodeError:
            yield {"content": m.group(0)}
            cursor = m.end()
            continue
        name = call.get("name") or call.get("tool") or ""
        args = call.get("arguments") or call.get("args") or {}
        if isinstance(args, str):
            args = _try_json(args)
        if name:
            yield {"tool": (name, args if isinstance(args, dict) else {})}
        cursor = m.end()

    tail = text[cursor:].strip()
    if tail:
        yield {"content": tail}
    if not found and not tail:
        yield {"content": text}


# ---------------------------------------------------------------- upstream ---
def proxy_stream(payload: dict) -> Iterator[bytes]:
    """把上游的 SSE 原样转发出去。"""
    url = CFG.upstream.rstrip("/") + "/v1/chat/completions"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {CFG.key}",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        while True:
            chunk = resp.read(2048)
            if not chunk:
                break
            yield chunk


def proxy_json(payload: dict) -> dict:
    url = CFG.upstream.rstrip("/") + "/v1/chat/completions"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {CFG.key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        return json.loads(resp.read().decode("utf-8"))


# -------------------------------------------------------------------- mock ---
def mock_chunks(payload: dict) -> Iterator[dict]:
    """一个确定性的假模型：能把 PLC 任务拆成「写代码 -> 校验 -> 仿真 -> 保存」。

    目的是让没有 API key 的人也能把 agent loop 走完一遍。
    """
    messages = payload.get("messages", [])
    has_tools = bool(payload.get("tools"))
    user = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            user = str(m.get("content", ""))
            break

    tool_results = [m for m in messages if m.get("role") == "tool"]
    step = len(tool_results)

    SAMPLE = """PROGRAM Main
VAR
    Start : BOOL;
    Stop  : BOOL;
    Motor : BOOL;
END_VAR
    Motor := Start AND NOT Stop;
END_PROGRAM
"""

    if not has_tools:
        for piece in ["（mock 模式）", "收到任务：", user[:60]]:
            yield {"content": piece}
        return

    if step == 0:
        yield {"text": "先写一版布尔联锁，然后验证。"}
        yield {"tool": ("validate_st", {"source": SAMPLE})}
    elif step == 1:
        yield {"text": "语法通过。现在跑仿真。"}
        yield {
            "tool": (
                "simulate_st",
                {
                    "source": SAMPLE,
                    "cycles": 6,
                    "inputs": {"2": {"Start": 1}, "5": {"Stop": 1}},
                    "expect": {"1": {"Motor": 0}, "3": {"Motor": 1}, "6": {"Motor": 0}},
                },
            )
        }
    elif step == 2:
        yield {"text": "仿真通过。保存。"}
        yield {"tool": ("save_file", {"name": "mock_motor.st", "source": SAMPLE})}
    else:
        yield {"text": "完成。已生成 mock_motor.st，布尔联锁在 6 个扫描周期的仿真中全部通过。"}


def sse(payload: dict, chunks: Iterator[dict]) -> Iterator[bytes]:
    cid = "chatcmpl-" + uuid.uuid4().hex[:16]
    model = payload.get("model", "mock")
    created = int(time.time())

    def frame(delta: dict, finish: str | None = None) -> bytes:
        obj = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode("utf-8")

    yield frame({"role": "assistant", "content": ""})

    tool_index = 0
    for ch in chunks:
        if "_error" in ch:
            # 上游失败也要让客户端收到明确错误，而不是静默断流（静默会导致 ReadTimeout）
            err_obj = {"error": {"message": ch["_error"], "type": "proxy_error"}}
            yield f"data: {json.dumps(err_obj, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"
            return
        if "content" in ch:
            yield frame({"content": ch["content"]})
        elif "text" in ch:
            yield frame({"content": ch["text"]})
        elif "tool" in ch:
            name, args = ch["tool"]
            yield frame(
                {
                    "tool_calls": [
                        {
                            "index": tool_index,
                            "id": f"call_{uuid.uuid4().hex[:12]}",
                            "type": "function",
                            "function": {"name": name, "arguments": ""},
                        }
                    ]
                }
            )
            body = json.dumps(args, ensure_ascii=False)
            # 分片发送，模拟真实流
            for i in range(0, len(body), 64):
                yield frame({"tool_calls": [{"index": tool_index, "function": {"arguments": body[i : i + 64]}}]})
            tool_index += 1

    yield frame({}, "tool_calls" if tool_index else "stop")
    yield b"data: [DONE]\n\n"


# ----------------------------------------------------------------- handler ---
_MAX_PROXY_BODY = 8 * 1024 * 1024


def _check_proxy_auth(handler: BaseHTTPRequestHandler) -> bool:
    """当 CFG.token 非空时要求 X-Proxy-Token 或 Authorization: Bearer <token>。"""
    tok = getattr(CFG, "token", "") or ""
    if not tok:
        return True
    import secrets as _sec

    got = (handler.headers.get("X-Proxy-Token") or "").strip()
    if not got:
        auth = (handler.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            got = auth[7:].strip()
    return bool(got) and _sec.compare_digest(got, tok)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        sys.stderr.write(f"[proxy] {fmt % args}\n")

    def _json(self, code: int, obj: dict) -> None:
        if 400 <= code < 500:
            # 提前返回 4xx 时可能未读完请求体，主动关连接避免 keep-alive 上出现幽灵请求（R15）
            self.close_connection = True
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        if path in ("", "/health"):
            self._json(200, {"ok": True, "mock": CFG.mock, "upstream": CFG.upstream or None})
            return
        if not _check_proxy_auth(self):
            self._json(401, {"error": {"message": "unauthorized", "type": "auth_error"}})
            return
        if path in ("/v1/models", "/models"):
            self._json(
                200,
                {
                    "object": "list",
                    "data": [{"id": m, "object": "model", "owned_by": "local-proxy"} for m in CFG.models],
                },
            )
            return
        self._json(404, {"error": {"message": f"no route {path}", "type": "invalid_request_error"}})

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._json(404, {"error": {"message": f"no route {path}", "type": "invalid_request_error"}})
            return
        if not _check_proxy_auth(self):
            self._json(401, {"error": {"message": "unauthorized", "type": "auth_error"}})
            return
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in [p.strip() for p in te.split(",")]:
            self._json(411, {"error": {"message": "chunked not supported", "type": "invalid_request_error"}})
            return
        try:
            n = int((self.headers.get("Content-Length") or "0").strip())
        except ValueError:
            self._json(400, {"error": {"message": "invalid Content-Length", "type": "invalid_request_error"}})
            return
        if n < 0 or n > _MAX_PROXY_BODY:
            self._json(
                413 if n > _MAX_PROXY_BODY else 400,
                {"error": {"message": "invalid body size", "type": "invalid_request_error"}},
            )
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json(
                415, {"error": {"message": "Content-Type must be application/json", "type": "invalid_request_error"}}
            )
            return
        try:
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except json.JSONDecodeError as e:
            self._json(400, {"error": {"message": f"bad json: {e}", "type": "invalid_request_error"}})
            return

        want_stream = bool(payload.get("stream"))

        if CFG.mock:
            chunks = mock_chunks(payload)
        elif CFG.dsh:
            chunks = dsh_chunks(payload)
        else:
            chunks = None

        def _collect(it: Iterator[dict]) -> Iterator[dict]:
            try:
                yield from it
            except Exception as e:  # noqa: BLE001
                yield {"_error": f"{type(e).__name__}: {e}"}

        if chunks is not None:
            chunks = _collect(chunks)
            if want_stream:
                self._stream_sse(sse(payload, chunks))
            else:
                text = ""
                calls = []
                for c in chunks:
                    if "content" in c:
                        text += c["content"]
                    elif "text" in c:
                        text += c["text"]
                    elif "_error" in c:
                        self._json(500, {"error": {"message": c["_error"], "type": "proxy_error"}})
                        return
                    elif "tool" in c:
                        name, args = c["tool"]
                        calls.append(
                            {
                                "id": f"call_{uuid.uuid4().hex[:12]}",
                                "type": "function",
                                "function": {
                                    "name": name,
                                    "arguments": json.dumps(args, ensure_ascii=False),
                                },
                            }
                        )
                msg: dict[str, Any] = {"role": "assistant", "content": text}
                if calls:
                    msg["tool_calls"] = calls
                self._json(
                    200,
                    {
                        "id": "chatcmpl-local",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": payload.get("model", "local"),
                        "choices": [
                            {
                                "index": 0,
                                "message": msg,
                                "finish_reason": "tool_calls" if calls else "stop",
                            }
                        ],
                        "usage": None,
                        "usage_status": "unknown_dsh_mode" if CFG.dsh else "mock",
                    },
                )
            return

        # 真上游转发
        try:
            if want_stream:
                self._stream_sse(proxy_stream(payload))
            else:
                self._json(200, proxy_json(payload))
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:800]
            self._json(e.code, {"error": {"message": detail, "type": "upstream_error"}})
        except Exception as e:  # noqa: BLE001
            self._json(502, {"error": {"message": f"{type(e).__name__}: {e}", "type": "upstream_error"}})

    def _stream_sse(self, it: Iterator[bytes]) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for chunk in it:
                self.wfile.write(f"{len(chunk):X}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


# -------------------------------------------------------------------- main ---
def main() -> int:
    # 英文 Windows / CI（cp1252）重定向 stdout 为 strict 模式，打印中文会直接崩掉（导致 port 未监听）
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    ap = argparse.ArgumentParser(description="OpenAI-compatible local proxy")
    ap.add_argument("--upstream", default="", help="上游 base url，如 https://api.deepseek.com")
    ap.add_argument("--key", default="", help="上游 API key")
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--mock", action="store_true", help="不联网，用脚本化假模型")
    ap.add_argument("--dsh", action="store_true", help="把请求转给 dsh headless（用 DSH 里已配置的模型）")
    ap.add_argument("--dsh-cli", default="", help="dsh.cmd 路径，默认自动探测")
    ap.add_argument("--dsh-profile", default="headless")
    ap.add_argument("--models", default="deepseek-chat", help="逗号分隔的模型名")
    args = ap.parse_args()

    if not args.mock and not args.dsh and not args.upstream:
        print("需要 --upstream / --dsh / --mock 之一", file=sys.stderr)
        return 2

    CFG.mock = args.mock
    CFG.dsh = args.dsh
    CFG.upstream = args.upstream
    CFG.key = args.key or os.environ.get("PROXY_UPSTREAM_KEY", "")
    CFG.port = args.port
    CFG.host = args.host
    CFG.models = [m.strip() for m in args.models.split(",") if m.strip()]
    CFG.token = (os.environ.get("PROXY_TOKEN") or "").strip()
    if not CFG.token:
        print(
            "[proxy] 拒绝启动：必须设置环境变量 PROXY_TOKEN（客户端通过 X-Proxy-Token 携带；"
            "run.bat 会自动生成并持久化至 out/proxy.token）",
            file=sys.stderr,
        )
        return 2
    if args.key:
        print("[proxy] WARN: --key 会暴露在进程列表，建议改用环境变量 PROXY_UPSTREAM_KEY", file=sys.stderr)
    if CFG.host not in ("127.0.0.1", "localhost", "::1") and not (os.environ.get("PROXY_ALLOW_REMOTE") == "1"):
        print(
            f"[proxy] 拒绝启动：默认仅允许监听 127.0.0.1（当前 {CFG.host}；确需远程请显式设 PROXY_ALLOW_REMOTE=1）",
            file=sys.stderr,
        )
        return 2
    if CFG.dsh:
        print(
            "[proxy] WARN: --dsh 模式需在 dsh profile 中禁用 shell/文件工具，否则提示词注入可能绕过 ToolBox",
            file=sys.stderr,
        )

    if CFG.dsh:
        CFG.dsh_cli = args.dsh_cli or _find_dsh()
        CFG.dsh_profile = args.dsh_profile
        if not CFG.dsh_cli:
            print("找不到 dsh.cmd，请用 --dsh-cli 指定", file=sys.stderr)
            return 2

    srv = ThreadingHTTPServer((CFG.host, CFG.port), Handler)
    mode = "MOCK" if CFG.mock else (f"DSH({CFG.dsh_profile})" if CFG.dsh else f"-> {CFG.upstream}")
    print(f"[proxy] listening http://{CFG.host}:{CFG.port}  {mode}")
    print(f"[proxy] models: {', '.join(CFG.models)}")
    print("[proxy] .env 写:")
    print(f"        DEEPSEEK_BASE_URL=http://{CFG.host}:{CFG.port}")
    print("        DEEPSEEK_API_KEY=local")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[proxy] bye")
    return 0


def _find_dsh() -> str:
    """找 dsh 可执行文件：PATH 优先，其次 DSH_HOME，最后几个常见安装位置。

    不写死任何一台机器的用户目录 —— 以前的硬编码路径会让别的机器永远找不到。
    """
    import os as _os
    import shutil as _sh

    cands: list[str] = []
    on_path = _sh.which("dsh")
    if on_path:
        cands.append(on_path)
    # 显式指定优先于猜
    env_cli = (_os.environ.get("DSH_CLI") or "").strip()
    if env_cli:
        cands.insert(0, env_cli)
    # 常见安装位置：用环境变量拼，不写死用户名
    roots = [
        _os.environ.get("DSH_HOME"),
        _os.environ.get("LOCALAPPDATA"),
        _os.environ.get("PROGRAMFILES"),
        _os.environ.get("APPDATA"),
    ]
    tails = [
        r"Programs\DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd",
        r"DeepSeek Harness\resources\runtime\cli\bin\dsh.cmd",
        r"DeepSeek Harness\resources\app.asar\unpacked\dsh\bin\dsh.cmd",
    ]
    for r in roots:
        if not r:
            continue
        for t in tails:
            cands.append(str(Path(r) / t))
    for c in cands:
        if c and Path(c).exists():
            return c
    return ""


if __name__ == "__main__":
    sys.exit(main())
