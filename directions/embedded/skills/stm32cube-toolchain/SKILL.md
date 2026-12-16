---
name: stm32cube-toolchain
description: 对接 STM32CubeMX (.ioc)、STM32CubeIDE headless 编译与 STM32_Programmer_CLI 烧录及芯片探测。
---

# STM32Cube 工具链自动化工作流

1. **工程识别**：通过 `stm32_scan_project` 确认工程里存在 `.ioc`（CubeMX）、`.cproject`（CubeIDE）或 `CMakeLists.txt`。
2. **CubeMX 代码生成（.ioc → HAL/LL）**：
   - 优先保留用户代码区 `/* USER CODE BEGIN ... */` 与 `/* USER CODE END ... */`，仅在 USER CODE 区块内编辑业务逻辑。
   - 若修改了 `.ioc` 或需重新生成外设初始化代码，调用 `cube_cli(action="cubemx_gen", path="<proj>.ioc")`。
3. **CubeIDE 编译与 CubeProgrammer 探测**：
   - 芯片连线探测：优先用只读的 `cube_cli(action="probe_info")` 或挂载的 `mcp__stm32cubeide*` 工具查看 ST-Link 序列号、目标芯片 ID、Flash 大小。
   - 编译：`cube_cli(action="cubeide_build", path="<project_dir>")`（或调用挂载的 CubeIDE MCP 编译工具）。
   - 烧录：仅在 `allow_flash=true` 时调用 `cube_cli(action="cubeprog_flash", path="<firmware.elf|hex>")`。
