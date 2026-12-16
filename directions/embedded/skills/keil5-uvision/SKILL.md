---
name: keil5-uvision
description: 操控桌面 Keil MDK / µVision (UV4.exe) 编译、解析 ARMCC/ARMCLANG 报错与内存占用、以及通过允许白名单烧录 STM32 工程。
---

# Keil5 / µVision 工程调试工作流

1. **先探测本机与工程**：调用 `stm32_toolchain_status` 确认 `keil_uv4`（`UV4.exe`）与外部授权目录已就绪；调用 `stm32_scan_project` 定位 `.uvprojx` 与源码目录。
2. **定位再读源码**：用 `stm32_read_ext_file` 分段阅读需要修改的 `.c` / `.h` / `.sct` 文件，禁止盲改未知上下文。
3. **无头编译与结构化排查**：
   - 调用 `keil_build(uvprojx_path, rebuild=false)` 触发 `UV4.exe -b -j0 -o build.log`（或 `rebuild=true` 全编）。
   - 解析返回的 `errors` / `warnings`（包含文件、行号、错误码）与 `Program Size: Code=... RO-data=... RW-data=... ZI-data=...` Flash/RAM 占用，循环修复直到 0 Error。
4. **烧录与联调**：
   - 仅当配置开启 `allow_flash` 且编译通过后，才可调用 `keil_flash` 或 `cube_cli(action="cubeprog_flash")` 下载目标程序。
   - 下载完成后转入硬件调试 MCP 工具（`mcp__pyocd*` / `mcp__embedded*` / `mcp__openocd*`）复位运行并读取变量/异常寄存器。
5. **诚实汇报**：若本机未安装 Keil5、工程不在授权目录、或未开启烧录权限，必须如实说明原因，不得假装已编译或已烧录。
