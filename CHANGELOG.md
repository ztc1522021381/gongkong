# Changelog

## Unreleased (post v17.5)

### Stage 1 — 结论可信
- **1.1** 新增 `webapp/evidence.py` 冻结单一不可变 `Subject`，收尾只认沙箱中保存的 `agent.st`（旧候选版改为 `agent.base.st` 只读参考）；规则与场景结果绑定 `source_sha256`；修复 `tools.py` 中 `save_file(name, source)` 缺少默认参数导致的静默失败。
- **1.2** 嵌入式结论绑定工程级 `bundle` 哈希、检查 `static_ran`、重复测试有失败必判失败、如实标注 `strength="requirement_tests"`（不再伪造变异数）。
- **1.3** 验收闸门校验 `spec_sha256`；`out/accept.jsonl` 写入加 `path_lock` 修复并发丢行；`code_action` / `export_tia_scl` 支持按 `run_id` 精确接受与导出。
- **1.4** `specgen._check()` 改用 `verdict.compare_value`，不再将模拟量截断为整数。
- **1.5** `replay.run()` 与 `specgen._run()` 改用独立 `TemporaryDirectory`，消除并发覆盖。
- **1.6** `agent.py` 记录结构化 `stop_reason`（`completed / max_turns / stream_error`），超时原因输出实际 `run_timeout`。

### Stage 2 — 内网试用
- **2.1 / 2.5** 新增 `projects` / `candidates` 表、按运行隔离保存候选版、取消运行不回写共享 `agent.st`、`spec_save` 乐观锁 409；新增 `api.session_key(ctx)` 并将 `history` / `stats` 切到 `store.read_history(ctx)`。
- **2.2** 严格校验 `DSH_AUTH`（仅允许 `off`/`required`），新增 `GK_DEPLOY_MODE=local|intranet` 与 `DSH_TRUSTED_PROXIES`，`off` 模式拒收转发头，登录限速升级为三档。
- **2.3** 前端拆开 `loginRequired()` 与 `showBilling()`，401 统一触发 `auth:expired`，未知角色默认 `"user"`，SSE 入口解耦身份与额度校验。
- **2.4** 新增 `python -m webapp.accounts` CLI、三角色（`user/engineer/admin`）、声明式路由权限表、自描述 `pbkdf2_sha256$<rounds>$<salt>$<hex>` 哈希、停用/改角色立即吊销全部会话。
- **2.6** 新增 `run_jobs` / `run_events` 表与 `webapp/jobs.py`（单调 `seq` 断线续传、启动恢复 `interrupted`）。
- **2.7** 新增 `webapp/migrations.py`（`PRAGMA user_version` + 显式事务 + 迁移前在线备份），全仓外层 `_conn()` 改为 `_db()` 并纳入 `check_governance.py` 6f 断言。
- **2.8** `credit_ledger` 新增 `kind` 列、`reservations` 表、启动退回孤儿预占、金额收敛到 0.001。
- **2.9** 新增 `webapp/log.py` JSON 结构化日志与统一脱敏、`/healthz`、`/readyz`、访问日志剥离 query string、清理与审计校验分段。
- **2.10** 新增 `deploy/gongkong.service`、`deploy/nginx.conf.example`、`deploy/backup.sh`、`deploy/restore.sh`。

### Stage 3 / 4 / 5 / 6
- **3.1** 新增 `webapp/executor.py`（`Executor` / `Session` Protocol、`LocalExecutor`、`ContainerExecutor` 加固参数、`intranet` 禁本机执行）。
- **3.2** `policy.py` 新增 `ExecutionLimits`、`validate_limits()`、`check_input_caps()` 与 `Deadline`。
- **3.3** `GK_ALLOW_LIVE` 在保存配置与每次 `McpManager.call()` 实时复核；移除 COMSOL 仓库根目录默认放行。
- **4.1 / 4.2 / 4.3** 审批单存储脱敏完整参数并回写执行结果；`pio test` 强制 `--without-uploading` 并拦截自定义上传钩子；探针锁全机共享。
- **5.2** 拆开 `_board_of()` 与 `_peripherals_of()`。
- **6.2 / 6.3 / 6.4 / 6.6 / 6.7 / 6.9** 单方向坏配置隔离、模型下拉框诚实只读提示、前端未转义补全、移除 `v12` 与“给评委看”残留、统一业务错误类 `webapp/errors.py`、补齐治理文档。

## v17.5 (2026-12-22)
- 完成 P-1~P-9、R13 预设锁 SHA/版本、`GOVERNANCE_ASSETS` 登记表与 `check_stage3_isolation.py` 重新基线化。
