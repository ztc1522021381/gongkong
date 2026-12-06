#include "app.h"

void irq_init(irq_state_t *s)
{
    if (!s) return;
    s->irq_count = 0u;
    s->ms_since_flip = 0u;
    s->led = 0;
}

int irq_on_timer(irq_state_t *s)
{
    if (!s) return 0;
    s->irq_count++;
    s->ms_since_flip++;
    if (s->ms_since_flip >= IRQ_LED_TICKS) {
        s->ms_since_flip = 0u;          /* 先清零再翻转，避免漏一次 */
        s->led = s->led ? 0 : 1;
        return 1;
    }
    return 0;
}
