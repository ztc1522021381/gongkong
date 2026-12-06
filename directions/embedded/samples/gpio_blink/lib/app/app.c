#include "app.h"

int led_state_at(uint32_t tick)
{
    /* 语义：tick 是「已经过去的毫秒数」，LED 的目标状态 = (tick / 周期) % 2。
         tick 0..499     → 0（第一个周期）
         tick 500..999   → 1（第二个周期，翻转）
         tick 1000..1499 → 0（第三个周期，翻回来）

       用 tick / 周期 而不是累加计数器：累加器在 uint32 溢出时会错，
       且每次调用都必须配对状态（漏一次就永久错位）。 */
    return (int)((tick / BLINK_TICKS) % 2u);
}
