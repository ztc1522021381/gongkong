"""Tests for desktop.py standalone launcher (no GUI required in CI)."""

from __future__ import annotations

import builtins
import sys

import pytest

import desktop


def test_pick_free_port_returns_valid_ephemeral_port():
    port = desktop.pick_free_port()
    assert isinstance(port, int)
    assert 1024 <= port <= 65535


def test_backend_server_serves_healthz_and_stops_cleanly():
    srv, url, thread = desktop.start_backend_server()
    try:
        assert desktop.wait_for_healthz(url, timeout_s=5.0) is True
        assert thread.is_alive()
    finally:
        desktop.stop_backend_server(srv)
    thread.join(timeout=2.0)
    assert not thread.is_alive()


def test_launch_window_uses_pywebview_contract():
    calls: list[tuple] = []

    class _FakeWebview:
        @staticmethod
        def create_window(title, url, **kwargs):
            calls.append(("create", title, url, kwargs))

        @staticmethod
        def start():
            calls.append(("start",))

    desktop.launch_window("http://127.0.0.1:9999", webview_mod=_FakeWebview)
    assert calls[0][0] == "create"
    assert calls[0][2] == "http://127.0.0.1:9999"
    assert calls[1] == ("start",)


def test_launch_window_raises_helpful_error_when_pywebview_missing(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "webview":
            raise ImportError("No module named 'webview'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delitem(sys.modules, "webview", raising=False)
    with pytest.raises(RuntimeError, match="pywebview"):
        desktop.launch_window("http://127.0.0.1:9999")
