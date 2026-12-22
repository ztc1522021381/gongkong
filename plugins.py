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
    channel: str = "latest"
    source: str = ""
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
        ch = str(raw.get("channel") or "latest").strip().lower()
        if ch not in ALLOWED_CHANNELS:
            raise ValueError(f"非法升级渠道：{ch!r}（仅允许 {sorted(ALLOWED_CHANNELS)}）")
        targets = tuple(str(t).strip().lower() for t in (raw.get("targets") or ()) if str(t).strip())
        return cls(
            id=pid,
            name=str(raw.get("name") or pid),
            version=str(raw.get("version") or "0.1.0"),
            channel=ch,
            source=str(raw.get("source") or "").strip(),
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
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def toggle_plugin(root: Path, plugin_id: str, enabled: bool, *, tenant_id: str | None = None) -> dict[str, bool]:
    """热启停插件（仅写独立 state 文件，不改源码与清单，不卸载插件）。"""
    pid = (plugin_id or "").strip().lower()
    if not ID_RE.fullmatch(pid):
        raise ValueError(f"非法插件 id：{pid!r}")
    cur = load_state(root, tenant_id)
    cur[pid] = bool(enabled)
    atomic_write_json(
        state_path(root, tenant_id),
        {"schema_version": 1, "enabled": cur, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        mode=0o600,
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
    except (OSError, json.JSONDecodeError):
        pass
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


def record_upgrade_lock(
    root: Path,
    plugin_id: str,
    *,
    resolved_ref: str,
    resolved_version: str = "",
    tools: list[dict[str, Any]] | None = None,
    source: str = "",
    direction: str = "",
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
    entry = {
        "source": source or str(prev.get("source") or ""),
        "resolved_ref": str(resolved_ref).strip(),
        "resolved_version": str(resolved_version).strip(),
        "tool_schema_sha256": compute_tools_digest(new_tools),
        "tools": [
            {
                "name": str(t.get("name") or ""),
                "description": str(t.get("description") or "")[:300],
                "effects": policy.classify_tool_effects(
                    str(t.get("name") or ""),
                    str(t.get("description") or ""),
                    direction=direction,
                    declared_effects=list(t.get("effects") or ()) or None,
                ),
            }
            for t in new_tools
            if t.get("name")
        ],
        "locked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    lock["plugins"][pid] = entry
    atomic_write_json(lock_path(root, tenant_id), lock, mode=0o600)
    return {"plugin_id": pid, "entry": entry, "diff": diff}


def verify_lock(
    root: Path,
    plugin_id: str,
    live_tools: list[dict[str, Any]],
    *,
    tenant_id: str | None = None,
) -> tuple[bool, str]:
    """校验运行时工具 schema 是否与本地 `mcp.lock.json` 一致（防上游静默篡改）。"""
    pid = (plugin_id or "").strip().lower()
    lock = load_lock(root, tenant_id=tenant_id)
    entry = lock["plugins"].get(pid)
    if not entry:
        return False, f"插件 {pid!r} 尚未写入本地锁定文件 mcp.lock.json"
    expected = str(entry.get("tool_schema_sha256") or "")
    actual = compute_tools_digest(live_tools)
    if expected != actual:
        return False, f"插件 {pid!r} 工具 schema 哈希漂移（expected={expected[:12]} actual={actual[:12]}）"
    return True, "ok"


def effective_mcp_configs(root: Path, *, tenant_id: str | None = None) -> list[mcp_client.McpServerConfig]:
    """合并 config/mcp.json 与已启用的 plugins.d/* 清单（去重，config/mcp.json 优先）。"""
    by_id: dict[str, mcp_client.McpServerConfig] = {}
    for cfg in mcp_client.load_mcp_servers(root, tenant_id=tenant_id):
        by_id[cfg.id] = cfg
    for pm in discover_plugins(root, tenant_id=tenant_id):
        if not pm.enabled or not pm.mcp or pm.id in by_id:
            continue
        merged = {
            "id": pm.id,
            "name": pm.name,
            "direction": pm.direction,
            "targets": list(pm.targets),
            "enabled": True,
            "repo": pm.source,
            "description": pm.description,
            **pm.mcp,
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
        print(f"已启用插件 {args.plugin_id}（如需连接真机仍须 GK_ALLOW_LIVE=1）")
        return 0
    if args.cmd == "disable":
        toggle_plugin(root, args.plugin_id, False)
        print(f"已禁用插件 {args.plugin_id}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli_main())
