# 工业智能体初级（Industrial Agent Junior）

一个能自己写 ST、自己编译、自己逐周期仿真、自己改到**每条安全规则都被激励打到**的 IEC 61131-3 智能体，附一套可视化控制台。

原名「PLC 讲解台」，2026-12 更名为「工业智能体初级」，内部代号仍是 `plc-lab`。

> **产品定位：离线 ST 编写与逻辑仿真验收助手（扫描周期时间基）。**
> 不接真机、不写 PLC、不接现场总线。验收包成立之前，不称「工业控制系统」。
> **单机自用提示**：默认角色为最小权限 `user`，如需本机管理操作（接受候选版、保存 MCP 配置、审批真机烧录），请以 `python web.py --admin` 启动；`proxy.py` 强制要求 `PROXY_TOKEN`（`run.bat` 会自动生成并持久化至 `out/proxy.token`）。

---

## 0.1 多方向工作台（v16）

控制台顶部有**方向切换**：PLC / 嵌入式 / 化工工艺。切到哪个方向，提示词、可用工具、
专有视图、主题色就换成那个方向的一套；对话框、模型选择、Agent 循环、验收三态、
审计和历史是三个方向共用的。

```
gongkong/
├── directions.py              方向注册表：扫描 directions/ 自动加载
├── directions/
│   ├── plc/                   direction.yaml · prompt.md · judge.py
│   ├── embedded/              direction.yaml · prompt.md · judge.py · tools.py · renode.py · samples/
│   └── chem/                  建设中占位
```

**加方向不改内核**：往 `directions/` 加一个目录就行，内核（agent 循环、llm、
工具注册与治理层、verdict 三态框架）一行都不用改。
`tools/check_direction_extensibility.py` 验证这一点，
`tools/check_stage3_isolation.py` 核对「接入嵌入式期间内核改动数 = 0」。

### 三条硬规则

1. **没有 `judge.py` 的方向不能上架** —— 结论只能由验证器给出。标 `status: available`
   但没有 judge 的方向，加载器直接报错。
2. **方向不能自带前端代码** —— 只能声明要哪些平台渲染器（`code` / `table` /
   `timeseries` / `verdict` / `acceptance` / `log` / `file` / `diff` / `diagram` / `markdown`）。
3. **方向 id 必须与目录名一致**，且在白名单内。

### 嵌入式方向（v16 阶段 3）

判据与 PLC 同构（规则四态 + 整次三态），但「规则」的含义不同：
PLC 的规则是**联锁**（触发条件 + 期望），嵌入式的规则是**需求**，
每条需求必须有对应的单元测试。

| 规则四态 | 嵌入式含义 |
|---|---|
| `executed_pass` | 有测试，测试在模拟器里通过 |
| `executed_fail` | 有测试，测试失败 |
| `unparseable` | 需求文本空，或引用的测试不存在 |
| `uncovered` | 需求没测试 / 测试被跳过 / 运行中断没跑到 |

三态判据：

```
编译失败 或 测试失败 或 静态检查有高危     → 未通过
需求没对应测试 / 模拟器缺外设模型 / 零需求  → 未判定
编译通过 + 静态无高危 + 每条需求测试通过    → 通过
```

**能力**：PlatformIO 6.2.0（编译/测试/静态检查）+ Renode 1.17.1（真实 ARM 固件 +
67 个 STM32F4 外设模型）+ Unity 2.6.1 + cppcheck 2.11。

**金样例**（`directions/embedded/samples/`，实测 22 个测试、6 条需求全覆盖）：
`gpio_blink`（GPIO 闪灯）、`uart_echo`（回显 + 溢出 + 超时）、`timer_irq`（定时器中断）。

**负向验证**（5 种破坏必须被抓）：

| 破坏 | 期望 | 实测 |
|---|---|---|
| 引入越界写（缓冲满还写） | fail | ✓ |
| 翻转周期算错（1000→1001） | fail | ✓ |
| 删掉一条需求的测试引用 | undetermined | ✓ |
| 删掉 `requirements.json` | undetermined | ✓ |
| 引入未初始化变量 | fail | ✓ |

两个「空真」漏洞已修：
- **零需求判通过** —— 没有 `requirements.json` 时「每条需求都被覆盖」是空真，
  与阶段 0 修的「空规则集得通过」同类。零需求一律未判定。
- **已抓到的测试失败被稀释成未判定** —— `pio test` 失败后 SIGHUP 提前退出，
  后续测试不出现在输出里，原实现把「没出现」当「测试不存在」。改为：
  正常运行但测试不存在 → `unparseable`；运行中断没跑到 → `uncovered`；
  已抓到任何失败 → `executed_fail` 优先，绝不被稀释。

### 建设中方向

化工当前是 `status: building`：控制台显示「建设中」占位，**不允许运行**，
`/api/run` 会明确拒绝并说明原因。责任边界写在
`directions/chem/direction.yaml` 的 `planned.responsibility_boundary` 里 ——
不输出可直接用于现场的报警值/联锁值/安全阀整定值，不替代 HAZOP/LOPA/SIL 定级。

### 状态按会话隔离

`LAST_CODE` / `JOBS` / `VIEW_BASE` 不再是进程级单例，键是 `(session, task)`。
前端每个标签页生成一个 session id（存 sessionStorage），所有请求自动带上。
两个人同时用同一个项目不会互相覆盖「最近提交的代码」。

---

## 0.2 外部工具链 / STM32 / COMSOL / MCP 与威胁边界说明

> **重要声明（与实际代码能力保持一致）**：核心 PLC 工作台不接真机、不写 PLC、不接现场总线；但仓库内含**可选且默认关闭**的嵌入式桌面工具链桥（Keil5 / CubeProgrammer / 外部 MCP）与 COMSOL stdio MCP 适配器。启用这些可选适配器后，请按以下安全边界与风险模型使用：

- **认证与最小权限**：
  - 鉴权开关仅由 `DSH_AUTH` 决定（不再因删掉或未配置 `config/llm.json` 而关闭登录）。监听非本机地址（如 `0.0.0.0`）且 `DSH_AUTH=off` 时，服务拒绝启动。
  - 本地服务默认角色为 `user`（普通用户），且默认禁止前端自助升权为 `admin`。如需本机管理，请显式加 `--admin`（或 `GK_DEFAULT_ROLE=admin`）；如需演示切换角色，请加 `--allow-role-switch`。
- **真机烧录服务端人工审批（非模型参数）**：
  - 烧录（`keil_flash` / `cubeprog_flash`）默认关闭（`allow_flash=false`）。工具 schema 中**不存在**任何供模型自填的确认参数。
  - 开启 `allow_flash=true` 后，模型调用烧录只会创建绑定 `(租户, 路径, 固件 SHA-256, 探针序列号, 烧录地址)` 的**一次性限时待审批单**（默认 5 分钟过期）；只有管理员在 `/api/flash/approve` 明确批准后才会持有探针互斥锁并复核 SHA-256 后执行。真机烧录路径未在本仓库实机验证。
- **MCP 配置、白名单与风险分级**：
  - `GET /api/mcp/config` 与 `GET /api/flash/approvals` 纳入 `ADMIN_GET`，普通用户返回 `403`；直接调用接口层时非管理员对 `env` / `headers` 一律脱敏。
  - `POST /api/mcp/test` 只允许测试当前租户**已保存**的服务 `id`，拒绝请求体里的 `server` / `command` / `args`。
  - stdio MCP 严格命令白名单**默认开启**（禁止 Shell、内联代码参数、任意 `cwd` 及冒充路径的包运行器）；子进程使用最小环境变量并屏蔽 `LD_PRELOAD`、`PYTHONPATH`、`NODE_OPTIONS`、`UV_INDEX_URL` 与 LLM API Key。
  - MCP 工具按风险分级（`read` / `write_host` / `write_target` / `desktop_control` / `shell`）；未显式写入 `allowed_tools` 时，默认拒绝高危目标板/桌面/Shell 类工具。
  - 注意：部分开源 MCP 预设使用 `git+https://`、`uvx` 或 `npx -y` 且未锁定 commit/版本，生产环境启用前请自行固定版本并审计。
- **嵌入式工作区与 ST/JIT 安全边界**：
  - 嵌入式 `save_file` 仅允许写入 `src/`、`lib/`、`include/` 下的源码/头文件扩展名，禁止修改 `platformio.ini`、`*.py`、`test/*`、`requirements.json` 等配置与考卷文件；`cppcheck` 已禁用 `--inline-suppr`。
  - PLC 仿真在编译/JIT 前拒绝 `VAR_EXTERNAL`、`EXTERNAL`、`REF_TO`、`POINTER TO`、`ADR(`、`__SYSTEM` 等危险语法，子进程使用最小环境并在 POSIX 上施加 CPU 与地址空间上限。
  - `bin/plc.exe`（Windows，约 122 MB，Git LFS）在 CI 中校验固定 SHA-256（`26b8a0f8…`）；`bin/iec61131std.dll` 为仓库历史预编译二进制（当前 Python 代码未引用，若不使用可自行核验或移除）。
- **租户隔离与审计**：
  - 非默认租户的 MCP 与桌面桥配置按租户存放在 `out/tenants/<tenant_id>/config/`（默认单机模式仍沿用 `config/`）。
  - `allow_flash`、`allowed_roots`、`comsol_allowed_roots`、MCP 配置变更、登录失败、代码接受/回滚、烧录审批均写入审计表（仅记密钥键名，不记明文）。
  - SQLite 中的会话令牌存为 SHA-256 哈希，登录响应不再回传原始会话令牌。
- **COMSOL 零端口 stdio MCP**：
  - 通过 `tools/comsol_mcp_server.py` 以 stdio 子进程方式运行，无需新开监听端口；文件读写受 `COMSOL_ALLOWED_ROOTS` 目录白名单隔离，导出接口限制文件扩展名。真机 COMSOL Multiphysics 求解路径尚未在实机环境验证。

---

## 0. 结论模型：「通过」到底指什么

这是本项目的核心口径，工具层、收尾层、统计层、界面共用 `verdict.py` 一处定义。

### 规则级四态

| 状态 | 含义 | 对整次结论 |
|---|---|---|
| `executed_pass` | 触发条件在轨迹中至少成立一次，期望检查全部满足 | 「通过」的前提之一 |
| `executed_fail` | 条件成立后期望不满足 | 整次 **未通过** |
| `unparseable` | 规则无法被判定器解析，或结构化校验失败 | 整次 **未判定** |
| `uncovered` | 能解析，但本次轨迹里触发条件从未成立（含持续时间未满足） | 整次 **未判定** |

### 整次三态

| 结论 | 精确定义 |
|---|---|
| **通过** | 编译/校验成功；点表与代码一致；每条联锁与安全规则都是 `executed_pass`；场景用例全部 `pass`；变异自检每条 `killed≥1`；agent 正常收尾；编译器为真实文件且哈希已记录 |
| **未通过** | 任一规则 `executed_fail`，或校验失败，或点表不一致，或场景用例 fail |
| **未判定** | 任一规则 `unparseable` / `uncovered`；或编译器缺失/为 LFS 指针；或场景用例缺失；或运行超时录播；或点表读失败 |

**未判定不得计入通过率的分子，界面也不得显示绿色「通过」。**

汇总规则（`verdict.decide_verdict`）：

```python
if any(rule.state == executed_fail):                      FAIL
elif any(rule.state in (unparseable, uncovered)):         UNDETERMINED
elif compiler_missing or tests_missing_for_safety_rules:  UNDETERMINED
elif all(executed_pass) and scenes_ok and mutants_ok
     and validate_ok and consistent:                      PASS
else:                                                     UNDETERMINED
```

**已废弃的口径**：`independent.ran` 只表示「判定器被调用过」，不再作为「独立验证成立」的充分条件。
`independent.interlocks = len(spec.interlocks)` 已改为 `rules_total / rules_parsed / rules_executed / rules_failed / rules_unparseable / rules_uncovered`。
工具文案在有 `unparseable`/`uncovered` 时禁止出现「仿真通过」。

### 验收包 `out/runs/<run_id>/acceptance.json`

每次运行结束落盘，接受候选版之前界面必须展示它。字段级结构：

```json
{
  "acceptance_version": 3,
  "run_id": "20261205T001852Z-q2-a3f1",
  "project_id": "q2",
  "verdict": "undetermined",
  "verdict_cn": "未判定",
  "verdict_reason": ["rule_uncovered:安全门", "tests_missing"],
  "artifacts": {
    "spec_sha256": "…", "code_sha256": "…", "main_st_sha256": "…",
    "compiler_path": "bin/plc.exe", "compiler_sha256": null,
    "compiler_lfs_pointer": true, "compiler_pointer_oid": "sha256:26b8a0f8…",
    "scan_ms": 10, "time_base": "scan_cycle",
    "wall_clock_note": "持续时间按 scan_ms×周期数换算，不是操作系统墙钟"
  },
  "rules": [{"id": "q2/interlock/气缸未复位", "kind": "interlock", "state": "unparseable",
             "parse_error": "expected trigger with comparator and arrow", "fails": []}],
  "rules_summary": {"rules_total": 4, "rules_passed": 0, "rules_unparseable": 1, "rules_uncovered": 3},
  "rules_declared": 4,
  "content_sha256": "…",
  "scenes": {"ran": false, "reason": "tests empty", "results": []},
  "mutants": {"ran": false, "killed": 0, "tried": 0},
  "consistency": {"ok": true}, "validate": {"ok": true},
  "agent": {"turns": 6, "tool_calls": 11, "timed_out": false, "finished": true},
  "vertical": {"id": "plc"}
}
```

- `rules_declared`：规格声明的规则条数。判定器交回的条数必须与之相等，否则未判定。
- `content_sha256`：整包哈希（不含自身），写入后不可修改。

### 接受闸门（三条）

1. 验收包**只能由 worker 写入** —— `POST /api/code/accept` 请求体里的 `acceptance` 一律忽略（可伪造）。
2. 接受时比对验收包里的 `code_sha256` 与当前 `agent.st` 的哈希，不一致就拒绝（防止验收的是旧代码）。
3. `verdict ≠ pass` 时默认拒绝；`force=True` 需界面二次确认，并一定写 `out/accept.jsonl` 审计。

文案固定：「接受只会把 agent.st 写入 main.st，不会把未判定改成通过」。

### 旧通过记录何时作废

`history.jsonl` 里没有 `acceptance_version` 的行是旧口径（`bool(ran)` 驱动通过），
界面显式标「旧口径，不可用于验收」，也不计入新通过率。

### 全仓只有一处「通过」定义

`verdict.decide_verdict` 是唯一的出处。任何入口都只能读验收包，不能自己算：

| 入口 | 以前 | 现在 |
|---|---|---|
| 网页主链路 | 已用三态 | 不变 |
| `eval.py` | 最后一次 simulate ok 且没报错 | 读 `simulate_st` 返回的 verdict |
| `dsh-plugin` | `"passed": not violations` | 调用 `verdict.decide_verdict` |

`tests/test_golden_verdict_chain.py::test_single_source_of_pass_definition` 守住这条。

### 判定链金样例

`tests/test_golden_verdict_chain.py`（25 项）+ `tests/golden/verdict_chain.json`：

- 四个项目规则条数冻结（4/4/6/5）
- 每条规则喂三种轨迹：满足→`executed_pass`、违反→`executed_fail`、未触发→`uncovered`
- 整次三态：全满足→pass、任一违反→fail、任一未触发→undetermined
- 空轨迹与条数不符都必须未判定

平台化每搬一次代码都必须让金样例原样通过。更新快照只在**故意**改判定口径时做
（`tools/freeze_golden.py`），并在提交信息里写明原因。

### 超时不再回放旧记录

「录播」是比赛演示逻辑，工作台里会误导人，已从产品里删掉。
超时如实标 `undetermined`，理由写 `run_timeout`。

---

## 1. 它到底做了什么

```
用户需求 / 题面
   │
   ▼
LLM（DeepSeek，经本地代理） ──► 决定调哪个工具
   │
   ├─ validate_st   → plc.exe --check          语法/类型/行号
   ├─ simulate_st   → plc.exe --ir → llvmlite  JIT 执行 + 扫描周期 + trace + 规则四态
   ├─ explain_error → plc.exe explain          错误码知识库
   ├─ lookup_docs   → 内置速查表               TON/CTU 模板
   ├─ save_file / read_file                    工作区文件（只允许 projects/）
   │
   ▼
未判定 → 读规则四态 → 补激励 → 再跑 …… 直到 verdict == pass
```

核心不是「生成代码」，是「闭环收敛」。没有仿真和断言，agent 只能猜；有了 trace，它一次就能看出「T1.Q 晚了 10 个周期」这种问题。

**裁判必须可靠**：模型的奖励信号是工具返回字符串。字符串说「已执行 N 条」「仿真通过」，模型就会少写甚至不写联锁激励（写了反而可能暴露 violation）。这不是模型不听话，是裁判在发错误学分。所以本轮把「调用过判定函数」和「N 条都判了」彻底分开。

除了写码，还有两条独立能力：

- **趋势预警**：对温度/电流等测点做 RSI（相对强弱指标）+ 线性斜率 + R² 三判据。**数据是公式合成的演示曲线，不是现场测点**。
- **阈值自搜索**：模型不动，让它反复改「识别 harness」——7 个阈值 + 7 条结论句模板。保留条件是**训练分不下降且盲测分不下降**。这是带约束的阈值搜索，**不构成「自我改进」能力承诺**。

---

## 2. 30 秒启动（Windows）

```
1) 双击 setup.bat        首次安装：建 .venv、装依赖、补齐引擎、生成 .env
2) 双击 launch.vbs       一键起代理 + 控制台，自动打开 http://127.0.0.1:7860/
```

已经有 `.venv` 的老机器，直接第 2 步即可。

模型通道二选一（`.env`）：

- 本机装着 DSH（DeepSeek Harness）→ 不填 key 也能用，走 `proxy.py --dsh` 复用已登录模型（推荐）
- 只有 DeepSeek 官方 key → 把 `DEEPSEEK_API_KEY` 填上，走直连

---

## 3. 控制台里有什么

| 视图 | 看什么 |
|---|---|
| 总览 | 通过率（未判定不计分子）、运行次数、平均轮次/耗时、最近运行记录、耗时趋势 |
| 点表 | ST 里的 `VAR` 与点表逐条核对，15/15 一致 |
| 步序 | 从 ST 静态抽取的步序、动作、跳转条件 |
| 故障 | 用例与覆盖率、变异得分、安全规则、故障注入记录、台账留档 |
| 代码 | 真实 trace 波形、逐周期回放、手操台注入输入 |
| Agent | **验收包面板**（结论三态、规则四态明细、哈希、编译器状态）+ 时间线 + 本次故障 + 工具耗时 |
| 设备 | `projects/<项目名>/spec.json` 里 `devices[]` 驱动的设备关系图 |
| 趋势预警 | 4 段演示数据 + 8 段盲测数据播放，左阈值/右 RSI 对照条，**强制「演示数据」徽章** |
| 阈值自搜索 | 训练分/盲测分双曲线、阈值基线 vs 当前、搜索记忆表、一键起跑 |

---

## 3.1 从 GitHub 克隆要注意

`bin/plc.exe`（122MB，RuSTy 编译器）走 **Git LFS**。直接 `git clone` 前先装 LFS：

```bash
git lfs install          # 只需一次
git clone https://github.com/ztc1522021381/gongkong.git
```

没装 LFS 的话，拿到的是 134 字节的指针文件。**本项目现在会识别指针**：

- `compiler_probe.compiler_status()` 检测 `version https://git-lfs.github.com/spec/v1` 开头、缺失、或小于 1MB
- 指针时 `tests/test_selftest_smoke.py` 真的 `skip`（以前用 `exists()` 判断，指针也 exists，于是跑起来 Permission denied）
- 指针时 `simulate_st` 返回 **未判定**，验收包写 `compiler_lfs_pointer: true`，界面顶部横幅「编译器缺失，本次不得验收」
- 补一句 `git lfs pull` 即可

**支持矩阵：Windows + Git LFS 真文件。** CI 有两个 job：`pure-python`（ubuntu，不拉 LFS，指针时显式 skip 并在 summary 写原因）和 `windows-engine`（windows-latest，`lfs: true`，跑 selftest + bridge + 至少一条 simulate）。

---

## 4. 三种用法（同一套工具，三种宿主）

**A. 独立 CLI**
```powershell
run.bat --demo          # 演示闭环
run.bat --selftest      # 不联网，10 项自检（任何一项失败返回非零）
run.bat --web           # 只起控制台
```

**B. MCP 服务器**（任何 MCP 客户端可接）
```powershell
.venv\Scripts\python.exe mcp_server.py
```
stdio + newline-delimited JSON-RPC 2.0，客户端配置片段见 `mcp_server.py` 顶部注释。

**C. DSH 插件**（`dsh-plugin/`，工具名 `plc_check` / `plc_simulate` / `plc_explain` / `plc_docs` / `plc_save`）
在 DSH 里直接说「用 ST 写一个三层皮带联锁并验证时序」，agent 会自己调这五个工具。

---

## 5. 目录

```
gongkong/
├── setup.ps1 / setup.bat      首次安装
├── launch.ps1 / launch.vbs    一键启动（窗口隐藏）
├── run.bat                    命令行入口
├── web.py                     控制台入口（真正的实现拆在 webapp/：路由/接口/agent 运行/来源校验/统计口径）
├── webapp/                    server.py 路由与 SSE · api.py 接口 · runner.py agent 运行与验收包 · security.py 来源校验/Host 白名单/ticket · state.py 按会话隔离 · history.py 三态统计
├── web/                       index.html + app.js（原生 JS，无构建）
├── directions.py              方向注册表：扫描 directions/ 自动加载，无 judge 不得上架
├── directions/plc/            direction.yaml · prompt.md · judge.py（第一个方向）
├── directions/embedded/       direction.yaml · prompt.md · judge.py · tools.py · renode.py · samples/（三个金样例）
├── directions/chem/           建设中占位（含责任边界）
├── deploy/setup_linux.sh      Linux 一键部署（装依赖 + 拉编译器 + 验证判定链）
├── verdict.py                 结论模型：规则四态 + 整次三态 + 结构化校验 + 验收包（全仓唯一的「通过」定义）
├── compiler_probe.py          编译器可用性探针（识别 LFS 指针 / 缺失 / 过小）
├── agent.py                   loop（无花招）；提示词按方向读 directions/<id>/prompt.md
├── llm.py                     OpenAI 兼容适配层
├── tools.py                   6 个工具 + 治理层；simulate_st 返回规则四态与三态 verdict
├── run_plc.py                 校验 → IR → JIT → 扫描周期 → 断言（子进程全部带超时）
├── layout.py                  LLVM IR 结构体布局解析（含嵌套 FB/vtable）
├── trend.py                   趋势预警（RSI/斜率/R²/判定/参数扫描）
├── threshold_search.py        阈值自搜索（提案→剪枝→训练+盲测评测→记忆）
├── registry.py / specgen.py / points.py / replay.py   项目注册表、spec 生成、点表与规则四态判定器、回放
├── proxy.py                   OpenAI 兼容代理（--dsh / --mock / 直连）
├── mcp_server.py              MCP stdio 服务器（零依赖）
├── selftest.py                离线自检（CLI 与控制台共用）
├── tools/                     migrate_specs.py 结构化迁移 · check_cases.py 实跑用例 · check_undetermined.py 未判定底线 · e2e_check.py 端到端 · trace_case.py 单用例轨迹 · check_direction_extensibility.py 方向扩展性 · check_stage2.py 前端模块与产物 · check_browser.mjs 无头浏览器实测 · check_stage3_isolation.py 接入方向不改内核 · freeze_golden.py 金样例快照
├── tests/                     pytest：纯 Python 部分不需要 plc.exe，编译器相关按 compiler_status 真跳过
│   └── golden/                判定链金样例快照
├── dsh-plugin/                DSH 插件（含 engine/bridge.py；engine/layout.py 只是转发根目录那份）
├── bin/plc.exe                RuSTy 1.0.8 编译器（122MB，GitHub 上由 Git LFS 托管）
├── projects/                  例题与生成物（含「水罐液位控制」）
├── samples/                   示例 ST（自检与插件 smoke test 用）
├── docs/                      截图与说明（v6…v12 各阶段）
├── START-HERE.md              完整开发/验收记录（长文）
└── 上手说明.md                 给第一次接触的人
```

> `dsh-plugin/engine/plc.exe` 与 `bin/plc.exe` 是同一份 122MB 文件，仓库里只存 `bin/` 那份，
> `setup.ps1` 会自动复制过去，避免同一个二进制入库两次。

---

## 6. 验收数据（可复现）

**趋势预警四条**

| 用例 | 期望 | 实测 |
|---|---|---|
| normal（正常升温 82℃） | 全程不红 | 0 红，判「启动暖机」绿 |
| failure（第 22 帧冷却失效） | 第 26 帧转红 | 第 26 帧红，第 28 帧 eta 8.6 min |
| slow（缓慢劣化） | 判 slow | ✔ |
| noise（传感器抖动） | 判 noise | ✔ |

**阈值自搜索**（deepseek-chat，从 naive 初版起跑；历史记录在 `out/tune_history.json`）

| 指标 | 起点 | 第 1 轮后 |
|---|---|---|
| 训练分（4 段） | 57.5 | **95**（保留） |
| 盲测分（8 段） | — | 68.8 |
| 人工基线 | 训练 95 / 盲测 87.5 | — |

第 1 轮模型自己把 `slope_hi 0.3→0.55`、`rise_confirm 2→3`、`ptp_noise 2.0→2.6`，训练分直接到 95；之后 6 轮提案均未提分或被剪枝，全部撤回。

**这组数字要这么读**：第 1 轮只是把训练分追平人工基线，盲测分（68.8）比人工基线（87.5）低。
在允许范围内随机抽 120 组阈值，有 50 组（41.7%）训练分能到 95，这 50 组的盲测分最低 68.8、中位 87.5 ——
说明这 4 段训练数据本身分不出阈值好坏，所以**保留条件现在看盲测分**（训练不降 + 盲测不降），
不再只看训练分严格提高。结论句模板不影响打分，以前按「必须严格提高」一定被撤回，现在只改模板也能保留。

---

## 7. 为什么不用装编译器 / GCC

| 环节 | 用的现成件 | 省掉了什么 |
|---|---|---|
| ST 解析校验 | RuSTy `bin\plc.exe`（工业级开源编译器，单文件） | `--check` 只做语义检查，不需要 LLVM/linker |
| 执行 | `plc.exe --ir` + `llvmlite` JIT | 绕开 `--shared`，不需要 cc/clang/ld |
| 变量读写 | 解析 IR 里的结构体布局 | 偏移自动算，含嵌套 FB 和 vtable |
| 扫描循环 | Python 的 `for cycle in range(N)` | PLC 语义 = 读输入 → 执行 → 写输出 → 推进定时器 |

一次仿真 = 一个子进程（MCJIT 的页复用会导致第二次读到脏内存，这条踩过）。

---

## 8. 治理层与安全边界

- **工具层**：`save_file` / `read_file` 只允许当前项目目录内的路径，越界直接拒绝并记审计；agent 拿不到 shell。
  `save_file` 只写候选版 `agent.st`，人点「接受」才替换 `main.st`（旧版留 `.bak`）。
  **接受有闸门**：最近一次 `acceptance.verdict ≠ pass` 时默认拒绝，强制接受要二次确认并写 `out/accept.jsonl`。
- **项目名白名单**：所有读写接口的项目 id 都过 `registry.project_dir()`（只允许字母/数字/下划线/中文，1–40 字符），
  `..`、`q1/`、盘符路径一律 400。例题保护读 `spec.json` 里的 `builtin`，删除和保存两个接口同一口径。
- **本地写接口**：控制台只监听 127.0.0.1，但本机其它网页也能发请求，所以 POST 要过三道：
  `Content-Type: application/json` + `Origin/Referer` 必须指向本服务 + 启动时随机生成的 `X-CSRF-Token`
  （令牌注入在页面里，跨站 JS 读不到）。
- **Host 白名单**（防 DNS rebinding）：所有路由（含 GET）只接受 `127.0.0.1` / `localhost` / `::1`。
  DNS rebinding 能把攻击者域名解析到 127.0.0.1，此时 `Origin` 与 `Host` 还相等 —— 光比相等拦不住，必须先校验 Host 本身。
- **`/api/run` 一次性 ticket**：`GET /api/run` 会触发 agent 运行（写历史、写候选版）。EventSource 不能自定义请求头，
  所以页面先 `POST /api/run/ticket`（走完三道写校验）拿 ticket，再用 ticket 开 EventSource。ticket 短 TTL（30s）、单次使用。
  **无 Origin 的同机 GET 不再放行** —— 旧实现允许，同机其它进程因此可以触发 agent。
- **密钥**：改了模型 `base_url` 的主机就必须填新 key，不允许把旧 key 带到新地址；非本机地址必须 https。
  `config/llm.json` 已在忽略清单里。
- **超时**：编译 / 校验 / 仿真子进程都有超时并杀掉子进程；仿真周期数限制 1–5000；agent 的 `tool_timeout` 真的生效。
- **审计**：每次工具调用写 `out/audit.jsonl`（工具名、参数、结果、时间）；每次接受候选版写 `out/accept.jsonl`（含强制标记与当时的 verdict）。
- **规格保存拒绝非法规则**：`registry.save_spec()` 先跑 `verdict.validate_spec_rules()`；
  `trigger` 缺 `all_of`/`any_of`、比较符不在允许集合、`expect.all_of` 为空、tag 不在 `points[]`（或 `state_var`）里、
  `hold_ms` 非整数或为负 —— 任一成立就 400 拒绝落盘。
- 刻意不支持 `write_plc` / `force_device` / `mouse_click` / `keyboard_input` —— 工控 agent 不许直接写设备，只生成候选、只做仿真验证

---

## 8.1 仿真语义：逻辑仿真，不是装置模型

链路是 `plc.exe --check` → `plc.exe --ir` → llvmlite JIT → 按扫描周期调 PROGRAM → 用脚本 `inputs` 写变量 → 读输出。

**它验证的是**：给定输入序列下，ST 程序的输出是否符合规则。
**它不验证**：液位是否随阀门真实上升、床层温度是否随反应热变化、皮带堵料是否由物理堆积产生。

没有装置模型时，联锁激励全靠测试作者「假装」现场信号。这在逻辑验收里合法，但产品文案不能写成「已验证装置安全」。

**时间基**：`spec.scan_ms` 默认 10。「持续 5s」→ 500 周期；「持续 10s」→ 1000 周期。
这不是 `time.time()` 墙钟 —— 机器负载、JIT 耗时不改变「逻辑上的 5 秒」。
验收包写明 `time_base: scan_cycle` 与 `wall_clock_note`。

**能声称**：离线 ST 编写助手；在声明的扫描周期时间基下对注入的输入序列做逻辑联锁验收；编译器版本与规格/代码哈希可追溯。
**不能声称**：已验证现场安全 / SIL / 联锁回路完整；可接 PLC / 可写设备；趋势预警已在真实测点上验证；「自我改进」使系统变强。

---

## 8.2 结构化规格：散文的规则不能当判据

`interlocks[].rule` 是给现场工程师读的句子。旧判定器用一条正则去「猜」句子，猜不到就 `continue` 跳过。
工业规格必须是：**给人的说明和给机器的判据分开存**。

```json
{
  "name": "安全门", "kind": "interlock",
  "human": "安全门打开时皮带必须停，红灯亮",
  "scope": {"type": "any"},
  "trigger": {"all_of": [{"tag": "SafetyDoor", "op": "=", "value": 0}], "hold_ms": 0},
  "expect": {"timing": "next_cycle",
             "all_of": [{"tag": "BeltRun", "op": "=", "value": 0},
                        {"tag": "LampRed", "op": "=", "value": 1}]},
  "action_hint": "关好安全门 → 按停止复位 → 重新启动",
  "severity": "safety"
}
```

- `scope.type`：`any` | `state_eq` | `state_range`
- `trigger` 支持 `all_of` / `any_of`（解决「氢氮比越限」的 OR）
- `hold_ms` 明确毫秒，与 `scan_ms` 的换算在判定器内完成
- `expect.timing`：`next_cycle` | `same_cycle` | `within_ms`
  - `same_cycle` 是**持续约束**：条件成立的每个周期期望都要成立（不是上升沿后查一次）
- 兼容期保留只读字段 `rule`（由结构化字段生成的中文渲染），但**判定只读结构化字段**

### 四个项目 · 19 条联锁（已全部结构化）

| 项目 | 联锁条数 | 结构化 | `tests` 条数 | 主闭环跑 tests |
|---|---|---|---|---|
| q1 | 4 | 4 | 4 | 是 |
| q2 | 4 | 4 | 4 | 是 |
| q3 | 6 | 6 | 7 | 是 |
| 水罐液位控制 | 5 | 5 | 7 | 是 |
| **合计** | **19** | **19** | **22** | **是** |

旧实现里静默跳过的 4 条已改写：

- **q2「气缸未复位」**（原文无 `→`）→ `scope.state_eq=0` + `all_of[CylDown=0, StartBtn=1]` + `expect BeltRun=0`
- **q3「置换未合格」**（原文无 `→`，且是持续约束）→ `timing: same_cycle`
- **q3「氢氮比越限」**（OR 插在比较与 `→` 之间）→ `any_of` 两个比较
- **水罐「LevelLow → 回 S0」**（「回 S0」不是 `变量=0/1`）→ `expect` 落到 `state=0`

**回归金样例**：`tests/test_verdict.py::test_four_formerly_skipped_rules_are_unparseable` 把 4 条原文散文喂给迁移器，必须返回 `None`（由调用方显式报 `unparseable`）。

### 激励与覆盖

对每条规则：至少一条 `tests[]` 用例让 `trigger` 在轨迹中成立（含 `hold_ms`）→ `expect` 与规则期望一致 → 定向变异后该用例必须 fail（`killed≥1`）→ **这些结果进入 agent 收尾，不是旁路按钮**。

`specgen.run_tests` 现在由 `runner` 在收尾强制调用，结果写进验收包，verdict 依赖它。
`/api/tests/run` 仍保留（控制台手动跑），但不再是唯一入口。

变异自检规则：`tried=0` → 未判定；`killed=0 且 tried>0` → 该用例 weak，整次默认未判定。

---

## 9. 已知限制（诚实声明）

- 支持的 ST 子集：`PROGRAM/FUNCTION/FUNCTION_BLOCK`、BOOL/INT/DINT/REAL/TIME、IF/CASE/FOR/WHILE、四则与位运算、`AT %IX/%QX` 绑定、自写 FB
- 不支持：数组、结构体、STRING、多 POU 调度、通讯 FB、真机 I/O
- 定时器时间基 = 扫描周期（10ms/周期），不是墙钟时间
- **没有装置模型**：过程量（液位、温度、压力）全靠测试作者注入，不验证物理过程
- 趋势预警的数据是**合成演示数据**（界面上有「演示数据」角标），不是现场采集；判定是固定公式
- 阈值自搜索只是阈值搜索：训练数据只有 4 段、分辨力不足（见第 6 节），不能证明大模型比随机调参更好
- **独立联锁/安全判定需要绑定项目点表**：控制台与 `--project <id>` / `PLC_LAB_PROJECT` 会绑定；
  不绑定的临时任务里 `simulate_st` 会明确回「独立判定未执行」，verdict = 未判定
- 录播（agent 超时后回放上一次历史）映射到结论模型的「未判定」，不进通过率分母
- **没有现场预警证据**：在满足「带时间戳的真实测点入库、事先冻结人工基线与盲测协议、盲测 ≥ 人工基线」三项之前，
  趋势页强制保留「演示」徽章，对外不写「自我改进」作为能力承诺
- 仅 Windows 验证过（PowerShell 5.1 + Python 3.12）

---

## 9.1 验收清单（可勾选）

用仓库四个项目。全部勾上，才允许把对外定位从「讲解台」写成「离线逻辑验收助手」。

### 判定口径
- [x] `points.interlock_events` 对无法解析规则返回明确条目，不再 `continue` 丢弃
- [x] 轨迹中未出现触发条件的规则记 `uncovered`
- [x] `tools.simulate_st` 在存在 `unparseable`/`uncovered` 时不返回「仿真通过」
- [x] `independent.ran` 不再作为 `runner` 中 `sim_ok` 的充分条件
- [x] 界面 / history / `/api/stats` 三态一致；未判定不进通过分子

### 四条曾静默跳过的规则
- [x] q2「气缸未复位」：结构化 + 至少一条激励用例 + 主闭环判定为 pass/fail/uncovered 之一，不得消失
- [x] q3「置换未合格」：同上（含持续约束语义 `same_cycle`）
- [x] q3「氢氮比越限」：`any_of` 两个比较 + 激励
- [x] 水罐「LevelLow → 回 S0」：期望落到 `state=0` + 激励

### 19 条全覆盖
- [x] q1 四条均有场景用例且进入收尾
- [x] q2 四条均有场景用例且进入收尾
- [x] q3 六条均有场景用例且进入收尾
- [x] 水罐五条均有场景用例（含回 S0）且进入收尾
- [x] 一次故意不注入联锁激励的运行，整次结论为 **未判定**，不是通过（`tools/check_undetermined.py` 四个项目全绿）

### 变异与验收包
- [x] 每条安全向用例变异 `killed≥1`，否则未判定
- [x] `acceptance.json` 含规格/代码/编译器哈希或指针标记、规则四态、场景与变异
- [x] 接受候选版前强制展示验收包；未判定默认不可静默接受

### CI 与编译器
- [x] 指针文件被识别；pure-python job 绿，日志含 skip 原因
- [x] Windows / `lfs:true` job 跑通真实校验/仿真
- [x] README / workflow 注释与行为一致

### 文案与边界
- [x] 产品说明写「离线逻辑仿真验收」，不写可接现场
- [x] 趋势页保留「演示」；不出现「自我改进」作为能力承诺
- [x] 无 `write_plc` 类工具
- [x] Host 白名单 + `/api/run` ticket

### 实测数字

```
pytest                    547 passed
ruff check .              All checks passed
tools/check_governance.py OK (11 entry points, 206 inventoried tools, 70 py files)
selftest.py               12/12 通过（编译器 sha256=26b8a0f8…）
test_bridge.py            8/8 通过
tools/check_cases.py      22 条用例全绿 · 变异 62/217 · 19 条联锁全覆盖
tools/check_undetermined.py  4 个项目全部 undetermined，工具文案无「仿真通过」
tools/e2e_check.py        12/12 通过（Host 白名单 / 三道写校验 / ticket 单次使用 / 接受闸门 / 审计）
tools/check_direction_extensibility.py  10/10（新增方向只加目录，未改内核）
tools/check_stage2.py     20/20（前端模块可取、路径越界被拒、产物读写）
tools/check_browser.mjs   42/42（无头浏览器实测：渲染器、面板、方向切换）
tools/check_stage3_isolation.py  8/8（阶段 3 期间内核改动数 = 0）
tests/test_golden_verdict_chain.py  25 项（判定链金样例）
tests/test_embedded_direction.py    37 项（需求四态 / 三态 / 输出解析 / 寄存器查询）
tests/test_embedded_samples.py      25 项（金样例结构完整性）
tests/test_embedded_renode.py       17 项（Renode 接入契约）
```

### Linux 引擎（内网服务器平台）

内网服务器是 Linux（TC 拍板）。用官方 `plc-linux-x86_64` 实测，
**结论与 Windows 逐项一致**：

| 项 | Windows | Linux |
|---|---|---|
| pytest | 通过 | 通过 |
| 22 条用例 | 全绿 | 全绿 |
| 变异 | 62/217（17/40、7/40、12/70、26/67） | 逐项相同 |
| 无激励 | 4 项目全未判定 | 4 项目全未判定 |
| selftest | 12/12 | 12/12 |

部署：`bash deploy/setup_linux.sh`（装依赖 + 拉编译器 + 验证判定链）。

**llvmlite 必须 ≥ 0.44**（LLVM 15+ 默认 opaque pointers）。0.42 与 RuSTy 1.0.8 的 IR
不兼容，报 `warning: ptr type is only supported in -opaque-pointers mode`，仿真会失败。

---

## 10. 环境

- Windows 10/11 + Python 3.10~3.12
- `pip install llvmlite openai rich pyyaml`（跑测试另需 `pytest`）
- `.env` 只给 Python 侧看；`proxy.py` 调 DSH 时会把 `DEEPSEEK_*` 从子进程环境里剔掉，否则 DSH 会拒绝启动（它只允许启动环境设置这些变量）
- 测试：`python -m pytest tests -q`（不需要 `plc.exe`）；`python test_bridge.py` 需要 `.venv` + 编译器

---

## 10.1 许可证

MIT，见 [LICENSE](LICENSE)。

---

## 11. 变更记录

| 日期 | 版本 | 内容 |
|---|---|---|
| 2026-11-27 | v1~v5 | 编译器闭环、CLI、MCP、DSH 插件、控制台雏形 |
| 2026-12-01 | v6~v9 | 点表核对、手操台、设备、项目注册表、spec 生成、安全加固 |
| 2026-12-03 | v10 | 路线 B 第一步：趋势预警（RSI + 斜率 + R²，三档判定） |
| 2026-12-03 | v11 | 路线 B 第二步：阈值自搜索（训练/盲测、剪枝、记忆表） |
| 2026-12-04 | v12 | 更名为「工业智能体初级」，封装打包并发布 |
| 2026-12-04 | v14 | 界面重做：顶栏只放身份与主操作、底部一条仪器带；靛紫渐变主色、胶囊按钮、卡片悬停与按压反馈、视图切换动画；砍掉标语与说明性标签；窄屏自适应；联锁编辑对所有项目开放 |
| 2026-12-04 | v13 | 按评审意见加固：项目名白名单、写接口令牌与来源校验、子进程超时、录播不计通过率、点表读失败显式报错、删除按钮与设备页路径修正、RSI 更名阈值自搜索、自检可失败、pytest + CI、许可证、去掉重复文件 |
| 2026-12-05 | v15 | **工业级改进方案落地**：结论三态与规则四态（`verdict.py`）贯通工具/收尾/统计/界面；19 条联锁全部结构化（4 条曾静默跳过）；22 条激励用例进主闭环 + 变异自检；验收包 `acceptance.json` 落盘；接受候选版闸门 + 强制审计；编译器 LFS 指针识别 + 双 CI job；Host 白名单 + `/api/run` 一次性 ticket；趋势页强制「演示」徽章；agent 提示词改为「只有 verdict=pass 才允许宣称完成」；`run_tests` 进收尾；水罐补 `Fault` 实现 |
| 2026-12-05 | v16 阶段 0 | **全仓只剩一处「通过」定义**：`decide_verdict(rules=[])` 空规则集返回 pass 的漏洞修掉（要求条数等于规格声明）；CI `pipefail`；验收包不接受调用方传入 + 接受时比对 `code_sha256`；`eval.py` 与 `dsh-plugin` 改为读统一判定；删 `specgen` 重复的 `scenario_ok`；`selftest` UTF-8 输出；判定链金样例 25 项 |
| 2026-12-05 | v16 阶段 1 | **多方向骨架**：`directions/` + `direction.yaml` 规范 + 加载器；PLC 提示词与验收器搬进 `directions/plc/`；嵌入式与化工占位（含化工责任边界）；无 `judge.py` 不得上架；方向不能自带前端代码；超时不再回放旧记录（录播删除）；状态按 `(session, task)` 隔离；前端方向切换 + 模型下拉 + 方向欢迎区 |
| 2026-12-05 | v16 阶段 2 | **通用外壳**：结果类型契约（10 种，SVG 服务端净化）+ 产物落盘；`app.js` 拆模块（core/state/renderers/panel/directions）；右侧结果预览区按类型渲染；左栏会话历史；工具面板不做（Agent 自己决定）；`/api/artifacts` `/api/artifact` `/api/runs` |
| 2026-12-06 | v16 阶段 3-A/B | **Linux 平台**：编译器路径按平台选（原写死 `bin/plc.exe`）；`deploy/setup_linux.sh` 一键部署；CI 新增 `linux-engine` job 真跑判定链。实测结论与 Windows 逐项一致（变异 62/217 完全相同） |
| 2026-12-06 | v16 阶段 3-C | **嵌入式方向包**：需求四态 + 三态验收器（PlatformIO/cpptchek/Renode/Unity）；修掉两个空真漏洞（零需求判通过、已抓到的失败被稀释成未判定）；`pio check` 补扫 `lib/`（原本只扫 `src/`，漏掉被测代码） |
| 2026-12-06 | v16 阶段 3-D | **嵌入式金样例**：gpio_blink / uart_echo / timer_irq（22 测试、6 需求全覆盖）+ 5 种破坏的负向验证全部被抓 |
| 2026-12-06 | v16 阶段 3-E | **Renode 接入**：真实 ARM 固件端到端（PlatformIO 编 ELF → Renode 加载 STM32F4 → 读外设寄存器）；67 个外设实例、外设名解析、缺模型判未判定 |
| 2026-12-21 | v17.2 | **安全加固与治理基线**：`policy.py` / `runtime.py` / `settings.py` / `retention.py` 闭环；代理 token 回环约束与插件 `PLC_LAB_SAVE_ROOT`；`requirements.lock` 哈希锁定与 `ruff` CI 门禁；`tools/check_governance.py` 入口/清单元数据/AST 红线校验 |
| 2026-12-22 | v17.3 | **目标路由与导出**：`(direction, target)` 自动路由外部 MCP、MCP 高危动作审批 UI、西门子 TIA `.scl` 导出器；实时探测本机 6 个 MCP 合并 206 条工具治理清单 |
| 2026-12-22 | v17.4 | **严谨复审全量收口（547 passed）**：SCL 导出闸门下沉至导出器并绑定落盘验收包+哈希；MCP 审批模型路径可达+运行时消费清单 `declared_effects`+中文危险词；`valid_target` fail-closed + `GK_ALLOW_LIVE=1` 覆盖通配方向；审计链跨进程锁+`BEGIN IMMEDIATE`+归档锚点+同事务审计+幂等归档；跨进程探针锁、移除僵尸 `keil_flash`、会话取消强绑定身份、Windows Job Object `CREATE_SUSPENDED`、HTTP MCP 连接对端 IP 校验、逐规则金样例快照（`acceptance_version: 3`） |
