"""阶段 3.1 回归测试：Executor Protocol、ContainerExecutor 加固参数、intranet 禁 LocalExecutor。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from webapp import executor as EX  # noqa: E402


def test_31_intranet_mode_refuses_local_executor():
    with pytest.raises(PermissionError, match="intranet"):
        EX.select_executor("local", deploy_mode="intranet")
    assert EX.select_executor(None, deploy_mode="intranet").name == "container"
    assert EX.select_executor(None, deploy_mode="local").name == "local"


def test_31_container_args_are_hardened(tmp_path):
    cmd = EX.build_container_args(
        engine="podman",
        run_id="run-abc-123",
        image="ghcr.io/gongkong/plc@sha256:" + "a" * 64,
        workdir=tmp_path,
        limits=EX.Limits(memory_mb=512, cpus=1.5, pids_limit=64, tmpfs_mb=128),
        cmd=["plc", "--version"],
    )
    assert cmd[0] == "podman" and cmd[1] == "run"
    for flag in (
        "--rm",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=512m",
        "--cpus=1.5",
        "--pids-limit=64",
    ):
        assert flag in cmd, f"容器缺少加固参数 {flag}"
    assert any(a.startswith("--tmpfs=/tmp:") for a in cmd)


def test_31_local_executor_runs_command(tmp_path):
    ex = EX.LocalExecutor()
    sess = ex.open("r1", "", tmp_path, EX.Limits())
    try:
        res = sess.run([sys.executable, "-c", "print('EXEC_OK')"], timeout=10.0)
        assert res.returncode == 0
        assert res.stdout.strip() == "EXEC_OK"
    finally:
        sess.close()
