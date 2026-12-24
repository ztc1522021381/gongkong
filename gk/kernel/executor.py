"""Pluggable executor interface & rootless container isolation (Layer 0: kernel, E1).

Design invariants:
  - ``Executor`` / ``Session`` Protocol encapsulates compile, simulate, and test execution.
  - ``LocalExecutor`` is strictly for local single-user mode (backed by ``runtime.exec_cmd``).
  - ``ContainerExecutor`` enforces unprivileged isolation flags:
    ``--network=none``, ``--read-only``, ``--cap-drop=ALL``, ``no-new-privileges``,
    CPU/memory/PID limits, tmpfs ``/tmp``, and single run-scoped bind mount.
  - ``engine`` is allowlisted to ``("podman", "docker")``.
  - ``GK_DEPLOY_MODE=intranet`` refuses ``LocalExecutor``.
  - When a ``gk.kernel.scope.Scope`` is provided, ``ContainerExecutor`` registers
    ``<engine> rm -f <safe_name>`` so cancelled/crashed runs leave zero orphan containers.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import runtime
from gk.kernel.scope import Scope

ALLOWED_CONTAINER_ENGINES: tuple[str, ...] = ("podman", "docker")


@dataclass(frozen=True)
class Limits:
    memory_mb: int = 1024
    cpus: float = 1.0
    pids_limit: int = 128
    tmpfs_mb: int = 256


class Session(Protocol):
    def run(self, cmd: list[str], timeout: float) -> runtime.ExecResult: ...
    def close(self) -> None: ...


class Executor(Protocol):
    name: str

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits, scope: Scope | None = None) -> Session: ...


def safe_container_name(run_id: str) -> str:
    return f"gk-{''.join(ch for ch in run_id if ch.isalnum() or ch in ('-', '_'))[:48]}"


class _LocalSession:
    def __init__(self, workdir: Path):
        self.workdir = Path(workdir)

    def run(self, cmd: list[str], timeout: float) -> runtime.ExecResult:
        return runtime.exec_cmd(cmd, cwd=self.workdir, timeout=timeout, apply_limits=True)

    def close(self) -> None:
        return None


class LocalExecutor:
    """本机单人执行器（底层统一走 runtime.exec_cmd）。"""

    name = "local"

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits, scope: Scope | None = None) -> Session:
        return _LocalSession(workdir)


def build_container_args(
    *,
    engine: str,
    run_id: str,
    image: str,
    workdir: Path,
    limits: Limits,
    cmd: list[str],
) -> list[str]:
    """构造加固后的无特权容器运行参数（每次运行独立隔离，用完即删）。"""
    eng = (engine or "").strip().lower()
    if eng not in ALLOWED_CONTAINER_ENGINES:
        raise ValueError(f"非法的容器引擎：{engine!r}（仅允许 {list(ALLOWED_CONTAINER_ENGINES)}）")
    safe_name = safe_container_name(run_id)
    wd = str(Path(workdir).resolve())
    return [
        eng,
        "run",
        "--rm",
        "--name",
        safe_name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        f"--memory={int(limits.memory_mb)}m",
        f"--cpus={float(limits.cpus)}",
        f"--pids-limit={int(limits.pids_limit)}",
        f"--tmpfs=/tmp:rw,noexec,nosuid,size={int(limits.tmpfs_mb)}m",
        "-e",
        "HOME=/tmp",
        "-e",
        "CCACHE_DISABLE=1",
        "-v",
        f"{wd}:/work:rw",
        "-w",
        "/work",
        image,
        *cmd,
    ]


class _ContainerSession:
    def __init__(self, engine: str, run_id: str, image: str, workdir: Path, limits: Limits):
        self.engine = engine
        self.run_id = run_id
        self.name = safe_container_name(run_id)
        self.image = image
        self.workdir = Path(workdir)
        self.limits = limits

    def run(self, cmd: list[str], timeout: float) -> runtime.ExecResult:
        full_cmd = build_container_args(
            engine=self.engine,
            run_id=self.run_id,
            image=self.image,
            workdir=self.workdir,
            limits=self.limits,
            cmd=cmd,
        )
        return runtime.exec_cmd(full_cmd, cwd=self.workdir, timeout=timeout, apply_limits=False)

    def force_remove(self) -> None:
        runtime.exec_cmd([self.engine, "rm", "-f", self.name], cwd=self.workdir, timeout=10.0, apply_limits=False)

    def close(self) -> None:
        return None


class ContainerExecutor:
    """容器执行器（默认优先 rootless podman）。"""

    name = "container"

    def __init__(self, engine: str = "podman"):
        eng = (engine or "podman").strip().lower()
        if eng not in ALLOWED_CONTAINER_ENGINES:
            raise ValueError(f"非法的容器引擎：{engine!r}（仅允许 {list(ALLOWED_CONTAINER_ENGINES)}）")
        self.engine = eng

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits, scope: Scope | None = None) -> Session:
        if not image:
            raise ValueError("ContainerExecutor 需要显式指定镜像名或 digest")
        sess = _ContainerSession(self.engine, run_id, image, workdir, limits)
        if scope is not None:
            scope.on_dispose(f"container:{sess.name}", sess.force_remove)
        return sess


def select_executor(mode: str | None = None, *, deploy_mode: str | None = None) -> Executor:
    """按部署模式选择执行器：intranet 模式下严禁回退至 LocalExecutor。"""
    eff_deploy = (deploy_mode or os.environ.get("GK_DEPLOY_MODE") or "local").strip().lower()
    eff_mode = (
        (mode or os.environ.get("GK_EXECUTOR") or ("container" if eff_deploy == "intranet" else "local"))
        .strip()
        .lower()
    )
    if eff_deploy == "intranet" and eff_mode == "local":
        raise PermissionError("拒绝启动：intranet 模式下禁止使用 LocalExecutor（必须配置 GK_EXECUTOR=container）")
    if eff_mode == "container":
        engine = (os.environ.get("GK_CONTAINER_ENGINE") or "podman").strip()
        return ContainerExecutor(engine=engine)
    if eff_mode == "local":
        return LocalExecutor()
    raise ValueError(f"未知执行器模式：{eff_mode!r}（仅允许 local / container）")
