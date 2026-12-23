# Third-Party Notices

以下为本仓库直接引用或随 CI/部署使用的主要第三方组件及许可证说明（仅供参考，对外分发前请由法务/合规负责人复核）。

| 组件 | 用途 | 许可证 | 说明 |
|---|---|---|---|
| **RuSTy (`plc` / `plc.exe`)** | IEC 61131-3 ST 编译器与 LLVM IR 生成 | **LGPL / GPL**（请以对应发行版 LICENSE 为准） | 来源：`https://github.com/PLC-lang/rusty`（v1.0.8）。目前仅作为独立外部子进程在内部使用；如未来向公司外部打包分发，须重新评估 LGPL/GPL 合规义务。 |
| `llvmlite` | 在受控子进程中加载并执行 LLVM IR 进行逻辑仿真 | BSD-2-Clause | 运行依赖（见 `requirements.txt` / `requirements.lock`） |
| `openai` | OpenAI 兼容 LLM 流式 API 客户端 | Apache-2.0 | 运行依赖（见 `requirements.txt` / `requirements.lock`） |
| `pytest` / `ruff` | 开发期测试、静态检查与格式化 | MIT | 开发依赖（见 `requirements-dev.txt`） |

完整 Python 依赖清单及哈希见 [requirements.lock](requirements.lock)；CI 每次运行同时生成 CycloneDX SBOM 产物。
