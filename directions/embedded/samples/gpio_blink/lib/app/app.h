#ifndef APP_H
#define APP_H
#include <stdint.h>

/* 闪灯周期：500ms。仿真时间基 1ms/tick，所以是 500 个 tick。 */
#define BLINK_TICKS 500u

/* 返回 LED 在 tick 时刻的目标状态（0/1）。
   实现只依赖 tick（幂等）—— 漏调一次也不会永久错位。
   不带 cur_state 参数：状态由 tick 唯一决定，多传一个参数只会
   引来「未使用参数」警告和「调用方以为状态由它维护」的误解。 */
int led_state_at(uint32_t tick);

#endif
