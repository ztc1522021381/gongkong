"""DSH/Cordis 风格的可插拔、可升级插件内核（plugins.py）。

设计原则（分离「升级渠道」与「本地锁定」）：
  1. 绝不把外部 MCP/插件版本写死在内核源码里：每个插件在 `plugins.d/<id>/plugin.json`
     中声明来源（source）、升级渠道（channel: latest/tag/commit）、适用方向/目标与能力。
  2. 启停状态独立保存在 `config/plugins.state.json`（类似 DSH `cordis.patch.yml` 的开关行），
     热启停不卸载包、不改插件清单、不改内核代码。
  3. 每次安装/升级通过 `record_upgrade_lock()` 将实际解析的 ref/version 与工具 schema 哈希
     写入 `config/mcp.lock.json`，并自动输出新增/变更的高危工具 diff 供人工复核。
  4. 所有插件暴露的工具依然统一经过 `policy.classify_tool_effects` + 审批单 + `runtime.exec_cmd`。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import mcp_client
import policy
from io_util import atomic_write_json

ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
ALLOWED_CHANNELS = frozenset({"latest", "tag", "commit", "local"})
MANIFEST_FILE = "plugin.json"


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str = "0.1.0"
    channel: str = "commit"
    source: str = ""
    toolchain_source: str = ""
    direction: str = "embedded"
    targets: tuple[str, ...] = ()
    enabled: bool = False
    description: str = ""
    mcp: dict[str, Any] = field(default_factory=dict)
    notes: str = ""
    path: Path | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, path: Path | None = None) -> "PluginManifest":
        pid = str(raw.get("id") or "").strip().lower()
        if not ID_RE.fullmatch(pid):
            raise ValueError(f"非法插件 id：{pid!r}（须匹配 {ID_RE.pattern}）")
        ch = str(raw.get("channel") or "commit").strip().lower()
        if ch not in ALLOWED_CHANNELS:
            raise ValueError(f"非法升级渠道：{ch!r}（仅允许 {sorted(ALLOWED_CHANNELS)}）")
        targets = tuple(str(t).strip().lower() for t in (raw.get("targets") or ()) if str(t).strip())
        return cls(
            id=pid,
            name=str(raw.get("name") or pid),
            version=str(raw.get("version") or "0.1.0"),
            channel=ch,
            source=str(raw.get("source") or "").strip(),
            toolchain_source=str(raw.get("toolchain_source") or "").strip(),
            direction=str(raw.get("direction") or "embedded").strip().lower(),
            targets=targets,
            enabled=bool(raw.get("enabled", False)),
            description=str(raw.get("description") or ""),
            mcp=dict(raw.get("mcp") or {}) if isinstance(raw.get("mcp"), dict) else {},
            notes=str(raw.get("notes") or ""),
            path=path,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "channel": self.channel,
            "source": self.source,
            "toolchain_source": self.toolchain_source,
            "direction": self.direction,
            "targets": list(self.targets),
            "enabled": self.enabled,
            "description": self.description,
            "mcp": dict(self.mcp),
            "notes": self.notes,
        }


def plugins_dir(root: Path, tenant_id: str | None = None) -> list[Path]:
    base = Path(root)
    dirs = [base / "plugins.d"]
    tid = (tenant_id or "").strip()
    if tid and tid != "default":
        dirs.append(base / "out" / "tenants" / tid / "plugins.d")
    return dirs


def state_path(root: Path, tenant_id: str | None = None) -> Path:
    base = Path(root)
    tid = (tenant_id or "").strip()
    if tid and tid != "default":
        return base / "out" / "tenants" / tid / "config" / "plugins.state.json"
    return base / "config" / "plugins.state.json"


def lock_path(root: Path, tenant_id: str | None = None) -> Path:
    base = Path(root)
    tid = (tenant_id or "").strip()
    if tid and tid != "default":
        return base / "out" / "tenants" / tid / "config" / "mcp.lock.json"
    return base / "config" / "mcp.lock.json"


def load_state(root: Path, tenant_id: str | None = None) -> dict[str, bool]:
    p = state_path(root, tenant_id)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        enabled_map = raw.get("enabled") if isinstance(raw, dict) else None
        if isinstance(enabled_map, dict):
            return {str(k).strip().lower(): bool(v) for k, v in enabled_map.items()}
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"[plugins] 读取状态文件失败 ({p}): {type(exc).__name__}: {exc}\n")
    return {}


def toggle_plugin(
    root: Path,
    plugin_id: str,
    enabled: bool,
    *,
    tenant_id: str | None = None,
    audit_ctx: object | None = None,
    audit: Any = None,
) -> dict[str, bool]:
    """热启停插件（仅写独立 state 文件，不改源码与清单，不卸载插件；提供 audit_ctx 时必须显式传入 audit 回调）。"""
    pid = (plugin_id or "").strip().lower()
    if not ID_RE.fullmatch(pid):
        raise ValueError(f"非法插件 id：{pid!r}")
    if audit_ctx is not None and audit is None:
        raise ValueError("提供 audit_ctx 时必须显式传入 audit 回调（已移除对 webapp.identity 的反向依赖）。")
    cur = load_state(root, tenant_id)
    cur[pid] = bool(enabled)
    atomic_write_json(
        state_path(root, tenant_id),
        {"schema_version": 1, "enabled": cur, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        mode=0o600,
    )
    if audit_ctx is not None and audit is not None:
        audit(
            audit_ctx,
            "plugin_enable" if enabled else "plugin_disable",
            pid,
            f"tenant={tenant_id or 'default'} enabled={bool(enabled)}",
        )
    return cur


def discover_plugins(root: Path, *, tenant_id: str | None = None) -> list[PluginManifest]:
    """扫描 plugins.d/*/plugin.json（租户目录可覆盖默认），自动应用 state 开关。"""
    st = load_state(root, tenant_id)
    found: dict[str, PluginManifest] = {}
    for d in plugins_dir(root, tenant_id):
        if not d.is_dir():
            continue
        for child in sorted(d.iterdir()):
            mf = child / MANIFEST_FILE
            if not child.is_dir() or not mf.is_file():
                continue
            try:
                raw = json.loads(mf.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    continue
                pm = PluginManifest.from_dict(raw, path=mf)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                sys.stderr.write(f"[plugins] 跳过无效插件清单 {mf}: {exc}\n")
                continue
            if pm.id in st:
                pm = PluginManifest.from_dict({**pm.to_dict(), "enabled": st[pm.id]}, path=mf)
            found[pm.id] = pm
    return [found[k] for k in sorted(found)]


def load_lock(root: Path, *, tenant_id: str | None = None) -> dict[str, Any]:
    p = lock_path(root, tenant_id)
    if not p.is_file():
        return {"schema_version": 1, "plugins": {}}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("plugins"), dict):
            return raw
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"[plugins] 读取锁文件失败 ({p}): {type(exc).__name__}: {exc}\n")
    return {"schema_version": 1, "plugins": {}}


def compute_tools_digest(tools: list[dict[str, Any]]) -> str:
    """计算工具清单规范化 SHA-256（用于检测升级前后或运行时工具漂移）。"""
    canon_items = []
    for t in sorted(tools or (), key=lambda x: str(x.get("name") or "")):
        canon_items.append(
            {
                "name": str(t.get("name") or ""),
                "description": str(t.get("description") or ""),
                "effects": list(t.get("effects") or ()),
                "inputSchema": t.get("inputSchema") or {},
            }
        )
    blob = json.dumps(canon_items, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def diff_tools(
    old_tools: list[dict[str, Any]],
    new_tools: list[dict[str, Any]],
    *,
    direction: str = "",
) -> dict[str, Any]:
    """比较插件升级前后工具变更，显式标出新增/升级为高危的工具。"""
    old_map = {str(t.get("name") or ""): t for t in (old_tools or ()) if t.get("name")}
    new_map = {str(t.get("name") or ""): t for t in (new_tools or ()) if t.get("name")}
    added = sorted(set(new_map) - set(old_map))
    removed = sorted(set(old_map) - set(new_map))
    changed = sorted(
        n
        for n in (set(old_map) & set(new_map))
        if json.dumps(old_map[n], sort_keys=True, default=str) != json.dumps(new_map[n], sort_keys=True, default=str)
    )
    newly_high_risk: list[dict[str, Any]] = []
    for n in (*added, *changed):
        nt = new_map[n]
        effs = policy.classify_tool_effects(
            n,
            str(nt.get("description") or ""),
            direction=direction,
            declared_effects=list(nt.get("effects") or ()) or None,
        )
        if policy.requires_approval(effs):
            newly_high_risk.append({"name": n, "effects": effs, "change": "added" if n in added else "changed"})
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "newly_high_risk": newly_high_risk,
    }


def validate_tool_manifest_entry(tool: dict[str, Any], *, direction: str = "") -> dict[str, Any]:
    """校验并规范化外部工具清单项（D4）。

    - ``rollback`` 若提供，只允许 ``gk.kernel.scope.ROLLBACK_CLASSES`` 中的三个值。
    - ``approval_required`` 永远由平台按 ``effects`` 计算，清单自称 ``false`` 无效。
    """
    from gk.kernel.scope import ROLLBACK_CLASSES

    name = str(tool.get("name") or "").strip()
    if not name:
        raise ValueError("工具清单项缺少 name")
    desc = str(tool.get("description") or "")[:300]
    declared_effects = list(tool.get("effects") or ()) or None
    effects = policy.classify_tool_effects(
        name,
        desc,
        direction=direction,
        declared_effects=declared_effects,
    )
    rollback = tool.get("rollback")
    if rollback is not None:
        rb = str(rollback).strip()
        if rb not in ROLLBACK_CLASSES:
            raise ValueError(f"工具 {name!r} 的 rollback 字段非法：{rb!r}（仅允许 {list(ROLLBACK_CLASSES)}）")
    else:
        rb = "irreversible"
    return {
        "name": name,
        "description": desc,
        "effects": effects,
        "rollback": rb,
        "approval_required": policy.requires_approval(effects),
    }


def record_upgrade_lock(
    root: Path,
    plugin_id: str,
    *,
    resolved_ref: str,
    resolved_version: str = "",
    tools: list[dict[str, Any]] | None = None,
    source: str = "",
    direction: str = "",
    ref_kind: str = "",
    tenant_id: str | None = None,
) -> dict[str, Any]:
    """升级或首次安装后写入本地 `config/mcp.lock.json`，并返回与旧 lock 的高危 diff。"""
    pid = (plugin_id or "").strip().lower()
    if not ID_RE.fullmatch(pid):
        raise ValueError(f"非法插件 id：{pid!r}")
    lock = load_lock(root, tenant_id=tenant_id)
    prev = dict(lock["plugins"].get(pid) or {})
    new_tools = list(tools or ())
    diff = diff_tools(list(prev.get("tools") or ()), new_tools, direction=direction)
    clean_ref = str(resolved_ref).strip()
    eff_ref_kind = ref_kind or _infer_ref_kind("", clean_ref)
    entry = {
        "source": source or str(prev.get("source") or ""),
        "resolved_ref": clean_ref,
        "ref_kind": eff_ref_kind,
        "resolved_version": str(resolved_version).strip(),
        "tool_schema_sha256": compute_tools_digest(new_tools),
        "tools": [validate_tool_manifest_entry(t, direction=direction) for t in new_tools if t.get("name")],
        "locked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    lock["plugins"][pid] = entry
    atomic_write_json(lock_path(root, tenant_id), lock, mode=0o600)
    return {"plugin_id": pid, "entry": entry, "diff": diff}


_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$", re.I)
_TAG_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")


def _infer_ref_kind(channel: str, resolved_ref: str) -> str:
    ref = (resolved_ref or "").strip()
    if channel == "local" or ref == "local":
        return "local"
    if _HEX_SHA_RE.fullmatch(ref):
        return "commit"
    return "tag"


def pin_mcp_args(args: list[str], resolved_ref: str) -> list[str]:
    """将 args 中 git+https://... 参数强制锁定到 resolved_ref（P-9：以锁为准覆盖旧 @ref）。"""
    ref = (resolved_ref or "").strip()
    if not ref or ref == "local":
        return list(args)
    out: list[str] = []
    for a in args:
        s = str(a)
        if s.startswith("git+https://"):
            prefix, _, tail = s.partition("://")
            if "/" in tail:
                host, _, path_part = tail.partition("/")
                base_path = path_part.split("@", 1)[0]
                out.append(f"{prefix}://{host}/{base_path}@{ref}")
            else:
                out.append(f"{s.split('@', 1)[0]}@{ref}")
        else:
            out.append(s)
    return out


def extract_git_url(pm: PluginManifest) -> str:
    """从插件清单的 mcp.args 或 source 中提取 git 仓库 URL。"""
    for a in pm.mcp.get("args") or ():
        s = str(a).strip()
        if s.startswith("git+https://"):
            return s.removeprefix("git+").split("@", 1)[0]
    if pm.source.startswith("https://"):
        return pm.source
    return ""


def extract_pinned_ref(pm: PluginManifest) -> str:
    """若 mcp.args 的 git+https:// URL 已带 @<ref>，提取该 ref。"""
    for a in pm.mcp.get("args") or ():
        s = str(a).strip()
        if s.startswith("git+https://"):
            tail = s.split("/", 3)[-1]
            if "@" in tail:
                return tail.rsplit("@", 1)[1].strip()
    return ""


def resolve_plugin_ref(pm: PluginManifest, *, ref: str = "") -> str:
    """按升级渠道（commit/tag/latest/local）将插件来源解析为可锁定的实际 ref（P-8：校验格式）。"""
    explicit = (ref or "").strip()
    if pm.channel == "local":
        return explicit or "local"
    if pm.channel == "commit":
        cand = explicit or extract_pinned_ref(pm)
        if not cand:
            raise ValueError(f"插件 {pm.id!r} 的 channel=commit，但未提供 --ref 或在 mcp.args 中写明 @<sha>")
        if not _HEX_SHA_RE.fullmatch(cand):
            raise ValueError(f"插件 {pm.id!r} 的 channel=commit 要求 40 位十六进制 SHA，实际：{cand!r}")
        return cand.lower()
    if pm.channel == "tag":
        cand = explicit or extract_pinned_ref(pm)
        if not cand:
            raise ValueError(f"插件 {pm.id!r} 的 channel=tag，但未提供 --ref 或在 mcp.args 中写明 @<tag>")
        if ".." in cand or not _TAG_REF_RE.fullmatch(cand):
            raise ValueError(f"插件 {pm.id!r} 的 tag 名称非法：{cand!r}")
        return cand
    # channel == "latest"：走远端 git ls-remote 解析为具体 commit SHA 并回写锁文件
    if explicit:
        if not _HEX_SHA_RE.fullmatch(explicit):
            raise ValueError(f"插件 {pm.id!r} 的 --ref 必须是 40 位十六进制 SHA，实际：{explicit!r}")
        return explicit.lower()
    repo_url = extract_git_url(pm)
    if not repo_url:
        raise ValueError(f"插件 {pm.id!r} 未声明可解析的 git URL（source 或 mcp.args）")
    import runtime as _rt

    res = _rt.exec_cmd(["git", "ls-remote", repo_url, "HEAD"], timeout=30.0, apply_limits=False)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"解析远端 HEAD 失败（{repo_url}）：{(res.stderr or res.stdout or '').strip()[:200]}")
    sha = res.stdout.strip().split()[0].strip()
    if not _HEX_SHA_RE.fullmatch(sha):
        raise RuntimeError(f"远端 HEAD 不是合法 40 位 SHA：{sha!r}")
    return sha.lower()


def fetch_plugin_tools(
    pm: PluginManifest,
    *,
    resolved_ref: str = "",
    root: Path | None = None,
    allow_unlisted: bool = False,
) -> list[dict[str, Any]]:
    """启动插件 MCP 并调用 tools/list 拉取实时工具清单（P-7：默认强制命令白名单）。"""
    mcp_raw = dict(pm.mcp)
    if "args" in mcp_raw and isinstance(mcp_raw["args"], list):
        mcp_raw["args"] = pin_mcp_args([str(x) for x in mcp_raw["args"]], resolved_ref)
    merged = {
        "id": pm.id,
        "name": pm.name,
        "direction": pm.direction,
        "targets": list(pm.targets),
        "enabled": True,
        "repo": pm.source,
        "description": pm.description,
        **mcp_raw,
    }
    cfg = mcp_client.McpServerConfig.from_dict(merged)
    use_strict = not bool(allow_unlisted)
    if cfg.transport != "http" and use_strict:
        mcp_client.validate_mcp_command(cfg, root=root)
    client = (
        mcp_client.McpHttpClient(cfg)
        if cfg.transport == "http"
        else mcp_client.McpStdioClient(cfg, strict_allowlist=use_strict, root=root)
    )
    try:
        client.start()
        return list(client.list_tools())
    finally:
        client.close()


def install_or_upgrade_plugin(
    root: Path,
    plugin_id: str,
    *,
    ref: str = "",
    version: str = "",
    yes: bool = False,
    allow_unlisted: bool = False,
    tenant_id: str | None = None,
    ref_resolver=None,
    tools_fetcher=None,
    confirm_fn=None,
) -> dict[str, Any]:
    """安装/升级插件：解析 channel → 拉取 tools/list → 高危 diff 确认 → 写入 mcp.lock.json。"""
    pid = (plugin_id or "").strip().lower()
    pm = next((p for p in discover_plugins(root, tenant_id=tenant_id) if p.id == pid), None)
    if pm is None:
        raise FileNotFoundError(f"未在 plugins.d/ 找到插件：{pid!r}")

    resolved_ref = ref_resolver(pm, ref=ref) if ref_resolver else resolve_plugin_ref(pm, ref=ref)
    new_tools = (
        list(tools_fetcher(pm, resolved_ref=resolved_ref, root=root))
        if tools_fetcher
        else fetch_plugin_tools(pm, resolved_ref=resolved_ref, root=root, allow_unlisted=allow_unlisted)
    )
    lock = load_lock(root, tenant_id=tenant_id)
    prev = dict(lock["plugins"].get(pid) or {})
    diff = diff_tools(list(prev.get("tools") or ()), new_tools, direction=pm.direction)

    if diff["newly_high_risk"] and not yes:
        if confirm_fn is not None:
            ok = bool(confirm_fn(diff["newly_high_risk"]))
        elif sys.stdin.isatty():
            names = ", ".join(x["name"] for x in diff["newly_high_risk"])
            ans = input(f"插件 {pid} 新增/变更以下高危工具：{names}。确认写入锁定文件？[y/N] ").strip().lower()
            ok = ans in ("y", "yes")
        else:
            ok = False
        if not ok:
            raise PermissionError(
                f"插件 {pid} 存在新增/变更高危工具 {diff['newly_high_risk']}，未获确认（非交互/CI 请显式传 --yes）"
            )

    res = record_upgrade_lock(
        root,
        pid,
        resolved_ref=resolved_ref,
        resolved_version=version or pm.version,
        tools=new_tools,
        source=pm.source or extract_git_url(pm),
        direction=pm.direction,
        ref_kind=_infer_ref_kind(pm.channel, resolved_ref),
        tenant_id=tenant_id,
    )
    return {**res, "diff": diff, "written": True}


def verify_lock(
    root: Path,
    plugin_id: str,
    live_tools: list[dict[str, Any]] | None = None,
    *,
    tenant_id: str | None = None,
) -> tuple[bool, str]:
    """校验插件是否已写入本地 `mcp.lock.json` 且运行时工具 schema 未漂移（防上游静默篡改）。

    live_tools 为 None 时仅做启动前锁定存在性校验；传入实时 tools/list 后做完整 SHA-256 哈希校验。
    """
    pid = (plugin_id or "").strip().lower()
    lock = load_lock(root, tenant_id=tenant_id)
    entry = lock["plugins"].get(pid)
    if not entry:
        return False, f"插件 {pid!r} 尚未写入本地锁定文件 mcp.lock.json"
    expected = str(entry.get("tool_schema_sha256") or "")
    if not expected:
        return False, f"插件 {pid!r} 锁定记录缺少 tool_schema_sha256"
    ref_kind = str(entry.get("ref_kind") or _infer_ref_kind("", str(entry.get("resolved_ref") or "")))
    warn_suffix = " (warning: ref_kind=tag 可被上游移动，建议锁定 40 位 commit SHA)" if ref_kind == "tag" else ""
    if live_tools is None:
        return True, f"locked{warn_suffix}"
    actual = compute_tools_digest(live_tools)
    if expected != actual:
        return False, f"插件 {pid!r} 工具 schema 哈希漂移（expected={expected[:12]} actual={actual[:12]}）"
    return True, f"ok{warn_suffix}"


def plugin_mcp_ids(root: Path, *, tenant_id: str | None = None) -> set[str]:
    """返回当前由 plugins.d 提供（未被 config/mcp.json 覆盖）的已启用插件 id 集合。"""
    override_ids = {cfg.id for cfg in mcp_client.load_mcp_servers(root, tenant_id=tenant_id)}
    return {
        pm.id
        for pm in discover_plugins(root, tenant_id=tenant_id)
        if pm.enabled and pm.mcp and pm.id not in override_ids
    }


def effective_mcp_configs(root: Path, *, tenant_id: str | None = None) -> list[mcp_client.McpServerConfig]:
    """合并 config/mcp.json 与已启用的 plugins.d/* 清单（去重，config/mcp.json 优先，自动套用锁定的 ref）。"""
    by_id: dict[str, mcp_client.McpServerConfig] = {}
    for cfg in mcp_client.load_mcp_servers(root, tenant_id=tenant_id):
        by_id[cfg.id] = cfg
    lock_plugins = load_lock(root, tenant_id=tenant_id).get("plugins") or {}
    for pm in discover_plugins(root, tenant_id=tenant_id):
        if not pm.enabled or not pm.mcp or pm.id in by_id:
            continue
        mcp_raw = dict(pm.mcp)
        lk = lock_plugins.get(pm.id)
        if isinstance(lk, dict) and lk.get("resolved_ref") and isinstance(mcp_raw.get("args"), list):
            orig_args = [str(x) for x in mcp_raw["args"]]
            locked_ref = str(lk["resolved_ref"]).strip()
            existing_ref = extract_pinned_ref(pm)
            if existing_ref and locked_ref and locked_ref != "local" and existing_ref.lower() != locked_ref.lower():
                sys.stderr.write(
                    f"[plugins] {pm.id} 清单 ref ({existing_ref[:12]}) 与 mcp.lock.json ({locked_ref[:12]}) 不一致，已强制以锁为准\n"
                )
            mcp_raw["args"] = pin_mcp_args(orig_args, locked_ref)
        merged = {
            "id": pm.id,
            "name": pm.name,
            "direction": pm.direction,
            "targets": list(pm.targets),
            "enabled": True,
            "repo": pm.source,
            "description": pm.description,
            **mcp_raw,
        }
        by_id[pm.id] = mcp_client.McpServerConfig.from_dict(merged)
    return list(by_id.values())


def _cli_main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="gongkong 可插拔插件与 mcp.lock.json 管理工具")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出所有 plugins.d/* 插件及启用/锁定状态")
    en = sub.add_parser("enable", help="热启用插件（仅写 config/plugins.state.json）")
    en.add_argument("plugin_id")
    dis = sub.add_parser("disable", help="热禁用插件（不卸载）")
    dis.add_argument("plugin_id")
    for sub_name, help_text in (
        ("install", "安装插件：解析 channel、拉取 tools/list、复核高危 diff 并写入 config/mcp.lock.json"),
        ("upgrade", "升级插件：重新解析 channel、输出高危 diff 并更新 config/mcp.lock.json"),
        ("lock", "为插件刷新/写入 config/mcp.lock.json 锁定记录"),
    ):
        sp = sub.add_parser(sub_name, help=help_text)
        sp.add_argument("plugin_id")
        sp.add_argument("--ref", default="", help="显式指定 git commit SHA 或 tag")
        sp.add_argument("--version", default="", help="可选记录的版本号")
        sp.add_argument("--yes", action="store_true", help="跳过新增高危工具的交互确认（CI 使用）")
        sp.add_argument(
            "--allow-unlisted",
            action="store_true",
            help="显式允许在安装探测阶段执行不在白名单内的 MCP 命令（高危，默认拒绝）",
        )
    args = parser.parse_args(argv)

    if args.cmd == "list":
        lock = load_lock(root)["plugins"]
        for pm in discover_plugins(root):
            lk = lock.get(pm.id)
            lk_info = f"locked={lk['resolved_ref'][:12]}" if lk else "unlocked"
            print(
                f"- {pm.id} [{pm.direction} -> {','.join(pm.targets) or '(none)'}] "
                f"enabled={pm.enabled} channel={pm.channel} version={pm.version} {lk_info}"
            )
        return 0
    if args.cmd == "enable":
        toggle_plugin(root, args.plugin_id, True)
        print(
            f"已启用插件 {args.plugin_id}（如需连接真机仍须 GK_ALLOW_LIVE=1；运行时须先通过 install/lock 写入 mcp.lock.json）"
        )
        return 0
    if args.cmd == "disable":
        toggle_plugin(root, args.plugin_id, False)
        print(f"已禁用插件 {args.plugin_id}")
        return 0
    if args.cmd in ("install", "upgrade", "lock"):
        try:
            res = install_or_upgrade_plugin(
                root,
                args.plugin_id,
                ref=args.ref,
                version=args.version,
                yes=bool(args.yes),
                allow_unlisted=bool(args.allow_unlisted),
            )
        except Exception as exc:  # noqa: BLE001
            print(f"操作失败：{exc}", file=sys.stderr)
            return 1
        diff = res["diff"]
        print(
            f"已锁定插件 {res['plugin_id']} ref={res['entry']['resolved_ref'][:12]} "
            f"sha256={res['entry']['tool_schema_sha256'][:12]} "
            f"(added={len(diff['added'])}, removed={len(diff['removed'])}, changed={len(diff['changed'])}, "
            f"newly_high_risk={len(diff['newly_high_risk'])})"
        )
        for item in diff["newly_high_risk"]:
            print(f"  [高危] {item['change']} {item['name']} -> {item['effects']}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
