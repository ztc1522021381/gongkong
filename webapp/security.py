"""本地写接口的来源校验。

控制台只监听 127.0.0.1，但"本机"不等于"本机上的任何网页"：别的网页也能往
127.0.0.1:7860 发请求。所以写请求要过三道：

1. Content-Type 必须是 application/json —— 跨站表单发不出 JSON，只能发
   text/plain / form-data / multipart。
2. Origin / Referer（浏览器一定会带）必须指向本服务自己；Sec-Fetch-Site 不能是
   cross-site。
3. 必须带启动时随机生成的令牌 X-CSRF-Token。令牌由本服务注入到 index.html，
   别的网页读不到（没有 CORS 头，跨站 JS 拿不到响应体）。

GET /api/run 会触发 agent 运行（写历史、写候选版 agent.st），同样校验来源，
但不要求令牌 —— EventSource 不能自定义请求头。

非浏览器客户端（curl / 脚本）要调写接口：启动时会打印令牌，带上
`-H "X-CSRF-Token: <令牌>" -H "Content-Type: application/json"` 即可。
"""
from __future__ import annotations

import secrets
from urllib.parse import urlparse

TOKEN_HEADER = "X-CSRF-Token"
TOKEN = secrets.token_urlsafe(32)
META_PLACEHOLDER = "__CSRF_TOKEN__"


class Forbidden(RuntimeError):
    """请求没通过来源校验。"""


def _host_of(url: str) -> str:
    try:
        return (urlparse(str(url)).hostname or "").lower()
    except ValueError:
        return ""


def check_same_origin(headers, host_header: str) -> None:
    """Origin / Referer 必须指向本服务；Sec-Fetch-Site 不能是 cross-site。"""
    if (headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
        raise Forbidden("拒绝跨站请求（Sec-Fetch-Site: cross-site）")
    host = (host_header or "").split(":")[0].strip("[]").lower()
    for name in ("Origin", "Referer"):
        value = headers.get(name)
        if not value:
            continue
        if value == "null":
            raise Forbidden(f"{name} 为 null，拒绝")
        if _host_of(value) != host:
            raise Forbidden(f"{name} 不是本服务：{value[:80]}")


def check_write(headers, host_header: str) -> None:
    """POST 的三道校验。"""
    check_same_origin(headers, host_header)
    ctype = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/json":
        raise Forbidden("写请求必须是 application/json")
    if not secrets.compare_digest(headers.get(TOKEN_HEADER) or "", TOKEN):
        raise Forbidden("缺少或错误的访问令牌（刷新页面即可拿到新令牌）")


def check_read(headers, host_header: str) -> None:
    """有副作用的 GET（/api/run）：只校验来源。"""
    check_same_origin(headers, host_header)
