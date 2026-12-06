#ifndef APP_H
#define APP_H
#include <stdint.h>

#define IRQ_PERIOD_TICKS 1u      /* TIM2 每 1ms 触发一次 */
#define IRQ_LED_TICKS    1000u   /* 计数到 1000 翻转 LED */

/* 中断计数器状态。 */
typedef struct {
    uint32_t irq_count;      /* 累计中断次数 */
    uint32_t ms_since_flip;  /* 距上次翻转的毫秒数 */
    int      led;
} irq_state_t;

void irq_init(irq_state_t *s);
/* 中断服务程序里调一次。返回 1 表示这次翻转了 LED。 */
int  irq_on_timer(irq_state_t *s);

#endif
