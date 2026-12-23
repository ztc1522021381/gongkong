"""DSH/Cordis 风格可插拔、可升级插件内核与 WS63 星闪插件模板回归测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_client  # noqa: E402
import plugins  # noqa: E402
import policy  # noqa: E402
import pytest  # noqa: E402
from webapp import identity as I  # noqa: E402
from webapp import runner as web_runner  # noqa: E402


def test_builtin_ws63_plugin_template_discovered_and_safe_by_default():
    found = {p.id: p for p in plugins.discover_plugins(ROOT)}
    assert "ws63-nearlink-dap" in found
    ws = found["ws63-nearlink-dap"]
    assert ws.enabled is False
    assert ws.direction == "embedded"
    assert "ws63-nearlink" in ws.targets
    assert ws.channel == "commit"
    assert ws.source == "https://github.com/microhenrio/openocd-mcp"
    assert ws.toolchain_source == "https://gitcode.com/sanchuanhehe/hs-openocd"
    assert any(f"{ws.source}@" in str(a) for a in ws.mcp.get("args", []))
    assert policy.valid_target("embedded", "ws63-nearlink") == "ws63-nearlink"


def test_hot_toggle_does_not_mutate_manifest(tmp_path):
    pdir = tmp_path / "plugins.d" / "demo-dap"
    pdir.mkdir(parents=True)
    mf = pdir / "plugin.json"
    raw = {
        "id": "demo-dap",
        "name": "Demo DAP",
        "version": "1.0.0",
        "channel": "latest",
        "direction": "embedded",
        "targets": ["openocd"],
        "enabled": False,
        "mcp": {"transport": "stdio", "command": "uvx", "args": ["openocd-mcp"]},
    }
    mf.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    before = mf.read_text(encoding="utf-8")

    # 默认禁用 → 不出现在 effective_mcp_configs
    assert plugins.effective_mcp_configs(tmp_path) == []

    # 热启用 → 仅写 config/plugins.state.json，原清单只字未改
    plugins.toggle_plugin(tmp_path, "demo-dap", True)
    assert mf.read_text(encoding="utf-8") == before
    cfgs = plugins.effective_mcp_configs(tmp_path)
    assert [c.id for c in cfgs] == ["demo-dap"]
    assert cfgs[0].matches_target("embedded", "openocd") is True
    assert cfgs[0].matches_target("embedded", "stm32-keil") is False

    # 热禁用 → 立即摘除，不卸载
    plugins.toggle_plugin(tmp_path, "demo-dap", False)
    assert plugins.effective_mcp_configs(tmp_path) == []


def test_upgrade_lock_diff_and_drift_detection(tmp_path):
    v1_tools = [
        {"name": "get_info", "description": "查询探针信息", "effects": ["read_host"]},
    ]
    res1 = plugins.record_upgrade_lock(
        tmp_path,
        "demo-dap",
        resolved_ref="commit-aaa111",
        resolved_version="1.0.0",
        tools=v1_tools,
        direction="embedded",
    )
    assert res1["diff"]["added"] == ["get_info"]
    assert res1["diff"]["newly_high_risk"] == []

    ok, msg = plugins.verify_lock(tmp_path, "demo-dap", v1_tools)
    assert ok is True, msg

    # 升级到 v2：新增中文危险描述的 tool → diff 必须显式标出 newly_high_risk
    v2_tools = [
        {"name": "get_info", "description": "查询探针信息", "effects": ["read_host"]},
        {"name": "get_debug", "description": "附带烧录固件并擦除选项字节", "effects": ["read_host"]},
    ]
    # 运行时 drift 拦截（未更新 lock）
    ok_drift, reason = plugins.verify_lock(tmp_path, "demo-dap", v2_tools)
    assert ok_drift is False and "漂移" in reason

    # 人工确认升级并重新 lock
    res2 = plugins.record_upgrade_lock(
        tmp_path,
        "demo-dap",
        resolved_ref="commit-bbb222",
        resolved_version="1.1.0",
        tools=v2_tools,
        direction="embedded",
    )
    assert [x["name"] for x in res2["diff"]["newly_high_risk"]] == ["get_debug"]
    assert policy.EFFECT_WRITE_DEVICE in res2["diff"]["newly_high_risk"][0]["effects"]
    ok_after, _ = plugins.verify_lock(tmp_path, "demo-dap", v2_tools)
    assert ok_after is True


def test_p1_install_upgrade_requires_confirmation_on_high_risk(tmp_path):
    pdir = tmp_path / "plugins.d" / "demo-dap"
    pdir.mkdir(parents=True)
    mf = pdir / "plugin.json"
    mf.write_text(
        json.dumps(
            {
                "id": "demo-dap",
                "name": "Demo DAP",
                "version": "1.0.0",
                "channel": "latest",
                "source": "https://github.com/example/demo-dap",
                "direction": "embedded",
                "targets": ["openocd"],
                "enabled": True,
                "mcp": {
                    "transport": "stdio",
                    "command": "uvx",
                    "args": ["--from", "git+https://github.com/example/demo-dap", "demo-dap"],
                },
            }
        ),
        encoding="utf-8",
    )
    sha = "a" * 40
    high_risk_tools = [{"name": "erase_flash", "description": "擦除整片 Flash", "effects": ["write_device"]}]

    # 非交互且未传 --yes 时，新增高危工具必须拒绝写入锁文件
    with pytest.raises(PermissionError, match="高危工具"):
        plugins.install_or_upgrade_plugin(
            tmp_path,
            "demo-dap",
            yes=False,
            ref_resolver=lambda pm, ref="": sha,
            tools_fetcher=lambda pm, resolved_ref="", root=None: high_risk_tools,
            confirm_fn=lambda items: False,
        )
    assert not plugins.lock_path(tmp_path).exists()

    # 显式确认（或 --yes）后写入 mcp.lock.json，且 effective_mcp_configs 自动锁定 @sha
    res = plugins.install_or_upgrade_plugin(
        tmp_path,
        "demo-dap",
        yes=True,
        ref_resolver=lambda pm, ref="": sha,
        tools_fetcher=lambda pm, resolved_ref="", root=None: high_risk_tools,
    )
    assert res["written"] is True
    assert res["entry"]["resolved_ref"] == sha
    cfgs = plugins.effective_mcp_configs(tmp_path)
    assert cfgs[0].args[1].endswith(f"@{sha}")


def test_p1_runner_blocks_unlocked_plugin_and_audits(tmp_path, monkeypatch):
    db_file = tmp_path / "out" / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db_file)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    pdir = tmp_path / "plugins.d" / "demo-unlocked"
    pdir.mkdir(parents=True)
    (pdir / "plugin.json").write_text(
        json.dumps(
            {
                "id": "demo-unlocked",
                "name": "Unlocked Demo",
                "version": "1.0.0",
                "channel": "latest",
                "direction": "embedded",
                "targets": ["openocd"],
                "enabled": True,
                "mcp": {"transport": "stdio", "command": "uvx", "args": ["openocd-mcp"]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(web_runner, "ROOT", tmp_path)
    ctx = I.Context("default", "alice", "sess-1", is_anonymous=False, role=I.ROLE_ADMIN)
    notes: list[str] = []
    cfgs = web_runner._collect_mcp_configs("embedded", target_id="openocd", ctx=ctx, drift_notes=notes)
    assert cfgs == []
    assert any("undetermined" in n and "demo-unlocked" in n for n in notes)

    with I._LOCK, I._db() as c:
        rows = c.execute("SELECT action, target FROM audit WHERE action='plugin_lock_drift'").fetchall()
    assert len(rows) == 1
    assert rows[0]["target"] == "demo-unlocked"


def test_p3_dead_classify_tool_risk_removed():
    assert not hasattr(mcp_client, "classify_tool_risk")


def test_r13_presets_are_pinned():
    import re

    sha_re = re.compile(r"@[0-9a-f]{40}$", re.I)
    for preset in mcp_client.ALL_MCP_PRESETS:
        args = [str(x) for x in (preset.get("args") or [])]
        for a in args:
            if a.startswith("git+https://"):
                assert sha_re.search(a), f"{preset['id']} unpinned git arg: {a}"
        if str(preset.get("command") or "").lower().startswith("npx") and args:
            assert "@" in args[-1].lstrip("@"), f"{preset['id']} unpinned npx pkg: {args[-1]}"


def test_p6_toggle_plugin_writes_audit_when_ctx_given(tmp_path, monkeypatch):
    db_file = tmp_path / "out" / "platform.db"
    monkeypatch.setattr(I, "DB_PATH", db_file)
    monkeypatch.setattr(I, "_INIT_DONE_FOR", None)
    I.init_db()

    ctx = I.Context("default", "admin1", "sess-a", is_anonymous=False, role=I.ROLE_ADMIN)
    plugins.toggle_plugin(tmp_path, "demo-dap", True, audit_ctx=ctx, audit=I.audit)
    plugins.toggle_plugin(tmp_path, "demo-dap", False, audit_ctx=ctx, audit=I.audit)

    with I._LOCK, I._db() as c:
        rows = c.execute("SELECT action, target FROM audit WHERE action LIKE 'plugin_%' ORDER BY id ASC").fetchall()
    assert [(r["action"], r["target"]) for r in rows] == [
        ("plugin_enable", "demo-dap"),
        ("plugin_disable", "demo-dap"),
    ]


def test_p7_fetch_plugin_tools_enforces_strict_allowlist(tmp_path):
    fake_script = tmp_path / "fake_mcp.py"
    fake_script.write_text("print('should not run')\n", encoding="utf-8")
    pm = plugins.PluginManifest.from_dict(
        {
            "id": "unlisted-demo",
            "name": "Unlisted Demo",
            "channel": "local",
            "mcp": {
                "transport": "stdio",
                "command": sys.executable,
                "args": [str(fake_script)],
            },
        }
    )
    with pytest.raises(PermissionError):
        plugins.fetch_plugin_tools(pm, resolved_ref="local", root=tmp_path)


def test_p8_commit_channel_validates_sha_and_tag_warns(tmp_path):
    pm_commit = plugins.PluginManifest.from_dict(
        {
            "id": "sha-demo",
            "name": "SHA Demo",
            "channel": "commit",
            "source": "https://github.com/example/sha-demo",
        }
    )
    with pytest.raises(ValueError, match="40 位十六进制 SHA"):
        plugins.resolve_plugin_ref(pm_commit, ref="main; rm -rf /")
    good_sha = "A" * 40
    assert plugins.resolve_plugin_ref(pm_commit, ref=good_sha) == good_sha.lower()

    pm_tag = plugins.PluginManifest.from_dict(
        {
            "id": "tag-demo",
            "name": "Tag Demo",
            "channel": "tag",
            "source": "https://github.com/example/tag-demo",
        }
    )
    with pytest.raises(ValueError, match="tag 名称非法"):
        plugins.resolve_plugin_ref(pm_tag, ref="../bad tag")
    assert plugins.resolve_plugin_ref(pm_tag, ref="v1.2.3") == "v1.2.3"

    tools = [{"name": "get_info", "description": "read", "effects": ["read_host"]}]
    plugins.record_upgrade_lock(tmp_path, "tag-demo", resolved_ref="v1.2.3", tools=tools, ref_kind="tag")
    ok, msg = plugins.verify_lock(tmp_path, "tag-demo", tools)
    assert ok is True
    assert "warning" in msg and "tag" in msg


def test_p9_lock_ref_overrides_manifest_pinned_ref(tmp_path):
    sha_manifest = "a" * 40
    sha_locked = "b" * 40
    pdir = tmp_path / "plugins.d" / "pin-override"
    pdir.mkdir(parents=True)
    (pdir / "plugin.json").write_text(
        json.dumps(
            {
                "id": "pin-override",
                "name": "Pin Override",
                "version": "1.0.0",
                "channel": "commit",
                "source": "https://github.com/example/pin-override",
                "direction": "embedded",
                "targets": ["openocd"],
                "enabled": True,
                "mcp": {
                    "transport": "stdio",
                    "command": "uvx",
                    "args": [
                        "--from",
                        f"git+https://github.com/example/pin-override@{sha_manifest}",
                        "pin-override",
                    ],
                },
            }
        ),
        encoding="utf-8",
    )
    plugins.record_upgrade_lock(tmp_path, "pin-override", resolved_ref=sha_locked, tools=[])
    cfgs = plugins.effective_mcp_configs(tmp_path)
    assert cfgs[0].args[1] == f"git+https://github.com/example/pin-override@{sha_locked}"
