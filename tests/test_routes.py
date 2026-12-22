"""路由表自检：每个处理器都要收得起路由层传进来的那一个参数，接口清单不能少。"""

import inspect

from webapp import api


def test_get_routes_accept_params():
    for path, fn in api.GET_ROUTES.items():
        assert len(inspect.signature(fn).parameters) >= 1, f"{path} -> {fn.__name__} 不收 params"


def test_post_routes_accept_body():
    for path, fn in api.POST_ROUTES.items():
        assert len(inspect.signature(fn).parameters) >= 1, f"{path} -> {fn.__name__} 不收 body"


def test_expected_endpoints_registered():
    for path in (
        "/api/projects",
        "/api/points",
        "/api/code",
        "/api/stats",
        "/api/history",
        "/api/faults",
        "/api/tune/state",
        "/api/signal/datasets",
        "/api/signal/scan",
        "/api/llm/config",
    ):
        assert path in api.GET_ROUTES, path
    for path in (
        "/api/replay",
        "/api/project/delete",
        "/api/import",
        "/api/code/save",
        "/api/code/accept",
        "/api/code/rollback",
        "/api/code/restore",
        "/api/llm/config",
        "/api/llm/test",
        "/api/tests/run",
        "/api/spec/save",
        "/api/spec/apply",
        "/api/tune/start",
        "/api/tune/reset",
        "/api/faults/clear",
    ):
        assert path in api.POST_ROUTES, path


def test_pid_guard_rejects_traversal():
    for bad in ("..", "q1/", "../q1", "", "a b"):
        try:
            api._pid(bad)
        except ValueError:
            continue
        raise AssertionError(f"_pid 应当拒绝 {bad!r}")
