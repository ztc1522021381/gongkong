#!/usr/bin/env python
"""plc-lab MCP stdio server.

Exposes the six PLC tools to any MCP client (DSH, Claude, Cline, Codex, ...)
over newline-delimited JSON-RPC 2.0. No third-party dependency: the MCP stdio
transport is a text protocol, so the whole server is this file plus tools.py.

Run:
    <repo>/.venv/Scripts/python.exe <repo>/mcp_server.py

Client config (DSH: Plugins -> MCP, or a bundle with @deepseek-ai/dsh-mcp-client).
把 <REPO> 换成本仓库克隆后的绝对路径（不要写死某台机器的盘符）:
    {
      "mcpServers": {
        "plc-lab": {
          "command": "<REPO>\\\\.venv\\\\Scripts\\\\python.exe",
          "args": ["<REPO>\\\\mcp_server.py"],
          "env": {"PLC_LAB_PROJECT": "q2"}
        }
      }
    }

Support matrix: Windows + Git LFS（bin/plc.exe 必须是 LFS 真文件，不是指针）.
指针状态下 simulate_st 会返回「未判定」，不会假装通过。

Protocol notes:
  * stdout carries JSON-RPC only; diagnostics go to stderr.
  * tools/call returns {"content": [...], "isError": bool}, matching MCP 2024-11-05.
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from tools import ToolBox, build_toolbox  # noqa: E402
import run_plc  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "gongkong", "version": "2.0.0"}
INSTRUCTIONS = (
    "IEC 61131-3 Structured Text workbench. Loop: validate_st -> simulate_st -> "
    "read the trace -> fix. simulate_st returns a three-state verdict: "
    "pass / fail / undetermined. undetermined means some interlock rule was "
    "unparseable or never triggered — it is NOT a pass. A program is finished "
    "only when verdict == pass."
)
AUDIT = ROOT / "out" / "audit.jsonl"


def _toolbox() -> ToolBox:
    """工作区。

    - GONGKONG_DIRECTION=embedded：挂载嵌入式工作区 + 可选 Keil/Cube/外部 MCP 桥。
    - 默认 PLC：环境变量 PLC_LAB_PROJECT=projects/<id> 时绑定该项目的点表，simulate_st 会额外跑
      独立联锁/安全判定；不给就用没有点表的临时项目目录，独立判定明确回「未执行」。
    """
    direction = (os.environ.get("GONGKONG_DIRECTION") or "plc").strip().lower()
    if direction == "embedded":
        import importlib.util as _iu  # noqa: PLC0415

        _spec = _iu.spec_from_file_location(
            "embedded_desktop_bridge",
            ROOT / "directions" / "embedded" / "desktop_bridge.py",
        )
        desktop_bridge = _iu.module_from_spec(_spec)
        sys.modules["embedded_desktop_bridge"] = desktop_bridge
        try:
            _spec.loader.exec_module(desktop_bridge)
        finally:
            sys.modules.pop("embedded_desktop_bridge", None)

        work = Path(os.environ.get("STM32_WORK_DIR") or (ROOT / "projects" / "scratch"))
        return desktop_bridge.build_embedded_toolbox(work, root_dir=ROOT)

    pid = (os.environ.get("PLC_LAB_PROJECT") or "").strip()
    if pid:
        import registry  # noqa: PLC0415

        return build_toolbox(registry.project_dir(pid), run_plc)
    return build_toolbox(ROOT / "projects" / "scratch", run_plc)


def log(message: str) -> None:
    sys.stderr.write(f"[plc-lab-mcp] {message}\n")
    sys.stderr.flush()


def send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def ok(msg_id, result: dict) -> None:
    send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def err(msg_id, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def tool_list(box: ToolBox) -> list[dict]:
    out = []
    for schema in box.schemas():
        fn = schema["function"]
        out.append(
            {
                "name": fn["name"],
                "description": fn.get("description", ""),
                "inputSchema": fn.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return out


def handle(box: ToolBox, msg: dict) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    is_notification = "id" not in msg

    if method == "initialize":
        ok(
            msg_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": INSTRUCTIONS,
            },
        )
        return
    if method in ("notifications/initialized", "initialized"):
        return
    if method == "ping":
        ok(msg_id, {})
        return
    if method == "tools/list":
        ok(msg_id, {"tools": tool_list(box)})
        return
    if method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name") or ""
        args = params.get("arguments") or {}
        try:
            result = box.call(name, args)
            text = result.content
            if result.data:
                text += "\n\n" + json.dumps(result.data, ensure_ascii=False, indent=1)
            ok(msg_id, {"content": [{"type": "text", "text": text}], "isError": not result.ok})
        except Exception as exc:  # noqa: BLE001
            log(f"tool {name} raised: {exc}\n{traceback.format_exc()}")
            ok(
                msg_id,
                {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                },
            )
        return

    if is_notification:
        return
    err(msg_id, -32601, f"method not found: {method}")


def main() -> int:
    box = _toolbox()
    log(f"ready, plc.exe={box.plc_exe}, tools={len(box.schemas())}, workspace={box.project_dir}")
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            log(f"bad json: {exc}")
            continue
        try:
            handle(box, msg)
        except Exception as exc:  # noqa: BLE001
            log(f"handler failed: {exc}\n{traceback.format_exc()}")
    try:
        n = box.dump_audit(AUDIT)
        if n:
            log(f"audit {n} rows -> {AUDIT}")
    except OSError as exc:
        log(f"audit dump failed: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
