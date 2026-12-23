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

from . import api, identity, llm_scope, settings, state
from .common import is_project
from .identity import Unauthenticated
from .runner import run_selftest_blocking, run_task_blocking
from .security import META_PLACEHOLDER, TOKEN, Forbidden, check_host, check_read, check_write

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
PORT = 7860
HOST = "127.0.0.1"
MAX_BODY = 4 * 1024 * 1024  # 写请求体上限 4MB（题面/点表草案足够用）
SETTINGS = settings.PlatformSettings.from_env()
MAX_CONCURRENT_REQUESTS = SETTINGS.max_concurrent_api
MAX_CONCURRENT_SSE = SETTINGS.max_concurrent_sse
_REQ_SEM = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
_SSE_SEM = threading.BoundedSemaphore(MAX_CONCURRENT_SSE)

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


def readiness_status(*, compiler_path: Path | None = None, min_free_mb: int = 64) -> dict:
    """/readyz 就绪探针（阶段 2.9）：检查数据库可写、编译器存在且哈希正确、磁盘空间、审计链。"""
    import shutil

    import compiler_probe
    import run_plc

    checks: dict[str, dict] = {}
    # 1. 数据库可写
    try:
        identity.init_db()
        with identity._db() as c:
            c.execute("SELECT 1").fetchone()
        checks["db"] = {"ok": True}
    except Exception as exc:  # noqa: BLE001
        checks["db"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # 2. 编译器存在且哈希正确（若固定了哈希）
    comp_target = compiler_path if compiler_path is not None else run_plc.PLC_EXE
    comp = compiler_probe.compiler_status(comp_target)
    checks["compiler"] = {
        "ok": bool(comp.get("ok")),
        "reason": comp.get("reason") or "",
        "sha256_prefix": str(comp.get("sha256") or "")[:12],
    }

    # 3. 磁盘剩余空间
    try:
        usage = shutil.disk_usage(str(ROOT if ROOT.exists() else Path.cwd()))
        free_mb = int(usage.free // (1024 * 1024))
        checks["disk"] = {"ok": free_mb >= min_free_mb, "free_mb": free_mb, "min_mb": min_free_mb}
    except OSError as exc:
        checks["disk"] = {"ok": False, "error": str(exc)}

    # 4. 审计哈希链
    audit_ok = bool(identity.audit_chain_status())
    checks["audit_chain"] = {"ok": audit_ok}

    all_ok = all(bool(v.get("ok")) for v in checks.values())
    return {"ok": all_ok, "status": "ready" if all_ok else "not_ready", "checks": checks}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30.0  # 防止 slowloris 无限占用线程

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        # 阶段 2.9 & 2.6：访问日志只记路径，剥离 query string（绝不记录题面与一次性凭证）
        from . import log as wlog

        msg = (fmt % args) if args else fmt
        raw_path = getattr(self, "path", "") or ""
        safe_path = raw_path.split("?", 1)[0]
        if "?" in raw_path and raw_path in msg:
            msg = msg.replace(raw_path, safe_path)
        wlog.emit("http_access", module="webapp.server", path=safe_path, detail=msg[:240])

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
            self._fail(500, "internal server error")

    def handle_one_request(self) -> None:
        # 严格在 parse_request() 之后再占并发信号量，防止并发满时在请求行未解析前调 send_error 崩溃
        try:
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = ""
                self.request_version = ""
                self.command = ""
                self.send_error(414, "Request-URI Too Long")
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            is_sse = self.path.split("?", 1)[0] == "/api/run"
            sem = _SSE_SEM if is_sse else _REQ_SEM
            if not sem.acquire(blocking=False):
                self.close_connection = True
                self._fail(503, "server busy")
                return
            try:
                mname = "do_" + self.command
                if not hasattr(self, mname):
                    self.send_error(501, f"Unsupported method ({self.command!r})")
                    return
                method = getattr(self, mname)
                method()
                self.wfile.flush()
            finally:
                sem.release()
        except TimeoutError:
            self.close_connection = True
            return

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
            rel = path[len("/js/") :]
            if "/" in rel or "\\" in rel or not rel.endswith(".js") or rel.startswith("."):
                self._fail(404, "not found")
                return
            target = (WEB_DIR / "js" / rel).resolve()
            if not target.is_file() or not target.is_relative_to((WEB_DIR / "js").resolve()):
                self._fail(404, "not found")
                return
            self._send(200, target.read_bytes(), "application/javascript; charset=utf-8")
            return
        if path == "/healthz":
            self._send_json(200, {"ok": True, "status": "alive"})
            return
        if path == "/readyz":
            st = readiness_status()
            self._send_json(200 if st["ok"] else 503, st)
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
            import policy as _pol

            direction = params.get("direction") or None
            raw_target = params.get("target")
            eff_target = _pol.valid_target(direction or "plc", raw_target)
            if raw_target and str(raw_target).strip().lower() != eff_target:
                identity.audit(
                    ctx, "invalid_target_fallback", direction or "plc", f"raw={str(raw_target)[:64]} -> {eff_target}"
                )
            self._stream(
                params.get("task", "q1"),
                params.get("prompt") or None,
                direction,
                params.get("session") or None,
                ctx,
                eff_target,
            )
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
                req_role = api.GET_ROUTE_PERMISSIONS.get(path, "admin")
                if not identity.role_allows(getattr(ctx, "role", "user"), req_role):
                    raise PermissionError(f"当前角色无权访问该接口（需要 {req_role}）")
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
        # 明确拒绝任何含 chunked 的 Transfer-Encoding（包括 gzip, chunked 等多 token 形式）
        te_tokens = [t.strip().lower() for t in (self.headers.get("Transfer-Encoding") or "").split(",") if t.strip()]
        if "chunked" in te_tokens:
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
                # 阶段 2.2：登录关闭时，若请求带有代理转发头则直接拒绝（防代理后静音无登录）
                has_fwd = any(
                    bool(self.headers.get(h))
                    for h in ("X-Forwarded-For", "X-Forwarded-Proto", "X-Real-IP", "Forwarded")
                )
                if SETTINGS.auth_mode == "off" and has_fwd:
                    raise PermissionError(
                        "DSH_AUTH=off 模式下拒绝携带代理转发头的请求（内网部署请设 DSH_AUTH=required）"
                    )
                # 登出要读 Cookie 才能删服务端会话；仅在显式 DSH_TRUST_PROXY=1 时信任 X-Forwarded-Proto（R5）
                req = dict(req)
                req["_cookie"] = self.headers.get("Cookie") or ""
                peer_ip = self.client_address[0] if self.client_address else ""
                req["_client_ip"] = SETTINGS.resolve_client_ip(peer_ip, self.headers.get("X-Forwarded-For") or "")
                xfp = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
                req["_is_https"] = bool(SETTINGS.trust_proxy and xfp == "https")
                payload, cookie = fn(req, self.headers.get("User-Agent") or "")
            else:
                ctx = self._context(req)
                req_role = api.POST_ROUTE_PERMISSIONS.get(path, "admin")
                if not identity.role_allows(getattr(ctx, "role", "user"), req_role):
                    raise PermissionError(f"当前角色无权执行该操作（需要 {req_role}）")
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
    def _stream(
        self,
        task: str,
        prompt: str | None = None,
        direction: str | None = None,
        session: str | None = None,
        ctx=None,
        target: str | None = None,
    ) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        if task != "selftest" and not is_project(task):
            self.wfile.write(b'data: {"kind":"fatal","message":"unknown task"}\n\n')
            return

        # 阶段 2.3：身份检查与额度检查解耦，强制登录模式下绝不因未配外部模型而跳过身份校验
        if identity.is_required() and (ctx is None or getattr(ctx, "is_anonymous", True)):
            self.wfile.write(b'data: {"kind":"fatal","message":"login required"}\n\n')
            return

        # 额度预检：不够就不让运行开始。
        # 平台默认模型（没配自己的 key/反代）不预检 —— 自用不产生外部费用。
        try:
            from . import credits

            if llm_scope.needs_identity(str(ROOT)):
                credits.precheck(ctx or identity.anonymous_context(session or "local"))
        except Exception as e:  # noqa: BLE001 - 额度不足要明确告诉前端
            msg = f"额度不足，无法运行：{e}" if "额度" in str(e) else f"额度检查失败：{e}"
            self.wfile.write(
                ("data: " + json.dumps({"kind": "fatal", "message": msg}, ensure_ascii=False) + "\n\n").encode("utf-8")
            )
            return

        # 方向必须是 available：建设中的方向不跑（没有验收器就没有结论）
        if direction:
            try:
                import directions as D

                d = D.get(direction)
                if not d.available:
                    self.wfile.write(
                        (
                            "data: "
                            + json.dumps(
                                {
                                    "kind": "fatal",
                                    "message": f"方向「{d.name}」建设中：{d.unavailable_reason or '尚未开放'}",
                                },
                                ensure_ascii=False,
                            )
                            + "\n\n"
                        ).encode("utf-8")
                    )
                    return
            except Exception as e:  # noqa: BLE001 - 方向包坏了要报出来
                self.wfile.write(
                    (
                        "data: "
                        + json.dumps(
                            {
                                "kind": "fatal",
                                "message": f"方向不可用：{type(e).__name__}: {e}",
                            },
                            ensure_ascii=False,
                        )
                        + "\n\n"
                    ).encode("utf-8")
                )
                return

        q: "queue.Queue[dict]" = queue.Queue()
        started = time.perf_counter()
        if task == "selftest":
            t = threading.Thread(target=run_selftest_blocking, args=(q,), daemon=True)
        else:
            t = threading.Thread(
                target=run_task_blocking, args=(task, q, prompt, direction, session, ctx, target), daemon=True
            )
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
            state.cancel_active_run(session, ctx=ctx)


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
    # 统一配置校验与 M9 危险组合拦截（fail-fast）
    import mcp_client as _mc
    import plugins as _plugins
    import policy as _pol

    cur_settings = settings.PlatformSettings.from_env()
    api.validate_route_permissions()
    bridge_cfg = _mc.load_bridge_config(ROOT)
    has_live_mcp = any(
        _pol.is_live_capable_mcp(c.enabled, c.direction, c.targets) for c in _plugins.effective_mcp_configs(ROOT)
    )
    try:
        cur_settings.validate_for_listen(
            host,
            allow_insecure_remote=allow_remote_noauth,
            allow_flash=bool(bridge_cfg.get("allow_flash")),
            has_live_mcp_enabled=has_live_mcp,
        )
    except PermissionError as exc:
        sys.stderr.write(f"!! {exc}\n")
        return 2
    # 启动时清一次孤儿沙箱并执行保留期治理（阶段 2.9：与审计链检查拆成两段，避免清理报错跳过审计）
    try:
        from . import retention, sandbox

        r = sandbox.cleanup_orphans()
        if r["removed"]:
            print(f"清理孤儿沙箱 {r['removed']} 个（上次异常退出的残留）")
        ret = retention.run_all(root=ROOT)
        if any(ret[k].get("removed") or ret[k].get("archived") for k in ("runs", "audit", "snapshots")):
            print(f"保留期清理完成：{json.dumps(ret, ensure_ascii=False)}")
    except Exception as e:  # noqa: BLE001 - 清理失败不能挡住启动或跳过审计校验
        sys.stderr.write(f"[web] 启动清理失败：{type(e).__name__}: {e}\n")

    try:
        from . import credits as _credits
        from . import jobs as _jobs

        interrupted = _jobs.recover_interrupted_jobs()
        if interrupted:
            print(f"恢复中断的后台任务 {len(interrupted)} 个（已标记 interrupted）")
        refunded = _credits.refund_orphan_reservations()
        if refunded:
            print(f"启动退回孤儿预占 {refunded} 笔")
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[web] 恢复中断任务失败：{type(e).__name__}: {e}\n")

    try:
        ch_ok, ch_n, ch_err = identity.verify_audit_chain()
        identity.set_audit_chain_status(ch_ok)
        if not ch_ok:
            sys.stderr.write(f"!! 审计哈希链校验异常：{ch_err}（已校验 {ch_n} 行）\n")
            if identity.is_required():
                sys.stderr.write("!! DSH_AUTH=required 模式下审计链断裂，拒绝启动。\n")
                return 3
        else:
            print(f"审计哈希链校验 OK（已校验 {ch_n} 行）")
    except Exception as e:  # noqa: BLE001
        identity.set_audit_chain_status(False)
        sys.stderr.write(f"[web] 审计哈希链校验失败：{type(e).__name__}: {e}\n")
        if identity.is_required():
            return 3

    # 每日定时保留期清理
    def _retention_loop() -> None:
        from . import retention

        while True:
            time.sleep(86400)
            try:
                retention.run_all(root=ROOT)
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"[web] 定时保留期清理失败：{type(e).__name__}: {e}\n")

    threading.Thread(target=_retention_loop, daemon=True).start()
    print(f"生效配置快照（脱敏）: {json.dumps(cur_settings.redacted_summary(), ensure_ascii=False)}")
    # 非本机监听要显式指定 —— 默认只听 127.0.0.1（Host 白名单也只放行本机）
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"!! 监听 {host}：内网其他机器可访问。")
        print("   Host 白名单只放行本机地址，别的机器访问会被 403。")
        print("   内网多人共用需要同时放宽 ALLOWED_HOSTS（见 deploy/README.md）。")
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"工业智能体初级: http://{host}:{port}")
    print(
        f"认证模式: DSH_AUTH={identity.auth_mode()} | 默认角色: {identity.default_local_role()}（自助切换角色: {'开' if identity.role_switch_enabled() else '关'}）"
    )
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
