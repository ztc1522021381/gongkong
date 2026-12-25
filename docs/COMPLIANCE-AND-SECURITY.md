# 合规、安全与治理说明（gongkong v0.18.7）

> 产品定位：**离线 IEC 61131-3 ST 编写与三态逻辑仿真验收工作台（扫描周期时间基）**。
> 默认不连接真机、不直接写入生产 PLC、不替代功能安全认证（SIL/PL）或 HAZOP/LOPA 审查。
> **当前边界声明（N16/N17/R5）**：① **应用自身不提供内置 TLS**，内网/远程部署必须置于 TLS 反向代理之后并仅在显式 `DSH_TRUST_PROXY=1` 时信任 `X-Forwarded-Proto`；② **暂不支持完整多租户隔离**（`projects/` 为全局共享工程目录，多租户仅隔离运行态会话/验收包/快照/审计行）；③ **单机自用管理员操作**（接受候选版、配置 MCP、审批烧录/高危动作、导出 `.scl`）须以 `python web.py --admin` 启动；④ 检测到 `plc`/`embedded` 方向外部 MCP 被启用时，默认拒绝启动，需显式设置 `GK_ALLOW_LIVE=1`（A5 双保险）。

## 1. 数据分级与出境控制（M20）

| 级别 | 数据内容 | 允许出境至外部 LLM | 存储与保护 |
|---|---|---|---|
| L1 公开 | ST 语法速查、公开样例名、错误码解释 | 允许 | 仓库普通文件 |
| L2 内部 | 项目 ST 源码、点表 `spec.json`、仿真轨迹摘要 | 仅在用户显式配置外部 API 或经审批后允许 | 租户隔离目录，HTTPS 传输 |
| L3 机密/受控 | `config/llm.json`、`config/mcp.json`、`config/stm32_bridge.json`、API Key、口令、会话令牌 | **严禁** | `.gitignore` 隔离、`0600` 权限、PBKDF2/SHA-256 哈希、脱敏输出 |

- **出境控制原则**：使用本机 `proxy.py`（强制 `PROXY_TOKEN` / `out/proxy.token`，客户端仅对回环地址附带 `X-Proxy-Token`）或私有模型（Ollama/vLLM）可实现源码零出境；配置第三方 LLM 时仅允许 `https://`（本机回环除外），且禁止将旧 API Key 沿用到新主机。
- **计费口径说明**：当使用本机 DSH 模式代理（无上游 `usage` 返回）时，`proxy.py` 返回 `usage: null`、`usage_status: "unknown_dsh_mode"`，系统按 **CPU 秒**（60 CPU 秒 = 1 点）折算结算，绝不伪造 0 token。
- **单机与反向代理说明**：单机自用默认最小权限角色为 `user`，如需本机管理权限（接受候选版/保存 MCP 配置/审批烧录），请使用 `python web.py --admin` 启动；反向代理下仅在显式设置 `DSH_TRUST_PROXY=1` 时信任 `X-Forwarded-Proto: https` 附加 `Secure` Cookie 属性。

## 2. 安全合规框架映射（M21）

- **参考标准**：等保 2.0（GB/T 22239，二级/三级控制点对齐）、IEC 62443（区域/管道隔离与最小权限）、GB/T 36323（工控软件安全）。
- **密码算法**：
  - 口令存储：`PBKDF2-HMAC-SHA256`（默认 200,000 轮，可通过 `DSH_PBKDF2_ROUNDS` 调高至 600,000），恒定时间比较 `hmac.compare_digest`。
  - 会话令牌：服务端签发 `secrets.token_urlsafe(32)`，数据库仅存 SHA-256 摘要，Cookie 设置 `HttpOnly; SameSite=Lax`（HTTPS 下附带 `Secure`）。
  - 完整性与防篡改：`platform.db` `audit` 表与 `out/accept.jsonl` 均维护 SHA-256 哈希链（`prev_hash` / `row_hash`），可通过 `identity.verify_audit_chain()` 校验。
  - 固件快照绑定：真机烧录仅执行服务端私有只读快照（`0444`），对快照计算并强校验 SHA-256。
- **日志保留与磁盘保护（由 `webapp/retention.py` 在启动及每日定时任务中真实执行，三级分层）**：
  - 临时层（`out/sandbox`、`out/runs`、`out/tenants/*/runs` 无 `acceptance.json` 的中间产物）默认保留 30 天（`policy.RETENTION_DAYS_RUNS`）；
  - 证据层（`out/tenants/*/acceptance/`，与 `runs` 物理分离）**永不被 `prune_runs` 删除**；
  - 审计层（`platform.db` `audit` 表）热库默认保留 180 天（`policy.RETENTION_DAYS_AUDIT`），按记录所属月份归档至只读 `out/audit_archive/audit-YYYYMM-*.jsonl` 并生成 `manifest.json`（含文件 SHA-256），同时在 `audit_anchors` 表写入连续锚点（归档后 `verify_audit_chain()` 仍连续可校验）；跨进程写入由 `runtime.file_lock` + `BEGIN IMMEDIATE` + `prev_hash` 唯一索引串行化；
  - 固件烧录快照按**租户**独立配额上限 100 份（`policy.MAX_OUT_SNAPSHOTS`），清理时跳过被 `pending`/`approved` 审批单引用的在途快照；启动时自动清理超过 6 小时的孤儿沙箱。
- **插件与租户目录信任边界（P-1/P-5）**：`plugins.d/*` 启用的外部插件在启动前与 `tools/list` 后均须通过 `config/mcp.lock.json` 校验（未锁定或 schema 哈希漂移一律 fail-closed 拒挂并写 `plugin_lock_drift` 审计）。租户目录 `out/tenants/<id>/plugins.d/` 写权限等同于可为该租户配置 `offline` target 的 stdio MCP 命令（真机 target 仍受 `is_live_capable_mcp()` 拦截），生产环境应严格限制租户目录文件系统写权限。
- **备份与应急响应**：
  - 关键数据：`out/platform.db`、`out/tenants/`、`out/accept.jsonl`、`projects/`。建议每日离线加密备份。
  - 若发生疑似密钥泄露或异常烧录审批：立即停止服务、`config/stm32_bridge.json` 置 `enabled=false, allow_flash=false`、吊销外部 API Key、清理 `sessions` 表并导出审计哈希链保全证据。

## 3. AI 生成内容标识与人工签核（M22）

- **验收包 v3（`ACCEPTANCE_VERSION = 3`）**：每次 Agent 运行产出的 `acceptance.json` 在 `model` 字段中显式记录：
  - `generated_by_ai`: `true`
  - `prompt_sha256`: 提示词摘要
  - `model` / `provider`: 实际调用的模型标识
- **人机边界**：Agent 只能写入沙箱内的候选版 `agent.st`，不能直接覆盖工程 `main.st`；真机烧录只能创建绑定只读快照 SHA-256 的审批单，需人工在「外部工具链 / COMSOL / MCP 接口」面板批准（`DSH_AUTH=required` 下强制职责分离：`approved_by != requested_by`）。

## 4. 全平台 11 个入口威胁模型（`policy.ENTRY_POINTS`）

1. `web_http_sse`：CSRF/DNS Rebinding、Origin/scheme/port、Host 白名单、并发信号量（由 `webapp/settings.py` 统一驱动：API 64 / SSE 16 / Run 4）、拒绝 `chunked`、4MB 请求体上限、脱敏 500；启动强制 M9 危险组合校验（`allow_flash=true` + `DSH_AUTH=off` 拒启、`--insecure-allow-remote` 与 `allow_flash` 互斥、非本机禁止 `GK_ALLOW_ROLE_SWITCH=1`）；仅 `DSH_TRUST_PROXY=1` 时信任 `X-Forwarded-Proto`。
2. `cli.py`：仅限本地工作区与受控 `runtime.exec_cmd`。
3. `eval.py`：与主内核共享 `verdict.py` 与 `run_plc.py` 沙箱。
4. `mcp_server.py`：只暴露受控语义工具，拒绝 `FORBIDDEN_TOOL_NAMES`。
5. `dsh-plugin/engine/bridge.py`：`cmd_save` 锁死 `PLC_LAB_SAVE_ROOT` + `.st` 扩展名 + `is_relative_to`；`dsh-plugin/lib/index.js` 传工作区相对路径并由 `engine.js` 注入 `PLC_LAB_SAVE_ROOT`。
6. `dsh-plugin/engine/simulator.py`：单遍状态机 ST 词法审查 + LLVM IR 外部符号白名单 + `runtime.exec_cmd` 资源上限。
7. `proxy.py`：默认 `127.0.0.1`、启动强制 `PROXY_TOKEN`（未设即退出码 2）、常时 Token 校验、拒绝 `chunked`、8MB 上限、`Content-Type: application/json`、4xx 主动关连接、`dsh_invoke` 走 `runtime.exec_cmd`、无假零 token。
8. `tools/comsol_mcp_server.py`：默认根 `out/comsol`（非仓库根）、`model.save` 仅 `.mph`、XML DTD/ENTITY 拦截、默认 `mode='batch'`（进程内 MPh 求解需显式 `COMSOL_ALLOW_INPROCESS_SOLVE=1`）并经 `runtime.exec_cmd` 可硬终止。
9. `third_party_mcp`：严格默认拒绝未知工具，显式 `allowed_tools` 亦不能绕过 `effects` 审批；高危工具调用经 `flash_approvals.consume_or_request_action` 审批；服务级 `required_env` 白名单声明；`runtime.attach_job` / `kill_tree` / `start_new_session` 进程树管控；stdout 单行 4MB 上限；HTTP 禁重定向与云元数据 SSRF。
10. `tools/check_scripts`：`check_governance.py` AST 静态红线（含禁裸 `subprocess.run`/`Popen`）、精确入口集合比对、`settings.py`/保留期使用点断言与清单一致性校验；可通过 `tools/dump_mcp_tools.py` 导出已启用服务全量清单。
11. `embedded_desktop_bridge`：空 `allowed_roots` 拒绝回退、`EXT_WRITABLE_EXTS` 去掉 `.ini/.cmake/.txt`、禁用 `keil_flash`、`cubeprog_flash` 无 `.split()` + 探针正则 + 私有只读快照 + 统一 SWD 锁。

## 5. 角色与接口权限矩阵

| 权限级别 | GET 接口 | POST 接口 |
|---|---|---|
| **Public（登录前可用）** | `/api/auth/status`, `/api/directions` | `/api/auth/login`, `/api/auth/logout` |
| **User（普通用户，最小权限默认）** | `/api/auth/me`, `/api/projects`, `/api/runs`, `/api/artifacts`, `/api/artifact`, `/api/llm/config`, `/api/history`, `/api/stats`, `/api/points`, `/api/acceptance`, `/api/acceptance/get`, `/api/code`, `/api/faults`, `/api/spec/draft`, `/api/spec/draft/status`, `/api/signal/datasets`, `/api/signal/scan`, `/api/tune/state` | `/api/auth/role`（仅显式开启开关且 `DSH_AUTH=off`）、`/api/run/ticket`, `/api/run/cancel`, `/api/replay`, `/api/signal/analyze`, `/api/code/reset`, `/api/spec/draft/start`, `/api/spec/draft/cancel`, `/api/spec/draft/clear`, `/api/tests/run`, `/api/tests/clear`, `/api/import` |
| **Admin（管理员专用）** | `/api/mcp/config`, `/api/flash/approvals`, `/api/balance/vendor` | `/api/mcp/config`, `/api/mcp/test`, `/api/flash/approve`, `/api/flash/deny`, `/api/llm/config`, `/api/llm/config/reset`, `/api/llm/test`, `/api/task/save`, `/api/project/delete`, `/api/spec/save`, `/api/spec/apply`, `/api/spec/restore`, `/api/code/save`, `/api/code/accept`, `/api/code/rollback`, `/api/code/restore`, `/api/export/tia_scl`, `/api/faults/clear`, `/api/tune/start`, `/api/tune/reset`, `/api/signal/inject` |

## 6. 高危能力控制矩阵（A2，`policy.RISK_CONTROLS_MATRIX`）

| 能力类别 | 强制控制项 |
|---|---|
| `export_plc`（TIA `.scl` 导出） | `admin_only`、`acceptance_gate`、`content_sha256`、`code_sha256`、`audit_hash_chain` |
| `flash_device`（真机烧录） | `admin_only`、`readonly_snapshot`、`file_sha256`、`probe_serial_regex`、`sod_when_auth`、`audit_hash_chain` |
| `mcp_write_device`（外部写设备） | `explicit_allowlist`、`action_approval`、`payload_sha256`、`sod_when_auth`、`audit_hash_chain` |
| `mcp_exec_host`（外部主机执行） | `explicit_allowlist`、`action_approval`、`payload_sha256`、`runtime_limits`、`audit_hash_chain` |
| `mcp_desktop`（外部桌面 GUI） | `explicit_allowlist`、`action_approval`、`payload_sha256`、`audit_hash_chain` |
