# 工业智能体初级（Industrial Agent Junior）

一个能自己写 ST、自己编译、自己逐周期仿真、自己改到通过，并且能自己改进「早期热故障识别规则」的 IEC 61131-3 智能体，附一套可视化控制台。

原名「PLC 讲解台」，2026-12 更名为「工业智能体初级」，内部代号仍是 `plc-lab`。

---

## 1. 它到底做了什么

```
用户需求 / 题面
   │
   ▼
LLM（DeepSeek，经本地代理） ──► 决定调哪个工具
   │
   ├─ validate_st   → plc.exe --check          语法/类型/行号
   ├─ simulate_st   → plc.exe --ir → llvmlite  JIT 执行 + 扫描周期 + trace
   ├─ explain_error → plc.exe explain          错误码知识库
   ├─ lookup_docs   → 内置速查表               TON/CTU 模板
   ├─ save_file / read_file                    工作区文件（只允许 projects/）
   │
   ▼
失败 → 读 trace → 改代码 → 再跑 …… 直到 simulate 无违约
```

核心不是「生成代码」，是「闭环收敛」。没有仿真和断言，agent 只能猜；有了 trace，它一次就能看出「T1.Q 晚了 10 个周期」这种问题。

除了写码，还有两条独立能力：

- **趋势预警**：对温度/电流等测点做 RSI（相对强弱指标）+ 线性斜率 + R² 三判据，提前给出「还有几分钟到限值」，而不是等越限才报警。
- **阈值自搜索**：模型不动，让它反复改「识别 harness」——7 个阈值 + 7 条结论句模板。保留条件是**训练分不下降且盲测分不下降**（盲测分不反馈给模型），全过程留痕。这是带约束的阈值搜索，不是「系统把自己变强」。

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
| 总览 | 通过率、运行次数、平均轮次/耗时、最近运行记录、耗时趋势 |
| 点表 | ST 里的 `VAR` 与点表逐条核对，15/15 一致 |
| 步序 | 从 ST 静态抽取的步序、动作、跳转条件 |
| 故障 | 故障注入记录、台账留档 |
| 代码 | 真实 trace 波形、逐周期回放、手操台注入输入 |
| 设备 | `projects/<项目名>/spec.json` 里 `devices[]` 驱动的设备关系图 |
| 趋势预警 | 4 段演示数据 + 8 段盲测数据播放，左阈值/右 RSI 对照条，三段式结论 |
| 阈值自搜索 | 训练分/盲测分双曲线、阈值基线 vs 当前、搜索记忆表、一键起跑 |

---

## 3.1 从 GitHub 克隆要注意

`bin/plc.exe`（122MB，RuSTy 编译器）走 **Git LFS**。直接 `git clone` 前先装 LFS：

```bash
git lfs install          # 只需一次
git clone https://github.com/ztc1522021381/gongkong.git
```

没装 LFS 的话，拿到的是 134 字节的指针文件，界面能开但编译/仿真全失败 —— 这时补一句 `git lfs pull` 即可。
如果你拿的是本地 ZIP 包（`工业智能体初级-v12.zip`），文件是完整的，跳过这一步。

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
├── webapp/                    server.py 路由与 SSE · api.py 接口 · runner.py agent 运行 · security.py 写接口校验 · history.py 统计
├── web/                       index.html + app.js（原生 JS，无构建）
├── agent.py                   loop（无花招）
├── llm.py                     OpenAI 兼容适配层
├── tools.py                   6 个工具 + 治理层
├── run_plc.py                 校验 → IR → JIT → 扫描周期 → 断言（子进程全部带超时）
├── layout.py                  LLVM IR 结构体布局解析（含嵌套 FB/vtable）
├── trend.py                   趋势预警（RSI/斜率/R²/判定/参数扫描）
├── threshold_search.py        阈值自搜索（提案→剪枝→训练+盲测评测→记忆）
├── registry.py / specgen.py / points.py / replay.py   项目注册表、spec 生成、点表、回放
├── proxy.py                   OpenAI 兼容代理（--dsh / --mock / 直连）
├── mcp_server.py              MCP stdio 服务器（零依赖）
├── selftest.py                离线自检（CLI 与控制台共用）
├── tests/                     pytest：不依赖 plc.exe 的纯 Python 测试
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
- **项目名白名单**：所有读写接口的项目 id 都过 `registry.project_dir()`（只允许字母/数字/下划线/中文，1–40 字符），
  `..`、`q1/`、盘符路径一律 400。例题保护读 `spec.json` 里的 `builtin`，删除和保存两个接口同一口径。
- **本地写接口**：控制台只监听 127.0.0.1，但本机其它网页也能发请求，所以 POST 要过三道：
  `Content-Type: application/json` + `Origin/Referer` 必须指向本服务 + 启动时随机生成的 `X-CSRF-Token`
  （令牌注入在页面里，跨站 JS 读不到）。`/api/run` 会触发 agent 运行，同样校验来源。
- **密钥**：改了模型 `base_url` 的主机就必须填新 key，不允许把旧 key 带到新地址；非本机地址必须 https。
  `config/llm.json` 已在忽略清单里。
- **超时**：编译 / 校验 / 仿真子进程都有超时并杀掉子进程；仿真周期数限制 1–5000；agent 的 `tool_timeout` 真的生效。
- **审计**：每次工具调用写 `out/audit.jsonl`（工具名、参数、结果、时间）。
- 刻意不支持 `write_plc` / `force_device` / `mouse_click` / `keyboard_input` —— 工控 agent 不许直接写设备，只生成候选、只做仿真验证

---

## 9. 已知限制（诚实声明）

- 支持的 ST 子集：`PROGRAM/FUNCTION/FUNCTION_BLOCK`、BOOL/INT/DINT/REAL/TIME、IF/CASE/FOR/WHILE、四则与位运算、`AT %IX/%QX` 绑定、自写 FB
- 不支持：数组、结构体、STRING、多 POU 调度、通讯 FB、真机 I/O
- 定时器时间基 = 扫描周期（10ms/周期），不是墙钟时间
- 趋势预警的数据是**合成演示数据**（界面上有「演示数据」角标），不是现场采集；判定是固定公式
- 阈值自搜索只是阈值搜索：训练数据只有 4 段、分辨力不足（见第 6 节），不能证明大模型比随机调参更好
- **独立联锁/安全判定需要绑定项目点表**：控制台与 `--project <id>` / `PLC_LAB_PROJECT` 会绑定；
  不绑定的临时任务里 `simulate_st` 会明确回「独立判定未执行」，不算独立验证通过
- 录播（agent 超时后回放上一次历史）不算通过，也不进通过率分母
- 仅 Windows 验证过（PowerShell 5.1 + Python 3.12）；CI 里的测试只覆盖不依赖 `plc.exe` 的纯 Python 部分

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
