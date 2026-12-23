"""控制台的 JSON 接口。每个函数返回要序列化成 JSON 的 dict。

约定：
- 项目 id 一律过 registry.project_dir() 白名单，非法名抛 ValueError（server 转 400）。
- 找不到项目抛 FileNotFoundError（404），越权抛 PermissionError（403），
  参数不对抛 ValueError（400），其它异常 500。映射在 server.py 里统一做。
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import llm
import mcp_client
import points
import registry
import replay
import skills
import specgen
import threshold_search as tune_mod
import trend as signal_mod

from . import state
from .history import compute_stats, read_history

ROOT = Path(__file__).resolve().parent.parent
LLM_JSON = ROOT / "config" / "llm.json"

# 大模型接口预设：界面「⚙ 模型」里一键填 base_url / model
LLM_PRESETS = [
    {"name": "DSH 代理（默认）", "base_url": "http://127.0.0.1:18080", "model": "deepseek-chat", "key": "local"},
    {"name": "DeepSeek 官方", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "key": ""},
    {
        "name": "通义千问",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-plus",
        "key": "",
    },
    {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4-flash", "key": ""},
    {"name": "Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k", "key": ""},
    {"name": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "key": ""},
    {"name": "本地 Ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b", "key": "ollama"},
]


def _pid(value) -> str:
    """取并校验项目 id。"""
    pid = (value or "").strip() if isinstance(value, str) else ""
    if not pid:
        raise ValueError("缺少项目 id")
    registry.project_dir(pid)  # 非法名在这里就拦掉
    return pid


def session_key(ctx: object | None, params: dict | None = None) -> str:
    """统一会话标识（阶段 2.5）：登录态强绑定服务端 Context，匿名态才允许使用请求参数。"""
    if ctx is not None and not getattr(ctx, "is_anonymous", True) and getattr(ctx, "session_id", ""):
        return f"{getattr(ctx, 'tenant_id', 'default')}:{ctx.session_id}"[:64]
    p = params or {}
    v = p.get("session")
    return v.strip()[:64] if isinstance(v, str) else ""


def _sid(params: dict | None) -> str:
    """会话 id：委托 session_key(ctx, params)。"""
    p = params or {}
    return session_key(p.get("_ctx"), p)


def _llm_public() -> dict:
    try:
        cur = llm.LlmConfig.load(str(ROOT)).public()
    except Exception as e:  # noqa: BLE001 - 没配 key 也要能开界面
        cur = {"has_key": False, "error": str(e)[:120]}
    return {"current": cur, "presets": LLM_PRESETS, "source": "llm.json" if LLM_JSON.exists() else ".env"}


# ------------------------------------------------------------------ GET ----
# GET 处理器统一收 params（query 解析结果）；用不到的也要收，免得路由层多传参数报错。
def projects(params: dict | None = None) -> dict:
    return {"projects": registry.list_projects()}


def llm_config(params: dict | None = None) -> dict:
    return _llm_public()


def history(params: dict | None = None, ctx=None) -> dict:
    from . import store

    eff_ctx = ctx or (params or {}).get("_ctx")
    if eff_ctx is not None:
        rows = store.read_history(eff_ctx, 40)
        if rows or getattr(eff_ctx, "tenant_id", "default") != "default":
            return {"rows": rows}
    return {"rows": read_history(40)}


def stats(params: dict | None = None, ctx=None) -> dict:
    from . import store

    eff_ctx = ctx or (params or {}).get("_ctx")
    if eff_ctx is not None:
        rows = store.read_history(eff_ctx, 200)
        if rows or getattr(eff_ctx, "tenant_id", "default") != "default":
            return compute_stats(rows)
    return compute_stats(read_history(200))


def project_points(params: dict) -> dict:
    task = _pid(params.get("task") or "q1")
    sid = _sid(params)
    spec = registry.load_spec(task)
    src = state.get_code(sid, task) or registry.load_source(task)
    demo = replay.DEMO.get(task) or spec.get("demo") or {"cycles": 200, "injections": {}}
    return {
        **spec,
        "consistency": points.check_consistency(spec, src),
        "code_source": "agent" if state.get_code(sid, task) else "project",
        "demo": demo,
        "fault_rows": replay.read_faults(task, 50),
        "has_spec_bak": (registry.project_dir(task) / "spec.json.bak").exists(),
        "has_tests": bool(spec.get("tests")),
        "test_results": registry.load_test_results(task),
        "spec_hash": registry.spec_hash(spec),
    }


def auth_status(params: dict | None = None, ctx=None) -> dict:
    """登录状态、模型分类、两层角色（admin/user）与额度。

    关键：只有配了自己的 key/反代时才需要登录与余额。
    平台默认模型自用 —— 页面不显示登录入口，也不显示余额。
    """
    from . import identity as I
    from . import llm_scope

    scope = llm_scope.current_scope(str(ROOT))
    # 登录开关只看 DSH_AUTH，绝不因删除 config/llm.json 而静默关闭（R10）
    req_login = I.is_required()
    eff_ctx = ctx or I.anonymous_context(_sid(params))
    return {
        "required": req_login,
        "mode": I.auth_mode(),
        "cookie": I.SESSION_COOKIE,
        "scope": scope,
        "role": I.normalize_role(getattr(eff_ctx, "role", I.ROLE_USER)),
        "can_switch_role": I.role_switch_enabled() and not req_login,
        "audit_chain_ok": I.audit_chain_status(),
    }


def auth_role(body: dict, ctx=None) -> dict:
    """两层角色切换。

    安全约束：
      - 强制登录模式下角色由服务端账号决定，禁止切换；
      - 默认模式下同样禁止前端自助升权为 admin，仅当显式开启 GK_ALLOW_ROLE_SWITCH=1
        （或 --allow-role-switch）时允许本地演示切换。
    """
    from . import identity as I

    if I.is_required():
        raise PermissionError("账号登录模式下角色由服务端账号决定，禁止切换")
    if not I.role_switch_enabled():
        raise PermissionError("默认模式下禁止自助切换角色（如需管理员请使用 --admin 或 GK_DEFAULT_ROLE=admin 启动）")
    role = I.normalize_role(body.get("role"))
    eff_ctx_in = ctx or body.get("_ctx")
    sid = _sid(body) or (eff_ctx_in.session_id if eff_ctx_in else "") or "local"
    eff = state.set_role(sid, role)
    eff_ctx = I.anonymous_context(sid, eff)
    I.audit(eff_ctx, "role_switch", eff, f"切换为{I.ROLE_LABELS[eff]}")
    return {"ok": True, "role": eff, "label": I.ROLE_LABELS[eff]}


def auth_me(params: dict, ctx) -> dict:
    """当前身份与余额。"""
    from . import credits as C
    from . import llm_scope

    scope = llm_scope.current_scope(str(ROOT))
    return {
        "context": ctx.as_dict(),
        "scope": scope,
        # 自用模型没有余额概念（不产生外部费用）
        "balance": None if (ctx.is_anonymous or not scope["needs_identity"]) else C.balance(ctx),
        "run_cap": C.RUN_CAP,
        "rates": {"tokens_per_credit": C.TOKENS_PER_CREDIT, "cpu_seconds_per_credit": C.CPU_SECONDS_PER_CREDIT},
    }


# 登录失败限速（防暴力破解）
_LOGIN_LOCK = threading.Lock()
_LOGIN_FAILS: dict[str, list[float]] = {}
_LOGIN_WINDOW_S = 300.0
_LOGIN_MAX_FAILS = 5


def _check_and_reserve_login_keys(keys: list[str]) -> None:
    """单锁原子限速检查（防并发竞态），按 IP 与 (tenant, username) 双维度限流。"""
    now = time.time()
    with _LOGIN_LOCK:
        for key in keys:
            hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_S]
            _LOGIN_FAILS[key] = hits
            if len(hits) >= _LOGIN_MAX_FAILS:
                raise PermissionError("登录失败次数过多，请 5 分钟后再试")


def _record_login_fail(keys: list[str]) -> None:
    now = time.time()
    with _LOGIN_LOCK:
        for key in keys:
            hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_S]
            hits.append(now)
            _LOGIN_FAILS[key] = hits


def _clear_login_fail(keys: list[str]) -> None:
    with _LOGIN_LOCK:
        for key in keys:
            _LOGIN_FAILS.pop(key, None)


def _login_tier_specs(tenant: str, username: str, client_ip: str) -> list[tuple[str, int]]:
    from . import settings as _settings

    cfg = _settings.PlatformSettings.from_env()
    u = f"{tenant}:{username}".lower()
    specs: list[tuple[str, int]] = [(f"user:{u}", cfg.login_max_fails_user)]
    if client_ip:
        specs.append((f"user_ip:{u}:{client_ip}", cfg.login_max_fails_user_ip))
        specs.append((f"ip:{client_ip}", cfg.login_max_fails_ip))
    return specs


def _check_login_rate_tiers(tenant: str, username: str, client_ip: str) -> None:
    """三档原子限速检查（阶段 2.2）：(用户+来源)=5、(用户)=20、(来源)=50。"""
    now = time.time()
    specs = _login_tier_specs(tenant, username, client_ip)
    with _LOGIN_LOCK:
        for key, limit in specs:
            hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_S]
            _LOGIN_FAILS[key] = hits
            if len(hits) >= limit:
                raise PermissionError("登录失败次数过多，请 5 分钟后再试")


def _record_login_fail_tiers(tenant: str, username: str, client_ip: str) -> None:
    now = time.time()
    specs = _login_tier_specs(tenant, username, client_ip)
    with _LOGIN_LOCK:
        for key, _ in specs:
            hits = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_S]
            hits.append(now)
            _LOGIN_FAILS[key] = hits


def _clear_login_fail_tiers(tenant: str, username: str, client_ip: str) -> None:
    specs = _login_tier_specs(tenant, username, client_ip)
    with _LOGIN_LOCK:
        for key, _ in specs:
            _LOGIN_FAILS.pop(key, None)


def auth_login(body: dict, user_agent: str = "") -> tuple[dict, str]:
    """登录。成功返回 (payload, Set-Cookie 头)，失败抛 PermissionError。

    失败时不区分「租户不存在」「用户不存在」「口令错」—— 避免枚举；
    并做三档失败限速（用户+来源 / 用户 / 来源）与审计。
    """
    from . import identity as I

    tenant = (body.get("tenant") or I.DEFAULT_TENANT).strip()
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not username or not password:
        raise ValueError("用户名和口令不能为空")
    client_ip = str(body.get("_client_ip") or "").strip()
    _check_login_rate_tiers(tenant, username, client_ip)
    uid = I.authenticate(tenant, username, password)
    if uid is None:
        _record_login_fail_tiers(tenant, username, client_ip)
        safe_tenant = "".join(ch for ch in tenant if ch.isalnum() or ch in ("_", "-"))[:32] or "invalid"
        I.audit(
            I.Context(safe_tenant, "unknown", "login-fail", is_anonymous=True, role=I.ROLE_USER),
            "login_failed",
            username[:64],
            f"登录失败 ip={client_ip[:45]}",
        )
        raise PermissionError("租户、用户名或口令不对")
    _clear_login_fail_tiers(tenant, username, client_ip)
    role = I.get_user_role(uid)
    sid = I.create_session(tenant, uid, user_agent)
    sec_attr = "; Secure" if body.get("_is_https") else ""
    cookie = f"{I.SESSION_COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax{sec_attr}; Max-Age={int(I.SESSION_TTL)}"
    # 响应体内绝不回传原始 session_id（保护 HttpOnly 会话令牌）
    safe_sid = I._session_key(sid)[:16]
    ctx = I.Context(tenant, uid, safe_sid, role=role)
    I.audit(ctx, "login", username[:64], f"登录成功（{I.ROLE_LABELS[role]}）")
    return {"ok": True, "context": ctx.as_dict()}, cookie


def auth_logout(body: dict, user_agent: str = "") -> tuple[dict, str]:
    """登出：删服务端会话 + 清 Cookie。"""
    from . import identity as I

    cookie = body.get("_cookie") or ""
    sid = ""
    for part in (cookie or "").split(";"):
        kv = part.strip()
        if kv.startswith(I.SESSION_COOKIE + "="):
            sid = kv[len(I.SESSION_COOKIE) + 1 :].strip()
            break
    if sid:
        ctx = I.resolve_session(sid)
        if ctx:
            I.audit(ctx, "logout", ctx.user_id, "登出")
        I.destroy_session(sid)
    clear = f"{I.SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    return {"ok": True}, clear


def balance_vendor(params: dict | None = None) -> dict:
    """查模型厂商的真实余额（可选）。

    只有配了自己的 key/反代时才有意义 —— 平台默认模型没有厂商账户可查。
    查不到就明确说查不了，绝不编造数字。
    """
    from . import llm_scope
    from . import vendor_balance as VB

    scope = llm_scope.current_scope(str(ROOT))
    if not scope["needs_identity"]:
        return {"ok": False, "provider": "none", "reason": "平台默认模型没有厂商账户，无需查余额", "scope": scope}
    return VB.query_current(str(ROOT))


def directions(params: dict | None = None) -> dict:
    """方向列表与展示配置（含各方向可选目标平台/官方软件清单）。"""
    import directions as D
    import policy as _pol

    targets = {d: [{"id": k, "label": lbl} for k, lbl in rows] for d, rows in _pol.TARGETS_BY_DIRECTION.items()}
    return {"directions": D.list_public(), "default": D.default_id(), "targets": targets}


def artifacts_list(params: dict) -> dict:
    """某次运行的产物清单（右侧结果面板按类型渲染）。按租户隔离。"""
    run_id = params.get("run_id") or ""
    if not run_id:
        raise ValueError("缺少 run_id")
    from . import store

    return {"artifacts": store.list_artifacts(_ctx(params), run_id)}


def artifact_get(params: dict) -> dict:
    key = params.get("object_key") or ""
    if not key:
        raise ValueError("缺少 object_key")
    from . import store

    return {"artifact": store.read_artifact(_ctx(params), key)}


def runs_list(params: dict) -> dict:
    """当前租户的运行记录（会话历史用）。按租户隔离。"""
    from . import store

    ctx = _ctx(params)
    rows = store.list_runs(ctx, 50)
    out = []
    for r in rows:
        out.append(
            {
                "run_id": r["run_id"],
                "project_id": r["project_id"],
                "verdict": r["verdict"],
                "verdict_cn": {"pass": "通过", "fail": "未通过", "undetermined": "未判定"}.get(
                    r["verdict"], r["verdict"]
                ),
                "verdict_reason": (r.get("reason") or "").split("；") if r.get("reason") else [],
                "started_at": r.get("started_at"),
                "finished_at": r.get("finished_at"),
                "vertical": r.get("direction"),
                "artifacts": len(store.list_artifacts(ctx, r["run_id"])),
            }
        )
    return {"runs": out, "session": ctx.session_id, "tenant": ctx.tenant_id}


def acceptance_latest(params: dict) -> dict:
    """最近一次验收包（接受候选版之前界面必须展示它）。

    必须走 store（按租户读 out/tenants/<tenant>/runs/）——
    runner 用 store.write_acceptance 写的，verdict.latest_acceptance 找的是
    out/runs/，两条路径不一致会让这里读不到验收包。
    """
    import verdict as V

    from . import store

    ctx = _ctx(params)
    pid = params.get("task") or None
    pkg = store.latest_acceptance(ctx, pid)
    return {
        "package": pkg,
        "verdict": (pkg or {}).get("verdict"),
        "verdict_cn": V.VERDICT_CN.get((pkg or {}).get("verdict"), "无验收记录"),
        "rules_summary": (pkg or {}).get("rules_summary"),
    }


def acceptance_get(params: dict) -> dict:
    """按 run_id 取单个验收包。

    必须走 store（按租户读 out/tenants/<tenant>/runs/）—— runner 用
    store.write_acceptance 写的，verdict.load_acceptance 找 out/runs/ 读不到。
    老数据（out/runs/ 里的历史验收包）回退到旧路径，保持兼容。
    """
    import verdict as V

    from . import store

    rid = params.get("run_id") or ""
    if not rid:
        raise ValueError("缺少 run_id")
    ctx = _ctx(params)
    pkg = store.read_acceptance(ctx, rid)
    if pkg is None:
        pkg = V.load_acceptance(ROOT, rid)  # 兼容老数据
    if pkg is None:
        raise FileNotFoundError(f"没有验收包 {rid}")
    return {"package": pkg}


def code(params: dict) -> dict:
    task = _pid(params.get("task") or "q1")
    sid = _sid(params)
    cand = None if state.in_view_base(sid, task) else (state.get_code(sid, task) or registry.agent_source(task))
    base = registry.load_source(task)
    return {
        "task": task,
        "source": cand or base,
        "code_source": "agent" if cand else "project",
        "base": base if cand else None,
        "has_backup": (registry.project_dir(task) / "main.st.bak").exists(),
        "builtin": bool(registry.load_spec(task).get("builtin")),
    }


def faults(params: dict) -> dict:
    task = params.get("task") or None
    try:
        limit = int(params.get("limit", "200"))
    except (TypeError, ValueError):
        limit = 200
    return {"rows": replay.read_faults(task, limit)}


def spec_draft(params: dict) -> dict:
    pid = _pid(params.get("id"))
    cur = registry.load_spec(pid)
    draft = registry.load_draft(pid)
    return {
        "id": pid,
        "task_text": registry.load_task_text(pid),
        "draft": draft,
        "diff": specgen.diff_sections(cur, draft) if draft else None,
        "has_spec_bak": (registry.project_dir(pid) / "spec.json.bak").exists(),
    }


def spec_draft_status(params: dict) -> dict:
    pid = params.get("id") or ""
    job = state.get_job(_sid(params), pid) or {}
    running = bool(job) and not job.get("done") and not job.get("cancelled")
    return {
        "running": running,
        "cancelled": bool(job.get("cancelled")) and not job.get("done"),
        "elapsed": round(time.time() - job["t0"], 1) if job else 0,
        "done": bool(job.get("done")),
        "error": job.get("error"),
        "draft": job.get("draft"),
        "diff": job.get("diff"),
    }


def signal_datasets(params: dict | None = None) -> dict:
    return {
        "datasets": [{"kind": k, **v} for k, v in signal_mod.DATASETS.items()],
        "points": signal_mod.POINTS,
        "sample_s": signal_mod.SAMPLE_S,
        "frames": {k: signal_mod.load_dataset(k) for k in signal_mod.DATASETS},
        "harness": {k: v for k, v in signal_mod.current_harness().items() if k != "templates"},
        "kept_rounds": tune_mod.public_state()["kept_rounds"],
        "inject": signal_mod.INJECT_ENABLED,
    }


def signal_scan(params: dict | None = None) -> dict:
    return {"rows": signal_mod.scan_params(), "confirm_rows": signal_mod.scan_confirm()}


def rsi_state(params: dict | None = None) -> dict:
    return tune_mod.public_state()


def run_ticket(body: dict | None = None) -> dict:
    """给页面签发一次性 /api/run ticket。只能通过走完 check_write 的 POST 调到。"""
    from . import security

    return {"ok": True, "ticket": security.issue_ticket(), "ttl": security.TICKET_TTL}


def run_cancel(body: dict | None = None) -> dict:
    """手动停止当前身份会话正在运行的 Agent（A-9：绑定租户与用户身份）。"""
    ctx = _ctx(body)
    cancelled = state.cancel_active_run(_sid(body), ctx=ctx)
    return {"ok": True, "cancelled": cancelled}


def mcp_config(params: dict | None = None) -> dict:
    """获取外部 STM32 / COMSOL 工具链状态、GitHub 开源 MCP 挂载清单与已装载 Skills。

    按租户隔离读取；非管理员一律对 env / headers 脱敏（仅保留键名与占位符）。
    """
    from . import identity as I

    p = params or {}
    ctx = _ctx(p)
    tid = getattr(ctx, "tenant_id", I.DEFAULT_TENANT)
    is_admin = I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) == I.ROLE_ADMIN
    direction = str(p.get("direction") or "embedded").strip() or "embedded"
    bridge = mcp_client.load_bridge_config(ROOT, tenant_id=tid)
    servers_raw = [s.to_dict() for s in mcp_client.load_mcp_servers(ROOT, tenant_id=tid)]
    if not is_admin:
        servers_raw = [mcp_client.redact_mcp_server_dict(s) for s in servers_raw]
    import policy as _pol

    return {
        "servers": servers_raw,
        "presets": mcp_client.ALL_MCP_PRESETS,
        "bridge": bridge,
        "toolchains": mcp_client.probe_stm32_toolchains(bridge),
        "comsol": mcp_client.probe_comsol_toolchains(bridge),
        "skills": [s.public() for s in skills.discover_skills(ROOT, direction)],
        "targets": {d: [{"id": k, "label": lbl} for k, lbl in rows] for d, rows in _pol.TARGETS_BY_DIRECTION.items()},
        "tenant_id": tid,
        "secret_redacted": not is_admin,
    }


def mcp_config_save(body: dict) -> dict:
    """保存 MCP Client 挂载配置与桌面 STM32 桥接授权（按租户隔离、白名单校验、写审计）。"""
    import json as _json

    from . import identity as I

    ctx = _ctx(body)
    if "_ctx" in body and I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) != I.ROLE_ADMIN:
        raise PermissionError("当前为普通用户，无权修改 MCP / 烧录配置")
    tid = getattr(ctx, "tenant_id", I.DEFAULT_TENANT)
    before_bridge = mcp_client.load_bridge_config(ROOT, tenant_id=tid)
    before_servers = {s.id: s.to_dict() for s in mcp_client.load_mcp_servers(ROOT, tenant_id=tid)}

    if "servers" in body:
        incoming = body.get("servers") or []
        if not isinstance(incoming, list):
            raise ValueError("servers 必须是数组")
        validated: list[mcp_client.McpServerConfig] = []
        import policy as _pol

        for raw in incoming:
            if not isinstance(raw, dict):
                raise ValueError("servers 元素必须是对象")
            cfg = mcp_client.McpServerConfig.from_dict(raw)
            mcp_client.validate_mcp_command(cfg, root=ROOT)
            if _pol.is_live_capable_mcp(cfg.enabled, cfg.direction, cfg.targets) and not _pol.flag(
                "GK_ALLOW_LIVE", False
            ):
                raise PermissionError(
                    f"拒绝启用真机方向 MCP 服务 {cfg.id!r}：需先在服务端显式设置 GK_ALLOW_LIVE=1（阶段 3.3）。"
                )
            validated.append(cfg)
        mcp_client.save_mcp_servers(ROOT, validated, tenant_id=tid)
        summary = [
            {
                "id": c.id,
                "enabled": c.enabled,
                "transport": c.transport,
                "env_keys": sorted(c.env.keys()),
                "header_keys": sorted(c.headers.keys()),
            }
            for c in validated
        ]
        if set(before_servers.keys()) != {c.id for c in validated} or any(
            before_servers.get(c.id) != c.to_dict() for c in validated
        ):
            I.audit(ctx, "mcp_servers_change", tid, _json.dumps(summary, ensure_ascii=False))

    if "bridge" in body and isinstance(body["bridge"], dict):
        after_bridge = mcp_client.save_bridge_config(ROOT, body["bridge"], tenant_id=tid)
        if before_bridge.get("allow_flash") != after_bridge.get("allow_flash"):
            I.audit(
                ctx,
                "bridge_allow_flash_change",
                tid,
                f"allow_flash: {before_bridge.get('allow_flash')} -> {after_bridge.get('allow_flash')}",
            )
        for rkey in ("allowed_roots", "comsol_allowed_roots"):
            if before_bridge.get(rkey) != after_bridge.get(rkey):
                I.audit(
                    ctx,
                    "bridge_allowed_roots_change",
                    f"{tid}:{rkey}",
                    _json.dumps(
                        {"before": before_bridge.get(rkey), "after": after_bridge.get(rkey)}, ensure_ascii=False
                    ),
                )
        if before_bridge.get("enabled") != after_bridge.get("enabled"):
            I.audit(
                ctx,
                "bridge_enabled_change",
                tid,
                f"enabled: {before_bridge.get('enabled')} -> {after_bridge.get('enabled')}",
            )

    return mcp_config({"direction": body.get("direction") or "embedded", "_ctx": ctx})


def mcp_test(body: dict) -> dict:
    """探测单个已保存的 MCP Server 能否成功握手并拉取工具清单。

    安全约束：
      - 禁止接受请求体中的 server / command / args（防止经测试接口启动任意本机命令）；
      - 启动前强制过 mcp_client.validate_mcp_command 白名单校验。
    """
    from . import identity as I

    if "server" in body or "command" in body or "args" in body:
        raise PermissionError("/api/mcp/test 只允许测试已保存的 MCP 服务 id，不接受请求体里的 command/args")
    sid_target = str(body.get("id") or "").strip()
    if not sid_target:
        raise ValueError("缺少已保存的 MCP 服务 id")
    ctx = _ctx(body)
    if "_ctx" in body and I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) != I.ROLE_ADMIN:
        raise PermissionError("当前为普通用户，无权修改 MCP / 烧录配置")
    tid = getattr(ctx, "tenant_id", I.DEFAULT_TENANT)
    raw = None
    for s in mcp_client.load_mcp_servers(ROOT, tenant_id=tid):
        if s.id == sid_target:
            raw = s.to_dict()
            break
    if not isinstance(raw, dict):
        raise FileNotFoundError(f"当前租户未保存 MCP 服务：{sid_target}")
    cfg = mcp_client.McpServerConfig.from_dict({**raw, "enabled": True})
    cfg = mcp_client.inject_comsol_env(cfg, mcp_client.load_bridge_config(ROOT, tenant_id=tid), fallback_root=ROOT)
    mcp_client.validate_mcp_command(cfg, root=ROOT)
    res = mcp_client.probe_mcp_server(cfg, strict_allowlist=True, root=ROOT)
    I.audit(ctx, "mcp_test", cfg.id, f"ok={res.get('ok')} ms={res.get('ms')}")
    return res


# ----------------------------------------------------------------- POST ----
def replay_run(body: dict) -> dict:
    """手操台 / 回放：{task, cycles, injections, code?} → trace + 汇总，并落故障台账。"""
    task = _pid(body.get("task") or "q1")
    registry.load_spec(task)
    try:
        cycles = int(body.get("cycles") or 600)
    except (TypeError, ValueError):
        cycles = 600
    cycles = max(1, min(cycles, 5000))
    src = body.get("code") or state.get_code(_sid(body), task) or registry.load_source(task)
    try:
        r = replay.run(task, src, cycles, body.get("injections") or {})
    except Exception as e:  # noqa: BLE001 - 编译错误/注入错误都回给前端显示
        return {"error": str(e)[:2000]}
    try:
        r["logged"] = replay.log_faults(replay.rows_from_summary(task, r["summary"]))
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"[web] 写故障台账失败：{type(e).__name__}: {e}\n")
        r["logged"] = 0
    return r


def signal_analyze(body: dict) -> dict:
    kind = str(body.get("dataset") or "failure")
    if kind not in signal_mod.DATASETS:
        raise ValueError(f"unknown dataset {kind}")
    try:
        cursor = int(body.get("cursor", 0))
    except (TypeError, ValueError):
        cursor = 0
    res = signal_mod.analyze(kind, cursor)
    res.pop("frames", None)  # 整段原始帧走 /api/signal/datasets 一次性拉，这里只回特征
    return res


def signal_inject(body: dict) -> dict:
    signal_mod.INJECT_ENABLED = bool(body.get("on"))
    return {"inject": signal_mod.INJECT_ENABLED}


def rsi_start(body: dict) -> dict:
    try:
        rounds = max(1, min(10, int(body.get("rounds", 6))))
    except (TypeError, ValueError):
        rounds = 6
    return tune_mod.start(rounds, str(body.get("from", "naive")))


def rsi_reset(body: dict | None = None) -> dict:
    return tune_mod.reset()


def faults_clear(body: dict) -> dict:
    return {"removed": replay.clear_faults(body.get("task") or None)}


def code_reset(body: dict) -> dict:
    task = body.get("task") or ""
    sid = _sid(body)
    state.pop_code(sid, task)
    if body.get("view") == "base":
        state.add_view_base(sid, task)  # 只看不删候选版
    return {"ok": True}


def llm_config_save(body: dict) -> dict:
    """保存模型配置。改了接口地址就必须给新 key —— 规则在 LlmConfig.save 里。"""
    from . import identity as I

    saved = llm.LlmConfig.save(str(ROOT), body)
    I.audit(_ctx(body), "llm_config_save", str(saved.get("model") or ""), f"base_url={saved.get('base_url')}")
    return {"ok": True, **_llm_public()}


def llm_config_reset(body: dict | None = None) -> dict:
    from . import identity as I

    LLM_JSON.unlink(missing_ok=True)
    I.audit(_ctx(body), "llm_config_reset", "llm.json", "reset to default")
    return {"ok": True, **_llm_public()}


def llm_test(body: dict | None = None) -> dict:
    try:
        return llm.test_connection(llm.LlmConfig.load(str(ROOT)))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:160]}


def task_save(body: dict) -> dict:
    pid = _pid(body.get("id"))
    registry.load_source(pid)
    text = (body.get("text") or "").strip()
    if not text:
        raise ValueError("题面为空")
    registry.save_task_text(pid, text)
    return {"ok": True, "id": pid}


def flash_approvals_list(params: dict | None = None) -> dict:
    """列出当前租户的真机烧录审批单（仅管理员）。"""
    from . import flash_approvals as FA
    from . import identity as I

    ctx = _ctx(params)
    tid = getattr(ctx, "tenant_id", I.DEFAULT_TENANT)
    include_closed = str((params or {}).get("all") or "").strip() in ("1", "true", "yes")
    return {"approvals": FA.list_approvals(tid, include_closed=include_closed)}


def flash_approve(body: dict) -> dict:
    """管理员一次性批准指定烧录审批单（绑定固件 SHA-256 与探针序列号）。"""
    from . import flash_approvals as FA
    from . import identity as I

    ctx = _ctx(body)
    if I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) != I.ROLE_ADMIN:
        raise PermissionError("仅管理员可批准真机烧录审批单")
    aid = str(body.get("id") or "").strip()
    if not aid:
        raise ValueError("缺少审批单 id")
    rec = FA.approve(aid, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    return {"ok": True, "approval": rec}


def flash_deny(body: dict) -> dict:
    """管理员拒绝指定烧录审批单。"""
    from . import flash_approvals as FA
    from . import identity as I

    ctx = _ctx(body)
    if I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) != I.ROLE_ADMIN:
        raise PermissionError("仅管理员可拒绝真机烧录审批单")
    aid = str(body.get("id") or "").strip()
    if not aid:
        raise ValueError("缺少审批单 id")
    rec = FA.deny(aid, tenant_id=ctx.tenant_id, user_id=ctx.user_id)
    return {"ok": True, "approval": rec}


def spec_draft_start(body: dict) -> dict:
    """题面 → LLM 结构化草案：后台线程跑，前端轮询 /api/spec/draft/status，使用共享对象与 Event 取消。"""
    pid = _pid(body.get("id"))
    src = registry.load_source(pid)
    cur = registry.load_spec(pid)
    text = (body.get("text") or "").strip() or registry.load_task_text(pid)
    if not text:
        raise ValueError("没有题面：请在弹窗里粘贴题面文字")
    if (body.get("text") or "").strip():
        registry.save_task_text(pid, body["text"])
    sid = _sid(body)
    old = state.get_job_ref(sid, pid)
    if old and not old.get("done") and not old.get("cancelled"):
        return {"error": "这个项目正在生成，等它完成或先取消", "conflict": True}
    cancel_ev = threading.Event()
    job = {
        "pid": pid,
        "t0": time.time(),
        "done": False,
        "cancelled": False,
        "cancel_event": cancel_ev,
        "draft": None,
        "diff": None,
        "error": None,
    }
    state.set_job(sid, pid, job)

    def _work(job=job, cancel_ev=cancel_ev, pid=pid, text=text, src=src, cur=cur):
        try:
            draft = specgen.draft_from_task(text, src, cur)
            with state.JOBS_LOCK:
                if cancel_ev.is_set() or job.get("cancelled"):
                    return
                registry.save_draft(pid, draft)
                job["draft"] = draft
                job["diff"] = specgen.diff_sections(cur, draft)
        except Exception as e:  # noqa: BLE001 - 模型/JSON 错误原样回给界面
            with state.JOBS_LOCK:
                job["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        finally:
            with state.JOBS_LOCK:
                job["done"] = True

    threading.Thread(target=_work, daemon=True).start()
    return {"ok": True}


def spec_draft_cancel(body: dict) -> dict:
    pid = body.get("id") or ""
    sid = _sid(body)
    cancelled = state.cancel_job(sid, pid)
    return {"ok": True, "cancelled": cancelled}


def spec_draft_clear(body: dict) -> dict:
    registry.clear_draft(_pid(body.get("id")))
    return {"ok": True}


def tests_run(body: dict) -> dict:
    """试跑用例（草案里的或 spec 里的）+ 变异自检；不写 spec，只留 tests.last.json。"""
    pid = _pid(body.get("id"))
    cand = registry.agent_source(pid)
    src = cand or registry.load_source(pid)
    spec = registry.load_spec(pid)
    tests = body.get("tests") or spec.get("tests") or []
    res = specgen.run_tests(src, tests, spec)
    cov = specgen.coverage(res, spec)
    clean_res = [{k: v for k, v in r.items() if k != "rule_records"} for r in res]
    rec = registry.save_test_results(pid, clean_res, cov, "agent" if cand else "project", spec)
    return {"ok": True, "results": clean_res, "coverage": cov, "at": rec["at"]}


def tests_clear(body: dict) -> dict:
    (registry.project_dir(_pid(body.get("id"))) / "tests.last.json").unlink(missing_ok=True)
    return {"ok": True}


def spec_restore(body: dict) -> dict:
    from . import identity as I

    pid = _pid(body.get("id"))
    saved = registry.restore_spec(pid)
    I.audit(_ctx(body), "spec_restore", pid, "restore spec.json.bak")
    return {"ok": True, "spec": saved, "id": pid}


def spec_apply(body: dict) -> dict:
    """逐项确认后：把勾选的行合并进 spec.json（save_spec 内部先留 spec.json.bak）。"""
    from . import identity as I

    pid = _pid(body.get("id"))
    draft = registry.load_draft(pid)
    if not draft:
        raise FileNotFoundError("没有草案")
    cur = registry.load_spec(pid)
    new = specgen.apply_sections(cur, draft, body.get("accept") or {})
    # 点表变了要重新和 ST 核对一遍，缺的报出来
    chk = points.check_consistency(new, registry.load_source(pid))
    saved = registry.save_spec(pid, new)
    saved["consistency"] = chk
    I.audit(_ctx(body), "spec_apply", pid, f"sections={list((body.get('accept') or {}).keys())}")
    return {"ok": True, "spec": saved, "id": pid}


def spec_save(body: dict) -> dict:
    """把界面里改过的点表/步序/联锁写回 projects/<id>/spec.json（= 用户确认）。

    规则校验分两层（改进方案 5.4）：
      errors   结构化字段非法 / 旧散文也无法解析 → 400 拒绝落盘
      warnings 仍是旧散文口径但可解析 → 落盘，同时回 warnings 让界面提示迁移
    """
    pid = _pid(body.get("id"))
    spec = body.get("spec") or {}
    if not spec:
        raise ValueError("id and spec required")
    # 阶段 2.1：保存点表时若携带打开时的 expected_spec_sha256，不一致则返回 409 conflict
    expected_sha = str(body.get("expected_spec_sha256") or "").strip()
    if expected_sha:
        import verdict as _V

        from . import evidence as _evidence

        cur_spec = registry.load_spec(pid)
        cur_sha = _V.sha256_text(_evidence.canonical_spec_text(cur_spec))
        if cur_sha != expected_sha:
            return {"error": "点表已被其他人修改（spec_sha256 冲突），请刷新后重试", "conflict": True}
    # 安全规则的写法/变量在保存前就校验，别等回放时才发现永远触发不到
    bad = []
    stvars = points.parse_st_vars(registry.load_source(pid))
    for r in spec.get("safety") or []:
        if r.get("trigger"):
            continue  # 结构化规则由 registry.save_spec 统一校验
        p = points.parse_safety(r.get("rule", ""))
        if not p:
            bad.append(f"「{r.get('name')}」写法不对")
        elif [v for v, _ in p[0] if v not in stvars]:
            bad.append(f"「{r.get('name')}」变量不在 ST 里")
    if bad:
        raise ValueError("安全规则有问题：" + "；".join(bad))
    try:
        registry.save_spec(pid, spec)
    except registry.SpecRuleError as e:
        raise ValueError(str(e)) from e
    saved = registry.load_spec(pid)  # 回给界面的就是文件里的那份
    _, warns = registry.check_rules(pid, saved)
    from . import identity as I

    I.audit(
        _ctx(body), "spec_save", pid, f"rules={len(saved.get('interlocks') or []) + len(saved.get('safety') or [])}"
    )
    return {"ok": True, "id": pid, "inferred": bool(saved.get("inferred")), "spec": saved, "warnings": warns}


def import_st(body: dict) -> dict:
    """拖拽导入：{name?, filename?, content}"""
    content = body.get("content") or ""
    check = registry.validate_st(content)
    if not check["ok"]:
        return {"error": "；".join(check["issues"]), "issues": check["issues"]}
    info = registry.create_project(body.get("name"), body.get("filename"), content)
    return {"ok": True, **info, "projects": registry.list_projects()}


def code_save(body: dict) -> dict:
    """人在代码页手改后写回 main.st；例题不允许覆盖（例题的修改走 agent.st 候选版）。"""
    pid = _pid(body.get("id") or body.get("task"))
    source = body.get("source") or ""
    spec = registry.load_spec(pid)
    base = registry.load_source(pid)
    if spec.get("builtin"):
        raise PermissionError("例题不允许直接覆盖；可让 agent 生成候选版再接受")
    if source.strip() and source.strip() != base.strip():
        registry.save_source(pid, source)  # 内部留 main.st.bak
        from . import identity as I

        I.audit(_ctx(body), "code_save", pid, f"chars={len(source)}")
    state.pop_code(_sid(body), pid)
    return {"ok": True, "id": pid}


def code_action(act: str, body: dict, ctx=None) -> dict:
    """接受 / 回滚 / 恢复。

    闸门（平台化方案 4.11）：
      1. 验收包只能由 worker 写入 —— 不接受调用方从请求体传进来的 acceptance
      2. 接受时比对验收包里的 code_sha256 与要接受的代码哈希，不一致就拒绝
      3. 强制接受要二次确认并写审计
    """
    import verdict as V

    from . import identity as I
    from . import store

    pid = _pid(body.get("id") or body.get("task"))
    eff_ctx = ctx or _ctx(body)
    if act == "accept":
        req_run_id = str(body.get("run_id") or "").strip()
        if req_run_id:
            pkg = store.load_acceptance(eff_ctx, req_run_id)
            if pkg is None:
                raise FileNotFoundError(f"找不到指定运行 {req_run_id!r} 的验收包")
        else:
            pkg = store.latest_acceptance(eff_ctx, pid)
        cand = registry.agent_source(pid)
        if cand is not None and pkg:
            want = (pkg.get("artifacts") or {}).get("code_sha256")
            got = V.sha256_text(cand)
            if want and want != got:
                raise PermissionError(
                    "候选版与验收包不是同一份代码：验收包 code_sha256="
                    f"{want[:16]}…，当前 agent.st={got[:16]}…。重新跑一次再接受。"
                )
        r = registry.accept_agent_code(
            pid, force=bool(body.get("force")), gate=pkg, tenant_id=getattr(eff_ctx, "tenant_id", None)
        )
        I.audit(eff_ctx, "code_accept", pid, f"forced={bool(body.get('force'))} run_id={req_run_id}")
    else:
        fn = {"rollback": registry.rollback_agent_code, "restore": registry.restore_backup}[act]
        r = fn(pid)
        I.audit(eff_ctx, f"code_{act}", pid, act)
    sid = _sid(body)
    state.pop_code(sid, pid)
    state.discard_view_base(sid, pid)
    return r


def export_tia_scl(body: dict) -> dict:
    """将项目 ST 源码导出为西门子博图 TIA Portal `.scl`（P0-1/A-2：闸门下沉到导出器、仅管理员、三指纹审计）。"""
    from exporters import tia_scl

    from . import identity as I
    from . import settings as _settings
    from . import store

    pid = _pid(body.get("id") or body.get("task"))
    ctx = _ctx(body)
    if I.normalize_role(getattr(ctx, "role", I.ROLE_USER)) != I.ROLE_ADMIN:
        raise PermissionError("当前为普通用户，无权导出西门子 TIA .scl 工程文件（单机自用请加 --admin 启动）")
    src = registry.agent_source(pid) if body.get("use_candidate") else registry.load_source(pid)
    if src is None:
        raise FileNotFoundError("没有可导出的源码")
    req_run_id = str(body.get("run_id") or "").strip()
    if req_run_id:
        pkg = store.load_acceptance(ctx, req_run_id, verify_hash=True)
        if pkg is None:
            raise FileNotFoundError(f"找不到指定运行 {req_run_id!r} 的验收包")
    else:
        pkg = store.latest_acceptance(ctx, pid, verify_hash=True)
    # A-10：统一从 PlatformSettings 读取 GK_EXPORT_ALLOW_UNVERIFIED
    cur_cfg = _settings.PlatformSettings.from_env()
    allow_draft = bool(body.get("allow_draft")) and bool(cur_cfg.export_allow_unverified)
    try:
        res = tia_scl.export_to_scl(
            src,
            project_id=pid,
            acceptance_pkg=pkg,
            tenant_id=ctx.tenant_id,
            require_verified=not allow_draft,
        )
    except PermissionError as exc:
        I.audit(ctx, "export_tia_scl_denied", pid, f"reason={str(exc)[:200]}")
        return {"error": str(exc), "conflict": True}
    I.audit(
        ctx,
        "export_tia_scl",
        pid,
        f"verified={res['verified']} file={res['filename']} "
        f"source_sha256={res['source_sha256']} acceptance_run_id={res['acceptance_run_id'] or ''} "
        f"content_sha256={res['acceptance_content_sha256'] or ''}",
    )
    return res


def project_delete(body: dict) -> dict:
    from . import identity as I

    pid = _pid(body.get("id"))
    ok = registry.delete_project(pid)  # 例题 / 坏 spec 抛 PermissionError（403）
    if ok:
        replay.clear_faults(pid)  # 项目没了，台账里它的记录也一起清，别留旧账
        I.audit(_ctx(body), "project_delete", pid, "deleted")
    return {"ok": ok, "projects": registry.list_projects()}


# 路由表：路径 → 函数。GET 的函数收 params（query），POST 的收 body（JSON）。
# 带租户的接口签名是 (params, ctx)；公开接口只收 params。
GET_ROUTES = {
    "/api/auth/status": auth_status,
    "/api/auth/me": auth_me,
    "/api/balance/vendor": balance_vendor,
    "/api/directions": directions,
    "/api/projects": projects,
    "/api/runs": runs_list,
    "/api/artifacts": artifacts_list,
    "/api/artifact": artifact_get,
    "/api/llm/config": llm_config,
    "/api/history": history,
    "/api/stats": stats,
    "/api/points": project_points,
    "/api/acceptance": acceptance_latest,
    "/api/acceptance/get": acceptance_get,
    "/api/code": code,
    "/api/faults": faults,
    "/api/spec/draft": spec_draft,
    "/api/spec/draft/status": spec_draft_status,
    "/api/signal/datasets": signal_datasets,
    "/api/signal/scan": signal_scan,
    "/api/tune/state": rsi_state,
    "/api/mcp/config": mcp_config,
    "/api/flash/approvals": flash_approvals_list,
}

POST_ROUTES = {
    "/api/auth/login": auth_login,
    "/api/auth/logout": auth_logout,
    "/api/auth/role": auth_role,
    "/api/run/ticket": run_ticket,
    "/api/run/cancel": run_cancel,
    "/api/mcp/config": mcp_config_save,
    "/api/mcp/test": mcp_test,
    "/api/flash/approve": flash_approve,
    "/api/flash/deny": flash_deny,
    "/api/replay": replay_run,
    "/api/signal/analyze": signal_analyze,
    "/api/signal/inject": signal_inject,
    "/api/tune/start": rsi_start,
    "/api/tune/reset": rsi_reset,
    "/api/faults/clear": faults_clear,
    "/api/code/reset": code_reset,
    "/api/llm/config": llm_config_save,
    "/api/llm/config/reset": llm_config_reset,
    "/api/llm/test": llm_test,
    "/api/task/save": task_save,
    "/api/spec/draft/start": spec_draft_start,
    "/api/spec/draft/cancel": spec_draft_cancel,
    "/api/spec/draft/clear": spec_draft_clear,
    "/api/tests/run": tests_run,
    "/api/tests/clear": tests_clear,
    "/api/spec/restore": spec_restore,
    "/api/spec/apply": spec_apply,
    "/api/spec/save": spec_save,
    "/api/import": import_st,
    "/api/code/save": code_save,
    "/api/export/tia_scl": export_tia_scl,
    "/api/project/delete": project_delete,
}
for _act in ("accept", "rollback", "restore"):
    POST_ROUTES["/api/code/" + _act] = (lambda act: lambda body, ctx=None: code_action(act, body, ctx))(_act)

# 不需要身份的接口（登录前也可访问）
PUBLIC_GET = frozenset({"/api/auth/status", "/api/directions"})
PUBLIC_POST = frozenset({"/api/auth/login", "/api/auth/logout"})

# 仅管理员可调用的读接口（普通用户一律 403 拦截，防止读取敏感配置/密钥）
ADMIN_GET = frozenset(
    {
        "/api/mcp/config",
        "/api/flash/approvals",
        "/api/balance/vendor",
    }
)

# 仅管理员可调用的写接口（普通用户一律 403 拦截）
ADMIN_POST = frozenset(
    {
        "/api/mcp/config",
        "/api/mcp/test",
        "/api/flash/approve",
        "/api/flash/deny",
        "/api/llm/config",
        "/api/llm/config/reset",
        "/api/llm/test",
        "/api/task/save",
        "/api/project/delete",
        "/api/spec/save",
        "/api/spec/apply",
        "/api/spec/restore",
        "/api/code/save",
        "/api/code/accept",
        "/api/code/rollback",
        "/api/code/restore",
        "/api/export/tia_scl",
        "/api/faults/clear",
        "/api/tune/start",
        "/api/tune/reset",
        "/api/signal/inject",
    }
)

# 声明式路由权限表（阶段 2.4 + 6.10）：每条路由必须声明最低所需角色（public / user / engineer / admin）
GET_ROUTE_PERMISSIONS: dict[str, str] = {
    path: ("public" if path in PUBLIC_GET else ("admin" if path in ADMIN_GET else "user")) for path in GET_ROUTES
}
POST_ROUTE_PERMISSIONS: dict[str, str] = {
    path: ("public" if path in PUBLIC_POST else ("admin" if path in ADMIN_POST else "user")) for path in POST_ROUTES
}
for _eng_path in ("/api/tests/clear", "/api/spec/draft/start", "/api/spec/draft/cancel", "/api/spec/draft/clear"):
    if _eng_path in POST_ROUTE_PERMISSIONS:
        POST_ROUTE_PERMISSIONS[_eng_path] = "engineer"


def validate_route_permissions() -> None:
    """启动自检：每条 GET/POST 路由必须显式登记权限，防新接口漏配（阶段 2.4）。"""
    missing_get = sorted(set(GET_ROUTES) - set(GET_ROUTE_PERMISSIONS))
    missing_post = sorted(set(POST_ROUTES) - set(POST_ROUTE_PERMISSIONS))
    if missing_get or missing_post:
        raise RuntimeError(f"存在未声明权限的路由：GET={missing_get} POST={missing_post}")
    allowed = {"public", "user", "engineer", "admin"}
    bad = [(p, r) for p, r in [*GET_ROUTE_PERMISSIONS.items(), *POST_ROUTE_PERMISSIONS.items()] if r not in allowed]
    if bad:
        raise RuntimeError(f"存在非法路由权限声明：{bad}")


def _with_ctx(fn):
    """给只收一个参数的接口包上 ctx。

    逐个改 38 个函数体风险大（容易漏改、容易改错），用适配器统一处理：
    签名变成 (params, ctx)，但函数体不用动 —— 它内部用的是 _sid(params)
    取 session，租户过滤由 store 层负责（那里已经强制要 Context）。

    刻意不用 functools.wraps：它会复制原函数签名（1 个参数），
    让 inspect 看到与实际行为不符的签名，掩盖「这个接口其实收 ctx」这件事。
    """

    def wrapper(params, ctx=None):
        # 把上下文塞进 params，函数内部用 _ctx(params) 取
        p = dict(params or {})
        p["_ctx"] = ctx
        return fn(p)

    wrapper.__name__ = getattr(fn, "__name__", "route")
    wrapper.__doc__ = getattr(fn, "__doc__", None)
    return wrapper


for _p, _fn in list(GET_ROUTES.items()):
    # 已经收 ctx 的（auth_me）与公开接口都不包装
    if _p in PUBLIC_GET or _p == "/api/auth/me":
        continue
    GET_ROUTES[_p] = _with_ctx(_fn)
for _p, _fn in list(POST_ROUTES.items()):
    if _p in PUBLIC_POST or _p in ("/api/code/accept", "/api/code/rollback", "/api/code/restore"):
        continue
    POST_ROUTES[_p] = _with_ctx(_fn)


def _ctx(params: dict | None):
    """从 params 里取上下文（由 _with_ctx 塞进来）。"""
    from . import identity as I

    return (params or {}).get("_ctx") or I.anonymous_context((params or {}).get("session") or "")
