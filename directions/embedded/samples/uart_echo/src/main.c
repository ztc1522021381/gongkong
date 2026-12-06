#include "app.h"

int main(void)
{
    echo_t e;
    echo_init(&e);
    echo_push(&e, 'O');
    echo_push(&e, 'K');
    uint8_t out[ECHO_BUF_MAX];
    while (echo_tick(&e)) {
        uint32_t n = echo_take(&e, out, ECHO_BUF_MAX);
        if (n == 0u) break;
    }
    return echo_timed_out(&e) ? 1 : 0;
}
