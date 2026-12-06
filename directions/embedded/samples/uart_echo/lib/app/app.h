#ifndef APP_H
#define APP_H
#include <stdint.h>
#include <stddef.h>

#define ECHO_BUF_MAX 64u
#define ECHO_TIMEOUT_TICKS 10u   /* 10ms 收不到完整帧就放弃，回一个错误码 */

/* 回显环形缓冲（纯逻辑，便于测试）。 */
typedef struct {
    uint8_t  buf[ECHO_BUF_MAX];
    uint32_t len;
    uint32_t timeout_left;   /* 距离超时的 tick 数，0 表示已超时 */
} echo_t;

void     echo_init(echo_t *e);
/* 写入一个字节。返回 1 成功，0 表示缓冲满（丢弃）。 */
int      echo_push(echo_t *e, uint8_t byte);
/* 每个 tick 调一次；返回 1 表示该发回缓冲内容了，0 表示继续等。 */
int      echo_tick(echo_t *e);
/* 取出待发回的数据；返回字节数，0 表示没有。 */
uint32_t echo_take(echo_t *e, uint8_t *out, uint32_t cap);
/* 超时了？返回 1 表示该报超时错误。 */
int      echo_timed_out(const echo_t *e);

#endif
