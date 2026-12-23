"""运行沙箱：每次运行一个独立工作区，结束销毁（阶段 5-I/J）。

为什么需要
----------
现在 `ToolBox` 直接绑定 `projects/<id>/`：
  - 两次并发运行写同一个 `agent.st` → 互相覆盖，后跑的赢了
  - 上一次运行留下的文件（agent.prev.st.bak 等）会被下一次看到
  - 一次跑挂了的中间态会污染后续运行

用户单人自用，但沙箱隔离仍然值得做：
  - 并发：同一个人开两个标签页跑同一个项目
  - 可复现：每次运行从干净状态开始，结果不被历史污染
  - 清理：不留垃圾，跑完就没了

设计
----
    projects/<id>/                 代码源（只读视角）
        main.st, spec.json, tests.json ...

    out/sandbox/<run_id>/          本次运行的工作区（独占）
        main.st                     从代码源复制
        spec.json                   同上
        agent.st                    本次运行的候选版
        agent.prev.st.bak
        .pio/ ...                   嵌入式方向的构建产物

    跑完：
        候选版（agent.st）回写到 out/runs/<run_id>/ 归档，
        工作区整个删掉。

关键约束
--------
1. 工作区由 run_id 唯一决定，两次运行绝不共享目录。
2. 工具的 `_safe_path` 已经把写入限制在 `project_dir` 内 ——
   工作区就是那个 project_dir，所以越界防护继续有效。
3. 销毁前把需要留的东西（候选版源码、验收包、产物）搬到归档目录。
4. 销毁要即使异常也要执行（try/finally）。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from gk.kernel import paths as gk_paths

ROOT = gk_paths.repo_root()
HERE = ROOT / "webapp"
SANDBOX_ROOT = gk_paths.out_dir() / "sandbox"

# 需要从代码源复制进工作区的文件（保持相对路径）。
#
# 阶段 1.1：不再把上次的 agent.st 直接复制成 agent.st（否则本次只聊天不保存时，
# 收尾会把旧候选版当成本次产物）。旧候选版单独复制为 agent.base.st 供模型参考。
SOURCE_FILES = (
    "main.st",
    "main.st.bak",
    "spec.json",
    "spec.json.bak",
    "task.md",
    "meta.json",
    "tests.json",
    "tests.last.json",
    "requirements.json",
    "platformio.ini",
    "spec.draft.json",
)
SOURCE_DIRS = ("lib", "src", "test", "include", "samples")


class SandboxError(RuntimeError):
    """沙箱创建或销毁失败。"""


class Sandbox:
    """一次运行的独占工作区。

    用法：
        with Sandbox(run_id, source_dir) as sb:
            box = build_toolbox(sb.path, run_plc)
            ...跑 agent...
            sb.archive("agent.st")      # 候选版要留
        # 退出时工作区自动销毁
    """

    def __init__(self, run_id: str, source_dir: Path, *, keep: bool = False, tenant_id: str | None = None):
        self.run_id = run_id
        self.source_dir = Path(source_dir).resolve()
        self.keep = keep
        self.tenant_id = (tenant_id or "").strip()
        self._base_root = (
            (SANDBOX_ROOT / self.tenant_id).resolve()
            if (
                self.tenant_id
                and self.tenant_id != "default"
                and self.tenant_id.replace("-", "").replace("_", "").isalnum()
            )
            else SANDBOX_ROOT.resolve()
        )
        self.path: Path = Path()
        self._archived: list[str] = []
        self._closed = False

    # ------------------------------------------------------------ 创建 -----
    def create(self) -> "Sandbox":
        """建工作区并从代码源复制初始内容。"""
        if not self.source_dir.is_dir():
            raise SandboxError(f"代码源不存在：{self.source_dir}")
        self._base_root.mkdir(parents=True, exist_ok=True)
        # 用 mkdtemp 而不是拼 run_id：run_id 可能含特殊字符，
        # mkdtemp 保证唯一且权限正确（0700）
        self.path = Path(tempfile.mkdtemp(prefix=f"run-{self.run_id[:16]}-", dir=str(self._base_root)))
        # 单个文件（跳过符号链接，防止从项目目录外拷入任意文件）
        for name in SOURCE_FILES:
            src = self.source_dir / name
            if src.is_file() and not src.is_symlink():
                shutil.copy2(src, self.path / name)
        # 旧候选版只作为只读参考复制为 agent.base.st，绝不冒充本次保存的 agent.st（阶段 1.1）
        old_cand = self.source_dir / "agent.st"
        if old_cand.is_file() and not old_cand.is_symlink():
            shutil.copy2(old_cand, self.path / "agent.base.st")
        # 目录（嵌入式方向需要 lib/ src/ test/）：symlinks=True 防止跟随符号链接拷贝工作区外文件
        for d in SOURCE_DIRS:
            src = self.source_dir / d
            if src.is_dir() and not src.is_symlink():
                shutil.copytree(
                    src,
                    self.path / d,
                    dirs_exist_ok=True,
                    symlinks=True,
                    ignore=shutil.ignore_patterns(".pio", "__pycache__", "*.pyc", "node_modules"),
                )
        return self

    # ------------------------------------------------------------ 归档 -----
    def archive(self, rel: str, archive_dir: Path | None = None) -> Path | None:
        """把工作区里的文件搬到归档目录（销毁前要留的东西）。

        候选版源码、点表草案这类需要留档的走这里。
        越界检查必须在存在性检查**之前** —— 否则「不存在的越界路径」会
        先被 `is_file()` 挡掉返回 None，越界防护形同虚设。
        """
        src = (self.path / rel).resolve()
        if not src.is_relative_to(self.path.resolve()):
            raise SandboxError(f"归档路径越界：{rel}")
        if not src.is_file():
            return None
        dst_dir = Path(archive_dir) if archive_dir else (ROOT / "out" / "runs" / self.run_id)
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / Path(rel).name
        shutil.copy2(src, dst)
        self._archived.append(str(dst))
        return dst

    def read(self, rel: str) -> str | None:
        """读工作区里的文件。越界与不存在都返回 None。"""
        p = (self.path / rel).resolve()
        # 越界先判（不能靠 is_file() 挡 —— 不存在的越界路径会漏过去）
        if not p.is_relative_to(self.path.resolve()):
            return None
        if not p.is_file():
            return None
        try:
            return p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def exists(self, rel: str) -> bool:
        p = (self.path / rel).resolve()
        return p.is_relative_to(self.path.resolve()) and p.exists()

    # ------------------------------------------------------------ 销毁 -----
    def destroy(self) -> bool:
        """删掉整个工作区。返回是否真的删了。"""
        if self._closed:
            return False
        self._closed = True
        if self.keep or not self.path or not self.path.exists():
            return False
        # 只删 SANDBOX_ROOT 之内的目录，绝不按拼出来的路径乱删
        try:
            resolved = self.path.resolve()
            if not resolved.is_relative_to(SANDBOX_ROOT.resolve()):
                raise SandboxError(f"工作区不在沙箱根下，拒绝删除：{resolved}")
            shutil.rmtree(resolved, ignore_errors=False)
            return True
        except SandboxError:
            raise
        except OSError:
            # 删不掉（文件被占用）就再试一次 ignore_errors
            shutil.rmtree(self.path, ignore_errors=True)
            return not self.path.exists()

    # ------------------------------------------------------- 上下文管理 ----
    def __enter__(self) -> "Sandbox":
        return self.create()

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.destroy()
        return False  # 不吞异常

    def __repr__(self) -> str:
        return f"Sandbox(run_id={self.run_id!r}, path={str(self.path)!r}, closed={self._closed})"


# ------------------------------------------------------------ 孤儿清理 -----
def cleanup_orphans(max_age_s: float = 6 * 3600) -> dict:
    """清掉没被销毁的孤儿工作区（进程被强杀时留下的）。

    只删超过 max_age_s 的 —— 正在跑的工作区是新的，不能碰。
    """
    out = {"scanned": 0, "removed": 0, "kept": 0, "errors": []}
    if not SANDBOX_ROOT.is_dir():
        return out
    now = time.time()
    for d in SANDBOX_ROOT.iterdir():
        if not d.is_dir():
            continue
        out["scanned"] += 1
        try:
            age = now - d.stat().st_mtime
        except OSError:
            continue
        if age < max_age_s:
            out["kept"] += 1
            continue
        try:
            shutil.rmtree(d, ignore_errors=True)
            if not d.exists():
                out["removed"] += 1
            else:
                out["errors"].append(f"删不掉：{d.name}")
        except OSError as e:
            out["errors"].append(f"{d.name}: {e}")
    return out


def list_active() -> list[dict]:
    """当前存在的工作区（排查用）。"""
    if not SANDBOX_ROOT.is_dir():
        return []
    out = []
    for d in sorted(SANDBOX_ROOT.iterdir()):
        if not d.is_dir():
            continue
        try:
            st = d.stat()
        except OSError:
            continue
        out.append({"name": d.name, "bytes": _dir_size(d), "age_s": round(time.time() - st.st_mtime, 1)})
    return out


def _dir_size(d: Path) -> int:
    total = 0
    try:
        for p in d.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def self_check() -> dict:
    """沙箱自检：隔离、越界、归档、销毁、孤儿清理。"""
    import secrets

    out: dict = {}
    tmp_src = None
    sb = None
    try:
        SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
        # 造一个假代码源
        tmp_src = Path(tempfile.mkdtemp(prefix="sbcheck-src-"))
        (tmp_src / "main.st").write_text("PROGRAM Main\nEND_PROGRAM\n", encoding="utf-8")
        (tmp_src / "spec.json").write_text('{"state_var":"state"}', encoding="utf-8")
        (tmp_src / "lib").mkdir()
        (tmp_src / "lib" / "app.c").write_text("int x;", encoding="utf-8")

        # 1. 创建 + 初始内容
        rid = f"check-{secrets.token_hex(4)}"
        sb = Sandbox(rid, tmp_src).create()
        out["created"] = sb.path.is_dir()
        out["under_sandbox_root"] = sb.path.resolve().is_relative_to(SANDBOX_ROOT.resolve())
        out["main_copied"] = (sb.path / "main.st").is_file()
        out["spec_copied"] = (sb.path / "spec.json").is_file()
        out["lib_copied"] = (sb.path / "lib" / "app.c").is_file()
        # 源文件不被改动
        out["source_untouched"] = (tmp_src / "main.st").read_text(encoding="utf-8") == "PROGRAM Main\nEND_PROGRAM\n"

        # 2. 两个沙箱互不影响
        sb2 = Sandbox(f"check-{secrets.token_hex(4)}", tmp_src).create()
        (sb.path / "agent.st").write_text("A 的候选版", encoding="utf-8")
        (sb2.path / "agent.st").write_text("B 的候选版", encoding="utf-8")
        out["isolated"] = (
            sb.read("agent.st") == "A 的候选版" and sb2.read("agent.st") == "B 的候选版" and sb.path != sb2.path
        )
        sb2.destroy()

        # 3. 越界读取被拒
        for bad in ("../../etc/passwd", "../x", "/etc/passwd", "..\\x"):
            out.setdefault("traversal_blocked", True)
            if sb.read(bad) is not None:
                out["traversal_blocked"] = False
        out["exists_traversal_blocked"] = not sb.exists("../../etc/passwd")

        # 4. 归档
        arch = sb.archive("agent.st")
        out["archived"] = arch is not None and arch.is_file() and arch.read_text(encoding="utf-8") == "A 的候选版"
        out["archive_outside_sandbox"] = arch is not None and not arch.resolve().is_relative_to(sb.path.resolve())
        # 归档不存在的文件返回 None，不抛
        out["archive_missing_is_none"] = sb.archive("no-such-file.st") is None

        # 5. 销毁
        p = sb.path
        out["destroyed"] = sb.destroy() and not p.exists()
        out["double_destroy_safe"] = sb.destroy() is False

        # 6. 上下文管理器自动销毁
        with Sandbox(f"check-{secrets.token_hex(4)}", tmp_src) as s3:
            p3 = s3.path
            out["ctx_entered"] = p3.is_dir()
        out["ctx_destroyed"] = not p3.exists()

        # 7. 异常时也销毁
        try:
            with Sandbox(f"check-{secrets.token_hex(4)}", tmp_src) as s4:
                p4 = s4.path
                raise RuntimeError("故意抛")
        except RuntimeError:
            pass
        out["ctx_destroys_on_exception"] = not p4.exists()

        # 8. keep=True 不删
        s5 = Sandbox(f"check-{secrets.token_hex(4)}", tmp_src, keep=True).create()
        p5 = s5.path
        s5.destroy()
        out["keep_survives"] = p5.exists()
        shutil.rmtree(p5, ignore_errors=True)

        # 9. 销毁时工作区被挪出沙箱根 → 拒绝
        s6 = Sandbox(f"check-{secrets.token_hex(4)}", tmp_src).create()
        moved = SANDBOX_ROOT.parent / f"escaped-{secrets.token_hex(4)}"
        shutil.move(str(s6.path), str(moved))
        s6.path = moved
        try:
            s6.destroy()
            out["escape_blocked"] = False
        except SandboxError:
            out["escape_blocked"] = True
        shutil.rmtree(moved, ignore_errors=True)
        s6._closed = True

        # 10. 孤儿清理只删老的
        fresh = Sandbox(f"fresh-{secrets.token_hex(4)}", tmp_src).create()
        stale = Sandbox(f"stale-{secrets.token_hex(4)}", tmp_src).create()
        old = time.time() - 10 * 3600
        os.utime(stale.path, (old, old))
        fresh_path = fresh.path
        r = cleanup_orphans(max_age_s=6 * 3600)
        out["orphan_keeps_fresh"] = fresh_path.exists()
        out["orphan_removes_stale"] = not stale.path.exists()
        out["orphan_removed_count"] = r["removed"] >= 1
        fresh.destroy()
        out["cleaned"] = True
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
    finally:
        if tmp_src and tmp_src.exists():
            shutil.rmtree(tmp_src, ignore_errors=True)
        # 清掉自检残留（匹配 mkdtemp 生成的 run-check-/run-fresh-/run-stale- 前缀）
        if SANDBOX_ROOT.is_dir():
            for d in SANDBOX_ROOT.iterdir():
                if d.is_dir() and d.name.startswith(
                    ("run-check-", "run-fresh-", "run-stale-", "check-", "fresh-", "stale-")
                ):
                    shutil.rmtree(d, ignore_errors=True)
    out["ok"] = all(v for k, v in out.items() if isinstance(v, bool))
    return out
