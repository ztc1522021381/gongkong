"""HTTP 路由 + SSE。零第三方依赖：标准库 http.server。

写请求（POST）统一过 security.check_write；/api/run 有副作用，GET 也要过 check_read。
接口抛出的异常在这里统一映射成状态码：404 / 403 / 400 / 500。
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from . import api, identity, llm_scope, state
from .common import is_project
from .identity import Unauthenticated
from .runner import run_selftest_blocking, run_task_blocking
from .security import META_PLACEHOLDER, TOKEN, Forbidden, check_host, check_read, check_write

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
PORT = 7860
HOST = "127.0.0.1"
MAX_BODY = 4 * 1024 * 1024   # 写请求体上限 4MB（题面/点表草案足够用）
MAX_CONCURRENT_REQUESTS = 64
_REQ_SEM = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)

# 内联 favicon：不给的话浏览器自动请求会 404，控制台显示成红色错误
_FAVICON = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    b'<rect width="32" height="32" rx="8" fill="#0d0d0d" stroke="#404040" stroke-width="1.5"/>'
    b'<text x="16" y="21" font-size="13" font-family="sans-serif" font-weight="700" '
    b'fill="#ffffff" text-anchor="middle">PLC</text></svg>'
)


def _qs(qs: str) -> dict:
    """解析 query string 并做 URL 解码（中文项目 id 必须解码）。"""
    return {unquote(k): unquote(v) for k, v in (p.split("=", 1) for p in qs.split("&") if "=" in p)}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30.0  # 防止 slowloris 无限占用线程

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        sys.stderr.write(f"[web] {fmt % args}\n")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code: int, payload: dict) -> None:
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _fail(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _context(self, params: dict | None = None):
        """解析请求的身份上下文。

        鉴权开关只看 DSH_AUTH（绝不因删掉 config/llm.json 而静默关闭登录）：
          - DSH_AUTH=required → 必须带有效服务端会话 Cookie，否则 401
          - DSH_AUTH=off      → 匿名上下文（单机/CLI/CI 兼容）
        """
        hint = (params or {}).get("session") or ""
        return identity.context_from_request(dict(self.headers), hint)

    def _error(self, exc: Exception) -> None:
        """接口异常 → 状态码。

        未登录必须是 401（不是 403）：401 告诉客户端「去登录」，403 是「登录了但没权限」。
        """
        if isinstance(exc, Unauthenticated):
            self._fail(401, str(exc))
        elif isinstance(exc, FileNotFoundError):
            self._fail(404, str(exc))
        elif isinstance(exc, PermissionError):
            self._fail(403, str(exc))
        elif isinstance(exc, ValueError):
            self._fail(400, str(exc))
        else:
            sys.stderr.write(f"[web] 接口异常：{type(exc).__name__}: {exc}\n")
            self._fail(500, f"{type(exc).__name__}: {str(exc)[:300]}")

    def handle_one_request(self) -> None:
        if not _REQ_SEM.acquire(blocking=False):
            self.send_error(503, "server busy")
            return
        try:
            super().handle_one_request()
        finally:
            _REQ_SEM.release()

    # ------------------------------------------------------------------ GET --
    def do_GET(self) -> None:  # noqa: N802
        path, _, qs = self.path.partition("?")
        # Host 白名单对所有路由生效（防 DNS rebinding），不只对写接口
        try:
            check_host(self.headers.get("Host") or "")
        except Forbidden as e:
            self._fail(403, str(e))
            return
        if path in ("/", "/index.html"):
            # 令牌注入页面：同源的 app.js 才拿得到，别的网页读不到（没有 CORS 头）
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8").replace(META_PLACEHOLDER, TOKEN)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/favicon.ico":
            # 浏览器会自动请求；不给就 404，控制台里会显示成一条红色错误。
            self._send(200, _FAVICON, "image/svg+xml")
            return
        if path == "/app.js":
            self._send(200, (WEB_DIR / "app.js").read_bytes(), "application/javascript; charset=utf-8")
            return
        if path == "/style.css":
            self._send(200, (WEB_DIR / "style.css").read_bytes(), "text/css; charset=utf-8")
            return
        # 模块化后的前端脚本：web/js/*.js。只允许 js 目录内的 .js，路径越界一律 404。
        if path.startswith("/js/"):
            rel = path[len("/js/"):]
            if "/" in rel or "\\" in rel or not rel.endswith(".js") or rel.startswith("."):
                self._fail(404, "not found")
                return
            target = (WEB_DIR / "js" / rel).resolve()
            if not target.is_file() or not target.is_relative_to((WEB_DIR / "js").resolve()):
                self._fail(404, "not found")
                return
            self._send(200, target.read_bytes(), "application/javascript; charset=utf-8")
            return
        if path == "/api/run":
            # ticket 走 query（EventSource 不能自定义请求头）
            try:
                check_read(self.headers, self.headers.get("Host") or "", ticket=_qs(qs).get("ticket", ""))
            except Forbidden as e:
                self._fail(403, str(e))
                return
            params = _qs(qs)
            try:
                ctx = self._context(params)
            except Unauthenticated as e:
                self._fail(401, str(e))
                return
            self._stream(params.get("task", "q1"), params.get("prompt") or None,
                         params.get("direction") or None, params.get("session") or None,
                         ctx)
            return
        fn = api.GET_ROUTES.get(path)
        if fn is None:
            self._fail(404, "not found")
            return
        params = _qs(qs)
        try:
            # 公开接口（登录前也可访问）；/api/auth/status 可选带入身份以读取当前角色
            if path == "/api/auth/status":
                try:
                    cur_ctx = self._context(params)
                except Unauthenticated:
                    cur_ctx = None
                payload = fn(params, cur_ctx)
            elif path in api.PUBLIC_GET:
                payload = fn(params)
            else:
                ctx = self._context(params)
                if path in api.ADMIN_GET and getattr(ctx, "role", "user") != "admin":
                    raise PermissionError("当前为普通用户，无权查看管理员配置")
                payload = fn(params, ctx)
        except Exception as exc:  # noqa: BLE001 - 统一映射
            self._error(exc)
            return
        self._send_json(200, payload)

    # ----------------------------------------------------------------- POST --
    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?")[0]
        # Host 白名单先过：DNS rebinding 能把攻击者域名解析到 127.0.0.1，
        # 此时 Origin 与 Host 互等，光比相等拦不住。
        try:
            check_host(self.headers.get("Host") or "")
        except Forbidden as e:
            self.close_connection = True
            self._fail(403, str(e))
            return
        # 明确拒绝分块传输（避免绕过 Content-Length 限制）
        if (self.headers.get("Transfer-Encoding") or "").strip().lower() == "chunked":
            self.close_connection = True
            self._fail(411, "不支持 Transfer-Encoding: chunked，请提供明确的 Content-Length")
            return
        raw_cl = (self.headers.get("Content-Length") or "0").strip()
        try:
            n = int(raw_cl)
        except ValueError:
            self.close_connection = True
            self._fail(400, "非法的 Content-Length")
            return
        if n < 0:
            self.close_connection = True
            self._fail(400, "Content-Length 不能为负数")
            return
        if n > MAX_BODY:
            self.close_connection = True
            self._fail(413, "请求体太大")
            return
        raw = self.rfile.read(n) if n else b""
        try:
            check_write(self.headers, self.headers.get("Host") or "")
        except Forbidden as e:
            self._fail(403, str(e))
            return
        try:
            parsed = json.loads(raw or b"{}")
            if not isinstance(parsed, dict):
                raise ValueError("请求体必须是 JSON 对象")
            # 剥离所有客户端下划线前缀键（如 _ctx / _cookie），防止伪造内部上下文
            req = {k: v for k, v in parsed.items() if not str(k).startswith("_")}
        except (ValueError, json.JSONDecodeError):
            self._fail(400, "bad json")
            return
        fn = api.POST_ROUTES.get(path)
        if fn is None:
            self._fail(404, "not found")
            return
        try:
            # 登录/登出不需要已有身份；其余写接口都要
            if path in api.PUBLIC_POST:
                # 登出要读 Cookie 才能删服务端会话 —— Cookie 在请求头里，不在 body 里
                req = dict(req)
                req["_cookie"] = self.headers.get("Cookie") or ""
                payload, cookie = fn(req, self.headers.get("User-Agent") or "")
            else:
                ctx = self._context(req)
                if path in api.ADMIN_POST and getattr(ctx, "role", "user") != "admin":
                    raise PermissionError("当前为普通用户，无权执行管理员操作")
                payload, cookie = fn(req, ctx), None
        except Exception as exc:  # noqa: BLE001 - 统一映射
            self._error(exc)
            return
        status = 409 if payload.get("conflict") else 200
        if cookie:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", str(len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))))
            self.end_headers()
            self.wfile.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        else:
            self._send_json(status, payload)

    # ------------------------------------------------------------------ SSE --
    def _stream(self, task: str, prompt: str | None = None, direction: str | None = None,
                session: str | None = None, ctx=None) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        if task != "selftest" and not is_project(task):
            self.wfile.write(b'data: {"kind":"fatal","message":"unknown task"}\n\n')
            return

        # 额度预检：不够就不让运行开始。
        # 平台默认模型（没配自己的 key/反代）不预检 —— 自用不产生外部费用。
        try:
            from . import credits
            if llm_scope.needs_identity(str(ROOT)):
                credits.precheck(ctx or identity.anonymous_context(session or "local"))
        except Exception as e:  # noqa: BLE001 - 额度不足要明确告诉前端
            msg = f"额度不足，无法运行：{e}" if "额度" in str(e) else f"额度检查失败：{e}"
            self.wfile.write(("data: " + json.dumps({"kind": "fatal", "message": msg},
                                                    ensure_ascii=False) + "\n\n").encode("utf-8"))
            return

        # 方向必须是 available：建设中的方向不跑（没有验收器就没有结论）
        if direction:
            try:
                import directions as D

                d = D.get(direction)
                if not d.available:
                    self.wfile.write(("data: " + json.dumps({
                        "kind": "fatal",
                        "message": f"方向「{d.name}」建设中：{d.unavailable_reason or '尚未开放'}",
                    }, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    return
            except Exception as e:  # noqa: BLE001 - 方向包坏了要报出来
                self.wfile.write(("data: " + json.dumps({
                    "kind": "fatal", "message": f"方向不可用：{type(e).__name__}: {e}",
                }, ensure_ascii=False) + "\n\n").encode("utf-8"))
                return

        q: "queue.Queue[dict]" = queue.Queue()
        started = time.perf_counter()
        if task == "selftest":
            t = threading.Thread(target=run_selftest_blocking, args=(q,), daemon=True)
        else:
            t = threading.Thread(
                target=run_task_blocking,
                args=(task, q, prompt, direction, session, ctx),
                daemon=True)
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
                    item["source"] = state.get_code(session, task) or ""
                self.wfile.write(("data: " + json.dumps(item, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            state.cancel_active_run(session)


def main() -> int:
    import os

    port = PORT
    host = HOST
    allow_remote_noauth = False
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
        elif arg.startswith("--host="):
            host = arg.split("=", 1)[1]
        elif arg == "--admin":
            os.environ["GK_DEFAULT_ROLE"] = "admin"
        elif arg == "--allow-role-switch":
            os.environ["GK_ALLOW_ROLE_SWITCH"] = "1"
        elif arg == "--insecure-allow-remote":
            allow_remote_noauth = True
    # 非本机监听必须启用 DSH_AUTH=required，否则拒绝启动
    if host not in ("127.0.0.1", "localhost", "::1") and not identity.is_required():
        if not allow_remote_noauth:
            sys.stderr.write(
                f"!! 拒绝启动：监听 {host} 必须先设置 DSH_AUTH=required（防止匿名远程访问）。\n"
                "   如仅在受控实验环境临时跳过，请显式传入 --insecure-allow-remote。\n"
            )
            return 2
    # 启动时清一次孤儿沙箱：上次进程被强杀（kill -9 / 断电 / OOM）留下的。
    # 只删超过 6 小时的 —— 正在跑的不会被碰。
    try:
        from . import sandbox

        r = sandbox.cleanup_orphans()
        if r["removed"]:
            print(f"清理孤儿沙箱 {r['removed']} 个（上次异常退出的残留）")
    except Exception as e:  # noqa: BLE001 - 清理失败不能挡住启动
        sys.stderr.write(f"[web] 清理孤儿沙箱失败：{type(e).__name__}: {e}\n")
    # 非本机监听要显式指定 —— 默认只听 127.0.0.1（Host 白名单也只放行本机）
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"!! 监听 {host}：内网其他机器可访问。")
        print("   Host 白名单只放行本机地址，别的机器访问会被 403。")
        print("   内网多人共用需要同时放宽 ALLOWED_HOSTS（见 deploy/README.md）。")
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"工业智能体初级: http://{host}:{port}")
    print(f"认证模式: DSH_AUTH={identity.auth_mode()} | 默认角色: {identity.default_local_role()}（自助切换角色: {'开' if identity.role_switch_enabled() else '关'}）")
    if not identity.is_required():
        print(f"写接口令牌（curl / 脚本调 POST 时带 X-CSRF-Token）: {TOKEN}")
    print("Ctrl+C 退出")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
