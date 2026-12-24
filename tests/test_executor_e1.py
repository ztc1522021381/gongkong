"""Tests for E1: gk.kernel.executor engine allowlist, Scope cleanup, and webapp shim."""

from __future__ import annotations

import pytest

from gk.kernel import executor
from gk.kernel.scope import Scope


def test_webapp_executor_shim_points_to_kernel_module():
    from webapp import executor as web_exec

    assert web_exec is executor


def test_build_container_args_enforces_engine_allowlist(tmp_path):
    with pytest.raises(ValueError, match="容器引擎"):
        executor.build_container_args(
            engine="bash;evil",
            run_id="r1",
            image="img:1",
            workdir=tmp_path,
            limits=executor.Limits(),
            cmd=["echo", "hi"],
        )

    args = executor.build_container_args(
        engine="podman",
        run_id="run-abc/123",
        image="ghcr.io/gk/plc:v1",
        workdir=tmp_path,
        limits=executor.Limits(memory_mb=512, cpus=1.0, pids_limit=64),
        cmd=["pytest"],
    )
    assert "--network=none" in args
    assert "--read-only" in args
    assert "--cap-drop=ALL" in args
    assert "--security-opt=no-new-privileges" in args
    assert "HOME=/tmp" in args
    assert "CCACHE_DISABLE=1" in args


def test_container_executor_registers_force_remove_on_scope(tmp_path, monkeypatch):
    calls: list[list[str]] = []

    def fake_exec(cmd, **_kwargs):
        calls.append(list(cmd))
        return None

    monkeypatch.setattr(executor.runtime, "exec_cmd", fake_exec)
    scope = Scope("r-container")
    ex = executor.ContainerExecutor(engine="podman")
    sess = ex.open("r-container", "ghcr.io/gk/eda:v1", tmp_path, executor.Limits(), scope=scope)
    assert sess.name == "gk-r-container"
    assert calls == []
    assert scope.dispose() == []
    assert calls == [["podman", "rm", "-f", "gk-r-container"]]
