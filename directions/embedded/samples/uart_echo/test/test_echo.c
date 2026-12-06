#include <unity.h>
#include "app.h"
#include <string.h>

static echo_t e;
void setUp(void)    { echo_init(&e); }
void tearDown(void) {}

/* REQ-1：收到的字节原样发回，顺序不变 */
void test_echoes_bytes_in_order(void)
{
    echo_push(&e, 'A');
    echo_push(&e, 'B');
    echo_push(&e, 'C');
    TEST_ASSERT_EQUAL_INT(1, echo_tick(&e));
    uint8_t out[8] = {0};
    uint32_t n = echo_take(&e, out, 8u);
    TEST_ASSERT_EQUAL_UINT32(3u, n);
    TEST_ASSERT_EQUAL_UINT8('A', out[0]);
    TEST_ASSERT_EQUAL_UINT8('B', out[1]);
    TEST_ASSERT_EQUAL_UINT8('C', out[2]);
    TEST_ASSERT_EQUAL_UINT32(0u, e.len);
}

/* REQ-1：空缓冲不发送 */
void test_empty_buffer_sends_nothing(void)
{
    TEST_ASSERT_EQUAL_INT(0, echo_tick(&e));
    uint8_t out[4];
    TEST_ASSERT_EQUAL_UINT32(0u, echo_take(&e, out, 4u));
}

/* REQ-2：缓冲满时丢弃，不越界写 */
void test_buffer_full_drops_extra(void)
{
    for (uint32_t i = 0u; i < ECHO_BUF_MAX; i++) {
        TEST_ASSERT_EQUAL_INT(1, echo_push(&e, (uint8_t)i));
    }
    TEST_ASSERT_EQUAL_INT(0, echo_push(&e, 0xFF));   /* 第 65 个必须被拒 */
    TEST_ASSERT_EQUAL_UINT32(ECHO_BUF_MAX, e.len);
}

/* REQ-2：取数据时不超过调用方给的容量 */
void test_take_respects_capacity(void)
{
    for (uint32_t i = 0u; i < 10u; i++) echo_push(&e, (uint8_t)i);
    uint8_t out[4];
    uint32_t n = echo_take(&e, out, 4u);
    TEST_ASSERT_EQUAL_UINT32(4u, n);
    TEST_ASSERT_EQUAL_UINT32(6u, e.len);   /* 剩下 6 个还在 */
    /* 剩下的顺序不乱 */
    uint8_t rest[8];
    uint32_t m = echo_take(&e, rest, 8u);
    TEST_ASSERT_EQUAL_UINT32(6u, m);
    TEST_ASSERT_EQUAL_UINT8(4, rest[0]);
    TEST_ASSERT_EQUAL_UINT8(9, rest[5]);
}

/* REQ-3：收到数据会重置超时计数 */
void test_push_resets_timeout(void)
{
    for (uint32_t i = 0u; i < ECHO_TIMEOUT_TICKS; i++) echo_tick(&e);
    TEST_ASSERT_EQUAL_UINT32(0u, e.timeout_left);
    echo_push(&e, 'X');
    TEST_ASSERT_EQUAL_UINT32(ECHO_TIMEOUT_TICKS, e.timeout_left);
}

/* REQ-3：超时后报超时错误 */
void test_timeout_reported(void)
{
    for (uint32_t i = 0u; i < ECHO_TIMEOUT_TICKS; i++) echo_tick(&e);
    TEST_ASSERT_EQUAL_INT(1, echo_timed_out(&e));
}

/* REQ-3：还有数据时不算超时 */
void test_not_timed_out_with_data(void)
{
    echo_push(&e, 'Z');
    for (uint32_t i = 0u; i < ECHO_TIMEOUT_TICKS; i++) echo_tick(&e);
    TEST_ASSERT_EQUAL_INT(0, echo_timed_out(&e));
}

/* 空指针不崩 */
void test_null_safe(void)
{
    echo_init(0);
    TEST_ASSERT_EQUAL_INT(0, echo_push(0, 1));
    TEST_ASSERT_EQUAL_INT(0, echo_tick(0));
    TEST_ASSERT_EQUAL_UINT32(0u, echo_take(0, 0, 0u));
    TEST_ASSERT_EQUAL_INT(0, echo_timed_out(0));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_echoes_bytes_in_order);
    RUN_TEST(test_empty_buffer_sends_nothing);
    RUN_TEST(test_buffer_full_drops_extra);
    RUN_TEST(test_take_respects_capacity);
    RUN_TEST(test_push_resets_timeout);
    RUN_TEST(test_timeout_reported);
    RUN_TEST(test_not_timed_out_with_data);
    RUN_TEST(test_null_safe);
    return UNITY_END();
}
