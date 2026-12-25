# Changelog

## v0.18.7 (2026-12-25)

### 桌面图标更新
- 替换 `docs/plc-agent.ico` 为新的芯片图标（深蓝到青绿渐变底、芯片主体），含 16/24/32/48/64/128/256 共 7 档尺寸。
- 同步更新 `docs/shortcut-icon.png` 为同款图标 512×512 版本。

## v0.18.6 (2026-12-24)

### Layer 0 / Layer 1 全面收齐
- 下沉 `gk/kernel/executor.py`、`gk/kernel/log.py`、`gk/kernel/io.py`、`gk/kernel/runtime.py`（均保留两行 `sys.modules` 兼容垫片）；`gk/kernel/` 现已完整收齐 6 个基础设施模块。
- 下沉 `gk/governance/audit.py`（SHA-256 哈希链与防篡改校验）与 `gk/governance/db.py`（WAL / 外键 / 事务会话管理）。
- 静默 `except: pass` 上限由 39 进一步压降至 **30/30**（`gk/` 内严格 0 处）；`tools/check_layers.py` 达 **86 文件 0 例外边**。

### 独立桌面窗口与真 Docker 实测
- 新增 `desktop.py`（可选 `pywebview` 独立窗口启动器，含 `pythonw.exe` 下 `sys.stdout`/`sys.stderr` 自动重定向至 `out/desktop.log`）与可选依赖组 `.[desktop]`。
- `gk/kernel/executor.py` 加固容器引擎白名单（`podman` / `docker`）、`Scope` 自动 `rm -f`、以及只读根文件系统下的 `HOME=/tmp` 与 `CCACHE_DISABLE=1`。
- 新增 `deploy/docker/` 下 `chip_eda.Dockerfile`、`plc.Dockerfile`、`embedded.Dockerfile` 可复现模板。
- 新增 `gk/packs/chip_eda/samples/` 5 个开源 Verilog 样例模块与 3 个独立 Verilator C++ testbench，并通过 `run_chip_eda_container()` 在真实 Docker（`verilator/verilator:latest` · `--network=none --read-only --cap-drop=ALL`）下端到端实测：`counter` `pass`、`fsm_door_mut` `fail`。

## v0.18.5 (2026-12-24)

### Phase I1 — 开源芯片 EDA 样板包
- 新增 `gk/packs/chip_eda/pack.py` 与 `runner.py`（Verilator / Yosys 离线可测适配器），零改动接入 `DirectionPack` Protocol；缺工具链或无独立 testbench 一律判 `undetermined`。

### Phase H2 / H3 — 前端模块化与无障碍
- 将 `web/app.js` 从 **1918 行瘦身至 645 行**（缩小 66.4%），拆出 11 个独立模块：`replay.js`、`wave.js`、`devices.js`、`cases.js`、`agent_view.js`、`stats.js`、`points_edit.js`、`llm_cfg.js`、`mcp.js`、`spec_draft.js`、`signal.js`。
- 修复 `web/index.html` 中 `/js/replay.js` 加载顺序 bug，无头浏览器冒烟全绿（`check_browser=0`、`check_browser_account=0`）。
- 补齐 4 个纯图标按钮及 6 个主要下拉/输入框的 `aria-label`。
- 内置 PLC 示例（`q1`/`q2`/`q3`）从首页主项目列表隔离至默认折叠的「演示栏」（`#demoFold`），顶部下拉按「我的项目 / 演示示例」分组，底层数据完整保留。

## v0.18.1 (2026-12-23)

### Phase A — 拆依赖（六层架构基座）
- **A1** 新增 `gk/kernel/paths.py`（纯标准库，支持 `GK_REPO_ROOT`），统一接管仓库、输出、租户、工程、包路径。
- **A2** 解开五处倒挂引用并删除失效的 `drill.py`：`webapp/evidence.py` 下沉至 `gk/governance/evidence.py`（保留兼容垫片）；`McpManager` 与 `desktop_bridge.build_embedded_toolbox` 改为显式注入 `approvals`；`plugins.toggle_plugin` 改为显式注入 `audit`。
- **A3** `runtime.py` ↔ `policy.py` 与 `points.py` ↔ `registry.py` 解环。
- **A4** 新增 AST 分层检查器 `tools/check_layers.py` 并接入 CI；将通用 `BaseToolBox` 下沉至 `gk/bus/tools.py` 后，**全仓 76 个文件 0 条例外边**（`ALLOWLIST == {}`）。

### Phase D — 瘦内核与安全闸门
- **D1** 新增 `gk/kernel/scope.py`（线程安全 LIFO `Scope`、`RunContext`、四类副作用说明与三枚举 `ROLLBACK_CLASSES`）；`webapp/runner.py` 清理路径已接入 `Scope`。
- **D2** 新增 `gk/governance/approvals.py`，“所见即所批”视图/参数哈希校验接入 `flash_approvals.approve()`。
- **D3** **移除 `policy.py` 的 `_READONLY_PREFIXES` 自动放行**（未声明 `effects` 的外部工具默认 `EFFECT_UNKNOWN` 拒绝）；加强 `_DESC_DANGEROUS_RE` 捕获 `flash firmware/image/board/...`。
- **D4** `plugins.py` 新增 `validate_tool_manifest_entry()`（校验 `rollback` 三枚举、强制平台按 `effects` 计算 `approval_required`）。
- **D5** 新增 `gk/engine/runs.py` 四阶段运行生命周期包装器。

### Phase F & H — 方向包边界与静默捕获治理
- **F1–F3** 新增 `gk/bus/packs.py`（`DirectionPack` Protocol、`JudgeResult`、`PackRegistry`）以及 `gk/packs/plc/pack.py`、`gk/packs/embedded/pack.py` 适配器。
- **H4** 清除剩余 5 处比赛残留注释。
- **H5** 9 处高风险静默 `except: pass` 改为 stderr 日志；新增 `tools/check_no_silent_except.py` CI 门禁（`gk/` 严格 0 处，全仓 39/39）。

## v0.18.0 (2026-12-23)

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
