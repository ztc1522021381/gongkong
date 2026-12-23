"""平台统一配置收敛与启动自检（S6）。

把散落在 10+ 个环境变量里的配置收敛到一个 dataclass + validate()：
  - 统一默认值（默认最小权限、默认关闭危险面）
  - 启动时打印脱敏生效快照
  - 拦截不安全组合（fail-fast）
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _truthy(name: str, default: bool = False) -> bool:
    import policy as _pol

    return _pol.flag(name, default)


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


@dataclass(frozen=True)
class PlatformSettings:
    auth_mode: str = "off"
    deploy_mode: str = "local"
    trusted_proxies: tuple[str, ...] = ()
    default_role: str = "user"
    allow_role_switch: bool = False
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "::1", "[::1]")
    pbkdf2_rounds: int = 200000
    compiler_sha256: str = ""
    linux_plc_sha256: str = ""
    require_compiler_hash: bool = False
    trust_proxy: bool = False
    mcp_strict_allowlist: bool = True
    enable_renode_script: bool = False
    allow_native_pio: bool = False
    export_allow_unverified: bool = False
    max_concurrent_api: int = 64
    max_concurrent_sse: int = 16
    max_concurrent_runs: int = 4
    run_credit_cap: float = 200.0
    login_max_fails_user_ip: int = 5
    login_max_fails_user: int = 20
    login_max_fails_ip: int = 50
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def from_env(cls) -> "PlatformSettings":
        auth = (os.environ.get("DSH_AUTH") or "off").strip().lower()
        if auth not in ("off", "required"):
            raise ValueError(f"DSH_AUTH 只能是 off 或 required，当前是 {auth!r}")
        deploy = (os.environ.get("GK_DEPLOY_MODE") or "local").strip().lower()
        if deploy not in ("local", "intranet"):
            raise ValueError(f"GK_DEPLOY_MODE 只能是 local 或 intranet，当前是 {deploy!r}")
        trusted_proxies = tuple(
            p.strip() for p in (os.environ.get("DSH_TRUSTED_PROXIES") or "").split(",") if p.strip()
        )
        role = (os.environ.get("GK_DEFAULT_ROLE") or "user").strip().lower()
        if role not in ("admin", "user"):
            role = "user"
        extra_hosts = tuple(h.strip() for h in (os.environ.get("DSH_ALLOWED_HOSTS") or "").split(",") if h.strip())
        hosts = tuple(dict.fromkeys(("127.0.0.1", "localhost", "::1", "[::1]", *extra_hosts)))
        try:
            rounds = max(100_000, int(os.environ.get("DSH_PBKDF2_ROUNDS", "200000")))
        except ValueError:
            rounds = 200_000

        def _pos_int(name: str, default: int, lo: int = 1, hi: int = 1024) -> int:
            raw = os.environ.get(name)
            if not raw:
                return default
            try:
                return max(lo, min(hi, int(raw)))
            except ValueError:
                return default

        def _pos_float(name: str, default: float) -> float:
            raw = os.environ.get(name)
            if not raw:
                return default
            try:
                v = float(raw)
                return v if v > 0 else default
            except ValueError:
                return default

        comp_sha = (os.environ.get("GK_COMPILER_SHA256") or "").strip().lower()
        linux_sha = (os.environ.get("GK_LINUX_PLC_SHA256") or "").strip().lower()
        req_hash = _truthy("GK_REQUIRE_COMPILER_HASH", False)
        trust_proxy = _truthy("DSH_TRUST_PROXY", False)
        warns: list[str] = []
        if not comp_sha and not linux_sha:
            warns.append("未设置 GK_COMPILER_SHA256 / GK_LINUX_PLC_SHA256（编译器哈希仅记录，不做启动强校验）")
        if auth == "required" and role == "admin":
            warns.append("DSH_AUTH=required 时 GK_DEFAULT_ROLE 仅对匿名回退无效，权限以数据库账号为准")
        if _truthy("GK_ALLOW_NATIVE_PIO", False):
            warns.append("已开启 GK_ALLOW_NATIVE_PIO=1：native PlatformIO 测试将在宿主机执行代码")
        if _truthy("GK_ENABLE_RENODE_SCRIPT", False):
            warns.append("已开启 GK_ENABLE_RENODE_SCRIPT=1：允许受控 Renode 脚本")
        if _truthy("GK_EXPORT_ALLOW_UNVERIFIED", False):
            warns.append("已开启 GK_EXPORT_ALLOW_UNVERIFIED=1：允许管理员导出未验收草稿 .scl")
        return cls(
            auth_mode=auth,
            deploy_mode=deploy,
            trusted_proxies=trusted_proxies,
            default_role=role,
            allow_role_switch=_truthy("GK_ALLOW_ROLE_SWITCH", False),
            allowed_hosts=hosts,
            pbkdf2_rounds=rounds,
            compiler_sha256=comp_sha,
            linux_plc_sha256=linux_sha,
            require_compiler_hash=req_hash,
            trust_proxy=trust_proxy,
            mcp_strict_allowlist=not (
                (os.environ.get("GK_MCP_STRICT_ALLOWLIST") or "").strip().lower() in ("0", "false", "no")
            ),
            enable_renode_script=_truthy("GK_ENABLE_RENODE_SCRIPT", False),
            allow_native_pio=_truthy("GK_ALLOW_NATIVE_PIO", False),
            export_allow_unverified=_truthy("GK_EXPORT_ALLOW_UNVERIFIED", False),
            max_concurrent_api=_pos_int("GK_MAX_CONCURRENT_API", 64, 1, 512),
            max_concurrent_sse=_pos_int("GK_MAX_CONCURRENT_SSE", 16, 1, 128),
            max_concurrent_runs=_pos_int("GK_MAX_CONCURRENT_RUNS", 4, 1, 32),
            run_credit_cap=_pos_float("DSH_RUN_CREDIT_CAP", 200.0),
            login_max_fails_user_ip=_pos_int("GK_LOGIN_MAX_FAILS_USER_IP", 5, 1, 100),
            login_max_fails_user=_pos_int("GK_LOGIN_MAX_FAILS_USER", 20, 1, 500),
            login_max_fails_ip=_pos_int("GK_LOGIN_MAX_FAILS_IP", 50, 1, 1000),
            warnings=tuple(warns),
        )

    def resolve_client_ip(self, peer_ip: str, xff_header: str = "") -> str:
        """仅当直连方在 DSH_TRUSTED_PROXIES 中时，从 X-Forwarded-For 右侧取首个非代理地址。"""
        peer = (peer_ip or "").strip()
        if not self.trusted_proxies or peer not in self.trusted_proxies:
            return peer
        parts = [p.strip() for p in (xff_header or "").split(",") if p.strip()]
        for addr in reversed(parts):
            if addr not in self.trusted_proxies:
                return addr
        return peer

    def validate_for_listen(
        self,
        host: str,
        *,
        allow_insecure_remote: bool = False,
        allow_flash: bool = False,
        has_live_mcp_enabled: bool = False,
        allow_live_mcp: bool | None = None,
    ) -> None:
        is_local = host in ("127.0.0.1", "localhost", "::1")
        extra_hosts = [h for h in self.allowed_hosts if h not in _LOOPBACK_HOSTS]
        if "*" in self.allowed_hosts:
            raise PermissionError("拒绝启动：DSH_ALLOWED_HOSTS 不允许包含 '*'")
        if self.deploy_mode == "intranet":
            missing: list[str] = []
            if self.auth_mode != "required":
                missing.append("DSH_AUTH=required")
            if not extra_hosts:
                missing.append("DSH_ALLOWED_HOSTS（至少一个非本机主机名）")
            if not self.trusted_proxies:
                missing.append("DSH_TRUSTED_PROXIES（至少一个可信代理地址）")
            if self.allow_role_switch:
                missing.append("关闭 GK_ALLOW_ROLE_SWITCH")
            if missing:
                raise PermissionError("拒绝启动（intranet 模式配置不完整）：缺少 " + "、".join(missing))
        elif extra_hosts and self.auth_mode != "required" and not allow_insecure_remote:
            raise PermissionError(
                f"拒绝启动：DSH_ALLOWED_HOSTS 包含非本机主机 {extra_hosts}，必须设置 DSH_AUTH=required。"
            )
        if not is_local and self.auth_mode != "required" and not allow_insecure_remote:
            raise PermissionError(f"拒绝启动：监听非本机地址 {host!r} 必须设置 DSH_AUTH=required。")
        # M9 危险组合拦截（先判互斥，再判鉴权组合）
        if allow_insecure_remote and allow_flash:
            raise PermissionError("拒绝启动：--insecure-allow-remote 与 allow_flash=true 互斥。")
        if allow_flash and self.auth_mode != "required":
            raise PermissionError(
                "拒绝启动：allow_flash=true 必须配合 DSH_AUTH=required（禁止匿名模式授权真机烧录；"
                "单机自用如仅需本地管理权限请使用 --admin 而非开启匿名烧录）。"
            )
        if not is_local and self.allow_role_switch:
            raise PermissionError("拒绝启动：非本机监听时禁止开启 GK_ALLOW_ROLE_SWITCH=1（防远程自助提权）。")
        # A5 启动双保险：检测到真机方向 MCP 被启用时，默认拒绝启动，需显式 GK_ALLOW_LIVE=1
        live_ok = _truthy("GK_ALLOW_LIVE", False) if allow_live_mcp is None else bool(allow_live_mcp)
        if has_live_mcp_enabled and not live_ok:
            raise PermissionError(
                "拒绝启动：检测到 plc/embedded 方向的外部 MCP 服务已启用。"
                "为防单点配置误连真机，确需启用请显式设置 GK_ALLOW_LIVE=1。"
            )

    def redacted_summary(self) -> dict:
        return {
            "auth_mode": self.auth_mode,
            "default_role": self.default_role,
            "allow_role_switch": self.allow_role_switch,
            "allowed_hosts": list(self.allowed_hosts),
            "pbkdf2_rounds": self.pbkdf2_rounds,
            "trust_proxy": self.trust_proxy,
            "compiler_sha256_pinned": bool(self.compiler_sha256 or self.linux_plc_sha256),
            "require_compiler_hash": self.require_compiler_hash,
            "mcp_strict_allowlist": self.mcp_strict_allowlist,
            "enable_renode_script": self.enable_renode_script,
            "allow_native_pio": self.allow_native_pio,
            "export_allow_unverified": self.export_allow_unverified,
            "max_concurrent_api": self.max_concurrent_api,
            "max_concurrent_sse": self.max_concurrent_sse,
            "max_concurrent_runs": self.max_concurrent_runs,
            "run_credit_cap": self.run_credit_cap,
            "warnings": list(self.warnings),
        }
