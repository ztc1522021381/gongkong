"""Standalone desktop window launcher for gongkong (Layer 5: shell).

Starts the existing local HTTP backend (``webapp.server.Handler``) on an
ephemeral ``127.0.0.1`` port, waits for ``/healthz``, and opens a standalone
desktop window via ``pywebview`` (uses Windows WebView2 — no browser chrome,
no address bar). Closing the window cleanly shuts down the backend server.

Install optional dependency:
    pip install -e ".[desktop]"   # or: pip install pywebview
"""

from __future__ import annotations

import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

APP_TITLE = "gongkong · 工控智能体工作台"


def pick_free_port(host: str = "127.0.0.1") -> int:
    """Ask the OS for an unused local TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def wait_for_healthz(url: str, *, timeout_s: float = 10.0) -> bool:
    """Poll ``<url>/healthz`` until HTTP 200 or timeout."""
    deadline = time.monotonic() + max(0.5, float(timeout_s))
    target = url.rstrip("/") + "/healthz"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(target, timeout=1.0) as resp:  # noqa: S310
                if getattr(resp, "status", 0) == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.05)
    return False


def start_backend_server(
    host: str = "127.0.0.1",
    port: int | None = None,
) -> tuple[ThreadingHTTPServer, str, threading.Thread]:
    """Start the local ``webapp.server.Handler`` HTTP server on a daemon thread."""
    from webapp import server as _server

    chosen_port = pick_free_port(host) if port is None else int(port)
    srv = ThreadingHTTPServer((host, chosen_port), _server.Handler)
    thread = threading.Thread(target=srv.serve_forever, name="gongkong-desktop-http", daemon=True)
    thread.start()
    url = f"http://{host}:{chosen_port}"
    return srv, url, thread


def stop_backend_server(srv: ThreadingHTTPServer) -> None:
    """Gracefully stop and close the background HTTP server."""
    try:
        srv.shutdown()
    finally:
        srv.server_close()


def launch_window(
    url: str,
    *,
    title: str = APP_TITLE,
    width: int = 1360,
    height: int = 860,
    webview_mod: Any = None,
) -> None:
    """Open a standalone native window pointing at ``url`` using ``pywebview``."""
    wv = webview_mod
    if wv is None:
        try:
            import webview as _wv
        except ImportError as exc:
            raise RuntimeError(
                '未安装 pywebview，请先运行：pip install pywebview（或 pip install -e ".[desktop]"）'
            ) from exc
        wv = _wv
    wv.create_window(title, url, width=width, height=height, min_size=(1024, 680))
    wv.start()


def _ensure_stdio() -> None:
    """Under pythonw.exe sys.stdout/sys.stderr are None; redirect them to a log file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_path = HERE / "out" / "desktop.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = log_path.open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = fh
    if sys.stderr is None:
        sys.stderr = fh


def main() -> int:
    _ensure_stdio()
    srv, url, _thread = start_backend_server()
    try:
        if not wait_for_healthz(url, timeout_s=10.0):
            sys.stderr.write(f"[desktop] 后端服务未在 10s 内就绪：{url}\n")
            return 1
        try:
            launch_window(url)
        except RuntimeError as exc:
            sys.stderr.write(f"[desktop] {exc}\n")
            return 2
        return 0
    finally:
        stop_backend_server(srv)


if __name__ == "__main__":
    raise SystemExit(main())
