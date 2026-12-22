"""本地写接口的来源校验。

控制台只监听 127.0.0.1，但"本机"不等于"本机上的任何网页"：别的网页也能往
127.0.0.1:7860 发请求。所以写请求要过三道：

1. Content-Type 必须是 application/json —— 跨站表单发不出 JSON，只能发
   text/plain / form-data / multipart。
2. Origin / Referer（浏览器一定会带）必须指向本服务自己；Sec-Fetch-Site 不能是
   cross-site。
3. 必须带启动时随机生成的令牌 X-CSRF-Token。令牌由本服务注入到 index.html，
   别的网页读不到（没有 CORS 头，跨站 JS 拿不到响应体）。

另外两件（改进方案 10.3）：
4. Host 白名单：默认只接受 127.0.0.1 / localhost / ::1。DNS rebinding 可以把
   攻击者域名解析到 127.0.0.1，此时 Host 头是攻击者域名 —— 光比 Origin 与 Host
   互等是拦不住的，必须先校验 Host 本身。
   内网部署用环境变量 DSH_ALLOWED_HOSTS 追加本机 IP（逗号分隔）。
   不要放行 * —— 那等于关掉这道防线。
5. GET /api/run 会触发 agent 运行（写历史、写候选版 agent.st）。EventSource
   不能自定义请求头，所以改为「一次性 ticket」：页面先 POST 申请 ticket（走
   check_write 三道），再用 ticket 开 EventSource，ticket 短 TTL、单次使用。
   没有 Origin 的同机 GET 不再放行。
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from urllib.parse import urlparse

TOKEN_HEADER = "X-CSRF-Token"
TOKEN = secrets.token_urlsafe(32)
META_PLACEHOLDER = "__CSRF_TOKEN__"

# Host 头只允许这几个主机名（可带端口）—— 防 DNS rebinding：
# 攻击者域名解析到 127.0.0.1 时，Origin 与 Host 会互等，光比相等拦不住。
#
# 内网部署要放行本机 IP：用环境变量 DSH_ALLOWED_HOSTS 追加，逗号分隔。
# 例：DSH_ALLOWED_HOSTS=192.168.1.50,10.0.0.8
# 不要放行 * —— 那等于关掉这道防线。
ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"}) | frozenset(
    h.strip() for h in (os.environ.get("DSH_ALLOWED_HOSTS") or "").split(",") if h.strip()
)

# /api/run 一次性 ticket：短 TTL、单次使用、数量上限
TICKET_TTL = 30.0
MAX_ACTIVE_TICKETS = 200
_tickets: dict[str, float] = {}
_ticket_lock = threading.Lock()


class Forbidden(RuntimeError):
    """请求没通过来源校验。"""


def _host_of(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def _bare_host(host_header: str) -> str:
    """去掉端口，保留 IPv6 的方括号。"""
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end > 0 else h
    return h.split(":")[0]


def check_host(host_header: str) -> None:
    """Host 必须是 127.0.0.1 / localhost / ::1（防 DNS rebinding）。"""
    h = _bare_host(host_header)
    if h not in ALLOWED_HOSTS:
        raise Forbidden(f"Host 不在白名单（只允许 {sorted(ALLOWED_HOSTS)}）：{host_header[:80]!r}")


def _host_port_of(url: str) -> tuple[str, int | None]:
    try:
        u = urlparse(str(url))
        return (u.hostname or "").lower(), u.port
    except ValueError:
        return "", None


def _host_port_header(host_header: str) -> tuple[str, int | None]:
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        if end > 0:
            host = h[: end + 1]
            rest = h[end + 1 :]
            if rest.startswith(":") and rest[1:].isdigit():
                return host, int(rest[1:])
            return host, None
        return h, None
    if ":" in h:
        name, port_s = h.rsplit(":", 1)
        if port_s.isdigit():
            return name, int(port_s)
    return h, None


def _default_port(scheme: str) -> int | None:
    s = (scheme or "").lower()
    if s == "http":
        return 80
    if s == "https":
        return 443
    return None


def _scheme_host_port_of(url: str) -> tuple[str, str, int | None]:
    try:
        u = urlparse(str(url))
        scheme = (u.scheme or "").lower()
        return scheme, (u.hostname or "").lower(), u.port or _default_port(scheme)
    except ValueError:
        return "", "", None


def check_same_origin(headers, host_header: str) -> None:
    """Origin / Referer 必须指向本服务（含 scheme 与归一化默认端口一致）；Sec-Fetch-Site 不能是 cross-site。"""
    check_host(host_header)
    if (headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        raise Forbidden("拒绝跨站请求（Sec-Fetch-Site: cross-site）")
    host, hport = _host_port_header(host_header)
    xfp = (headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    expected_scheme = xfp if xfp in ("http", "https") else ""
    for name in ("Origin", "Referer"):
        value = headers.get(name)
        if not value:
            continue
        if value == "null":
            raise Forbidden(f"{name} 为 null，拒绝")
        vscheme, vhost, vport = _scheme_host_port_of(value)
        if vscheme not in ("http", "https"):
            raise Forbidden(f"{name} 协议非法：{value[:80]}")
        if expected_scheme and vscheme != expected_scheme:
            raise Forbidden(f"{name} 协议与本服务不一致：{value[:80]}")
        if vhost != host:
            raise Forbidden(f"{name} 不是本服务：{value[:80]}")
        if hport is not None and vport is not None and vport != hport:
            raise Forbidden(f"{name} 端口与本服务不一致：{value[:80]}")


def check_write(headers, host_header: str) -> None:
    """POST 的三道校验 + Host 白名单。"""
    check_same_origin(headers, host_header)
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise Forbidden("写请求必须是 application/json")
    if not secrets.compare_digest(headers.get(TOKEN_HEADER) or "", TOKEN):
        raise Forbidden("缺少或错误的访问令牌（刷新页面即可拿到新令牌）")


def check_read(headers, host_header: str, ticket: str = "") -> None:
    """有副作用的 GET（/api/run）：来源校验 + 必须带一次性 ticket。

    旧的实现允许「无 Origin 的同机 GET 直接开跑」，同机其它进程因此可以触发 agent。
    现在必须有 ticket，而 ticket 只能通过走完 check_write 的 POST 拿到。
    ticket 从 query 传进来（EventSource 不能自定义请求头）。
    """
    check_same_origin(headers, host_header)
    if not ticket or not consume_ticket(ticket):
        raise Forbidden("缺少或已失效的一次性运行 ticket（页面会先 POST /api/run/ticket 申请）")


# ------------------------------------------------------------------ ticket ---
def issue_ticket() -> str:
    """签发一次性 ticket。只能由通过 check_write 的 POST 调用，满额直接拒绝（429 语义，不淘汰他人 ticket）。"""
    _gc_tickets()
    t = secrets.token_urlsafe(24)
    with _ticket_lock:
        if len(_tickets) >= MAX_ACTIVE_TICKETS:
            raise Forbidden("当前排队 ticket 已达上限，请稍后再试")
        _tickets[t] = time.time() + TICKET_TTL
    return t


def consume_ticket(ticket: str) -> bool:
    """单次使用：取出即失效。"""
    _gc_tickets()
    with _ticket_lock:
        exp = _tickets.pop(ticket, None)
    return exp is not None and exp > time.time()


def _gc_tickets() -> None:
    now = time.time()
    with _ticket_lock:
        for k in [k for k, v in _tickets.items() if v <= now]:
            _tickets.pop(k, None)


def ticket_count() -> int:
    with _ticket_lock:
        return len(_tickets)
