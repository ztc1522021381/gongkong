"""单一子进程执行内核 runtime.exec（S2）。

集中保障：
  1. 最小安全环境变量（剔除 API Key / LD_PRELOAD / PYTHONPATH / UV_INDEX / npm_config_registry / GIT_CONFIG_*）
  2. 资源限制与进程树清理：POSIX rlimit（CPU + 内存）；Windows Job Object（KILL_ON_JOB_CLOSE + 内存上限）
  3. 墙钟超时
  4. 永不使用 shell=True
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# --------------------------------------------------------------- 环境白名单 ---
# A3：下沉到 runtime.py，避免内核层反向依赖治理层 policy.py；policy.py 反过来重导出。
SAFE_CHILD_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
)
ALLOWED_EXTRA_ENV_KEYS = frozenset(
    {
        "LANG",
        "LC_ALL",
        "TERM",
        "LOG_LEVEL",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "COMSOL_BIN",
        "COMSOL_ALLOWED_ROOTS",
        "COMSOL_WORKSPACE",
        "NO_COLOR",
        "TZ",
    }
)
ALLOWED_EXTRA_ENV_PREFIXES = ("COMSOL_",)

BLOCKED_CHILD_ENV_KEYS = frozenset(
    {
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "PYTHONUSERBASE",
        "NODE_OPTIONS",
        "NODE_PATH",
        "UV_INDEX",
        "UV_INDEX_URL",
        "UV_EXTRA_INDEX_URL",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "NPM_CONFIG_REGISTRY",
        "NPM_CONFIG_PREFIX",
        "PATH",
        "COMSPEC",
        "SHELL",
        "DEEPSEEK_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "API_KEY",
    }
)


@contextlib.contextmanager
def file_lock(lock_path: Path | str, timeout_s: float = 15.0):
    """跨进程建议性文件锁（A6：Windows 使用 msvcrt.locking，POSIX 使用 fcntl.flock）。"""
    lp = Path(lock_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.5, float(timeout_s))
    fh = lp.open("a+b")
    acquired = False
    try:
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    if lp.stat().st_size == 0:
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待跨进程文件锁超时：{lp}") from None
                time.sleep(0.02)
        yield
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


@dataclass(frozen=True)
class ExecResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_ms: int
    limits_applied: bool = False


def minimal_env(
    extra_env: dict[str, Any] | None = None,
    *,
    allow_all_extra: bool = False,
    allowed_extra_keys: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, str]:
    """构造最小子进程环境变量。默认对 extra_env 也执行键名白名单（支持服务级 required_env 声明）。"""
    env = {k: os.environ[k] for k in SAFE_CHILD_ENV_KEYS if k in os.environ}
    env.setdefault("PYTHONUTF8", "1")
    declared = {str(k).strip().upper() for k in (allowed_extra_keys or []) if str(k).strip()}
    for k, v in (extra_env or {}).items():
        ks = str(k).strip()
        ku = ks.upper()
        if not ks or ku in BLOCKED_CHILD_ENV_KEYS or ku.startswith("GIT_CONFIG"):
            continue
        if not allow_all_extra:
            if (
                ku not in ALLOWED_EXTRA_ENV_KEYS
                and ku not in declared
                and not ku.startswith(ALLOWED_EXTRA_ENV_PREFIXES)
            ):
                continue
        env[ks] = str(v)
    return env


def _posix_limits_fn(cpu_s: int, mem_bytes: int):
    def _apply() -> None:
        try:
            import resource

            resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))
        except (ImportError, OSError, ValueError):
            pass

    return _apply


def attach_job(proc: subprocess.Popen, mem_bytes: int = 2 * 1024**3) -> tuple[Any, bool]:
    """在 Windows 上把子进程挂到带 KILL_ON_JOB_CLOSE 与内存上限的 Job Object，严格检查 Win32 返回值。"""
    if os.name != "nt":
        return None, False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None, False

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                (n, ctypes.c_uint64)
                for n in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
        JobObjectExtendedLimitInformation = 9

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_JOB_MEMORY
        info.JobMemoryLimit = int(mem_bytes)
        ok_set = bool(
            kernel32.SetInformationJobObject(
                job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
            )
        )
        handle = getattr(proc, "_handle", None)
        if not ok_set or not handle:
            kernel32.CloseHandle(job)
            return None, False
        ok_assign = bool(kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(handle))))
        if not ok_assign:
            kernel32.CloseHandle(job)
            return None, False
        return (kernel32, job), True
    except Exception:  # noqa: BLE001
        return None, False


def kill_tree(proc: subprocess.Popen, job_pair: Any = None) -> None:
    """无条件终止整个进程树（Windows 杀 Job Object，POSIX 杀进程组）。"""
    if job_pair:
        try:
            kernel32, job = job_pair
            kernel32.TerminateJobObject(job, 1)
            kernel32.CloseHandle(job)
            return
        except Exception:  # noqa: BLE001
            pass
    if os.name == "posix":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _close_job_handle(job_pair: Any) -> None:
    if not job_pair:
        return
    try:
        kernel32, job = job_pair
        kernel32.CloseHandle(job)
    except Exception:  # noqa: BLE001
        pass


def _wrap_posix_prlimit(cmd: list[str], cpu_limit_s: int, mem_limit_bytes: int) -> tuple[list[str], bool]:
    """Linux 下优先用 prlimit 外部包装替代多线程危险的 preexec_fn。"""
    if os.name != "posix":
        return cmd, False
    prlimit = shutil.which("prlimit")
    if not prlimit:
        return cmd, False
    return (
        [prlimit, f"--cpu={int(cpu_limit_s)}", f"--as={int(mem_limit_bytes)}", "--", *cmd],
        True,
    )


def exec_cmd(
    cmd: list[str],
    *,
    cwd: Path | str | None = None,
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    cpu_limit_s: int = 120,
    mem_limit_bytes: int = 2 * 1024**3,
    apply_limits: bool = True,
) -> ExecResult:
    """统一受控执行子进程（参数列表、无 shell=True、最小环境、资源上限、超时强杀进程树）。"""
    t0 = time.perf_counter()
    eff_env = env if env is not None else minimal_env()
    run_cmd = list(cmd)
    limits_applied = False
    kw: dict[str, Any] = {
        "stdin": subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": str(cwd) if cwd is not None else None,
        "env": eff_env,
    }
    suspended = False
    if os.name == "posix":
        kw["start_new_session"] = True
        if apply_limits:
            run_cmd, limits_applied = _wrap_posix_prlimit(run_cmd, cpu_limit_s, mem_limit_bytes)
    elif os.name == "nt" and apply_limits:
        # B-3：CREATE_SUSPENDED 启动 → 挂载 Job Object → 再恢复进程，杜绝孙进程在挂 Job 前逃逸
        kw["creationflags"] = int(kw.get("creationflags", 0)) | 0x00000004
        suspended = True

    proc = subprocess.Popen(run_cmd, **kw)
    job_pair = None
    if apply_limits and os.name == "nt":
        job_pair, limits_applied = attach_job(proc, mem_limit_bytes)
    if suspended:
        try:
            import ctypes

            ntdll = ctypes.WinDLL("ntdll")
            status = ntdll.NtResumeProcess(int(proc._handle))
            if status != 0:
                kill_tree(proc, job_pair)
                raise OSError(f"NtResumeProcess failed: 0x{status & 0xFFFFFFFF:08x}")
        except Exception:
            kill_tree(proc, job_pair)
            raise
    try:
        stdout, stderr = proc.communicate(input=input_text, timeout=timeout)
        return ExecResult(
            returncode=int(proc.returncode or 0),
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=False,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            limits_applied=limits_applied,
        )
    except subprocess.TimeoutExpired:
        kill_tree(proc, job_pair)
        job_pair = None
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            stdout, stderr = "", ""
        return ExecResult(
            returncode=-1,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=True,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            limits_applied=limits_applied,
        )
    finally:
        if job_pair:
            _close_job_handle(job_pair)
