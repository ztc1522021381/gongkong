"""导出已配置 MCP 服务的全量 tools/list 清单（R9）。

用法：
    python tools/dump_mcp_tools.py              # 只导出当前 enabled=true 的服务
    python tools/dump_mcp_tools.py --merge      # 合并进 tools/mcp_tool_inventory.json（保留已有显式决策）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client as MC  # noqa: E402
import policy  # noqa: E402


def dump_enabled() -> list[dict]:
    out: list[dict] = []
    for cfg in MC.load_mcp_servers(ROOT):
        if not cfg.enabled:
            continue
        client = MC.McpHttpClient(cfg) if cfg.transport == "http" else MC.McpStdioClient(cfg, root=ROOT)
        try:
            client.start()
            for t in client.list_tools():
                name = str(t.get("name") or "")
                desc = str(t.get("description") or "")
                effects = policy.classify_tool_effects(name, desc, direction=cfg.direction)
                if policy.is_forbidden_tool(name):
                    decision = "forbidden"
                elif policy.requires_approval(effects):
                    decision = "deny_by_default"
                elif policy.is_effect_auto_allowed(effects):
                    decision = "allow_read"
                else:
                    decision = "deny_by_default"
                out.append(
                    {
                        "server": cfg.id,
                        "name": name,
                        "effects": effects,
                        "decision": decision,
                    }
                )
        finally:
            client.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--merge", action="store_true")
    args = ap.parse_args()
    rows = dump_enabled()
    if args.merge:
        inv_path = ROOT / "tools" / "mcp_tool_inventory.json"
        inv = (
            json.loads(inv_path.read_text(encoding="utf-8"))
            if inv_path.is_file()
            else {"schema_version": 1, "tools": []}
        )
        existing = {(r["server"], r["name"]): r for r in inv.get("tools") or []}
        for r in rows:
            existing.setdefault((r["server"], r["name"]), r)
        inv["tools"] = sorted(existing.values(), key=lambda x: (x["server"], x["name"]))
        inv_path.write_text(json.dumps(inv, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"merged {len(rows)} tool(s), total={len(inv['tools'])}")
    else:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
