#include "app.h"
#include <string.h>

void echo_init(echo_t *e)
{
    if (!e) return;
    e->len = 0u;
    e->timeout_left = ECHO_TIMEOUT_TICKS;
}

int echo_push(echo_t *e, uint8_t byte)
{
    if (!e) return 0;
    if (e->len >= ECHO_BUF_MAX) return 0;   /* 缓冲满，丢弃（不越界写） */
    e->buf[e->len++] = byte;
    e->timeout_left = ECHO_TIMEOUT_TICKS;   /* 收到数据就重置超时 */
    return 1;
}

int echo_tick(echo_t *e)
{
    if (!e) return 0;
    if (e->timeout_left > 0u) e->timeout_left--;
    if (e->len > 0u) return 1;              /* 有数据就发 */
    return 0;
}

uint32_t echo_take(echo_t *e, uint8_t *out, uint32_t cap)
{
    if (!e || !out || cap == 0u) return 0u;
    uint32_t n = e->len < cap ? e->len : cap;
    for (uint32_t i = 0u; i < n; i++) out[i] = e->buf[i];
    /* 剩余的往前挪 */
    for (uint32_t i = n; i < e->len; i++) e->buf[i - n] = e->buf[i];
    e->len -= n;
    if (e->len == 0u) e->timeout_left = ECHO_TIMEOUT_TICKS;
    return n;
}

int echo_timed_out(const echo_t *e)
{
    if (!e) return 0;
    return (e->len == 0u && e->timeout_left == 0u) ? 1 : 0;
}
