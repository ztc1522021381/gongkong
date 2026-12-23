"""可插拔执行器接口与容器隔离参数构造（阶段 3.1）。

设计原则：
  - `Executor` / `Session` Protocol 统一封装编译、仿真、测试的执行边界；
  - `LocalExecutor` 仅供本机单人模式使用（底层走 `runtime.exec_cmd`）；
  - `ContainerExecutor` 面向内网多人模式，强制使用无特权隔离参数：
    不联网（--network=none）、根目录只读（--read-only）、去掉全部能力（--cap-drop=ALL）、
    no-new-privileges、限制内存/CPU/进程数、仅挂载本次运行目录、/tmp 放内存；
  - `GK_DEPLOY_MODE=intranet` 下拒绝选择 `LocalExecutor`。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import runtime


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

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits) -> Session: ...


class _LocalSession:
    def __init__(self, workdir: Path):
        self.workdir = Path(workdir)

    def run(self, cmd: list[str], timeout: float) -> runtime.ExecResult:
        return runtime.exec_cmd(cmd, cwd=self.workdir, timeout=timeout, apply_limits=True)

    def close(self) -> None:
        pass


class LocalExecutor:
    """本机单人执行器（底层统一走 runtime.exec_cmd）。"""

    name = "local"

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits) -> Session:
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
    safe_name = f"gk-{''.join(ch for ch in run_id if ch.isalnum() or ch in ('-', '_'))[:48]}"
    wd = str(Path(workdir).resolve())
    return [
        engine,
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

    def close(self) -> None:
        pass


class ContainerExecutor:
    """容器执行器（默认优先 rootless podman）。"""

    name = "container"

    def __init__(self, engine: str = "podman"):
        self.engine = (engine or "podman").strip()

    def open(self, run_id: str, image: str, workdir: Path, limits: Limits) -> Session:
        if not image:
            raise ValueError("ContainerExecutor 需要显式指定镜像名或 digest")
        return _ContainerSession(self.engine, run_id, image, workdir, limits)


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
