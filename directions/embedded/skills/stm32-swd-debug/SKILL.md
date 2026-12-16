---
name: stm32-swd-debug
description: 通过挂载的开源 MCP（pyocd-debug-mcp / embedded-debugger-mcp / openocd-mcp / jlink-mcp）对真机 STM32 进行在线断点、寄存器与 HardFault 诊断。
---

# STM32 真机 SWD/JTAG 在线诊断 SOP

当已挂载 `mcp__*` 硬件调试工具时，按以下顺序定位真机故障：

1. **确认连接与目标状态**：先列探针 / 连目标（`halt` 或读状态），确认芯片型号与 PC/SP/LR。
2. **HardFault / 卡死排查四步法**：
   - 读取 Cortex-M 异常状态寄存器：`CFSR`、`HFSR`、`MMFAR`、`BFAR`、`AFSR`（或直接调用 MCP 自带的 `diagnose_fault` / `analyze_fault`）。
   - 若为 `IMPRECISERR` 异步总线错误，检查堆栈压栈现场的返回地址（`LR` / stacked `PC`）并结合 `.elf`/`.axf` 符号回溯函数行号。
   - 排查 `MSP` / `PSP` 是否越界（栈溢出）或外设时钟（`RCC->AHB1ENR` / `APB1ENR`）未使能导致访问总线异常。
3. **外设与通信问题**：
   - 用 SVD 外设名读取关键控制/状态寄存器（如 `USART1.SR/CR1`、`TIM2.CR1/CNT/SR`、`DMA1_Stream*`），对比时钟使能与引脚复用 `GPIOx.MODER/AFR`。
   - 有 SEGGER RTT 或 UART 日志工具时，优先抓取实时运行日志，再用全局变量采样或数据观察点（watchpoint）复核时序。
4. **安全与结论规范**：
   - 严禁在未确认外部强电/功率负载安全的情况下随意修改写外设寄存器或盲目全片擦除。
   - 报告结论时区分“真机实测观测值”和“代码静态推断”，没有连上真机时明确标注未执行真机验证。
