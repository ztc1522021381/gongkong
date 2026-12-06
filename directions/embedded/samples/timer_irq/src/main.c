#include "app.h"

int main(void)
{
    irq_state_t s;
    irq_init(&s);
    for (uint32_t i = 0u; i < 2000u; i++) irq_on_timer(&s);
    return s.led;
}
