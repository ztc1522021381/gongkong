#include <unity.h>
#include "app.h"

void setUp(void) {}
void tearDown(void) {}

/* REQ-1：第一个周期（0..499）不亮 */
void test_first_period_low(void)
{
    TEST_ASSERT_EQUAL_INT(0, led_state_at(0u));
    TEST_ASSERT_EQUAL_INT(0, led_state_at(BLINK_TICKS - 1u));
}

/* REQ-1：第二个周期（500..999）翻转 */
void test_second_period_high(void)
{
    TEST_ASSERT_EQUAL_INT(1, led_state_at(BLINK_TICKS));
    TEST_ASSERT_EQUAL_INT(1, led_state_at(2u * BLINK_TICKS - 1u));
}

/* REQ-1：周期内稳定（不能每 tick 都翻） */
void test_stable_within_period(void)
{
    for (uint32_t t = 1; t < BLINK_TICKS - 1u; t++) {
        TEST_ASSERT_EQUAL_INT(0, led_state_at(t));
    }
}

/* REQ-1：四个周期（2000 tick）后回到初始状态
   实测（gcc 验证）：
     tick 1999 → (1999/500)%2 = 3%2 = 1   第 4 个周期（1500..1999）
     tick 2000 → (2000/500)%2 = 4%2 = 0   第 5 个周期（2000..2499）← 回到初始
     tick 2500 → (2500/500)%2 = 5%2 = 1   第 6 个周期（2500..2999）*/
void test_returns_to_initial_after_4_periods(void)
{
    TEST_ASSERT_EQUAL_INT(1, led_state_at(4u * BLINK_TICKS - 1u));
    TEST_ASSERT_EQUAL_INT(0, led_state_at(4u * BLINK_TICKS));
    TEST_ASSERT_EQUAL_INT(1, led_state_at(5u * BLINK_TICKS));
}

/* REQ-1：翻转边界精确（第 499 tick 还不翻，第 500 tick 翻） */
void test_flip_boundary_exact(void)
{
    TEST_ASSERT_EQUAL_INT(0, led_state_at(BLINK_TICKS - 1u));
    TEST_ASSERT_EQUAL_INT(1, led_state_at(BLINK_TICKS));
}

/* REQ-1：幂等 —— 同一 tick 重复查询结果一致（漏调不会永久错位） */
void test_idempotent(void)
{
    for (uint32_t t = 0; t < 3u * BLINK_TICKS; t += 37u) {
        TEST_ASSERT_EQUAL_INT(led_state_at(t), led_state_at(t));
    }
}

/* REQ-1：状态只由 tick 决定 —— 任意起点都能算出正确状态 */
void test_state_only_depends_on_tick(void)
{
    /* 跳着查也得对：说明不是靠累加器 */
    TEST_ASSERT_EQUAL_INT(1, led_state_at(777u));
    TEST_ASSERT_EQUAL_INT(0, led_state_at(1234u));
    TEST_ASSERT_EQUAL_INT(1, led_state_at(1500u));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_first_period_low);
    RUN_TEST(test_second_period_high);
    RUN_TEST(test_stable_within_period);
    RUN_TEST(test_returns_to_initial_after_4_periods);
    RUN_TEST(test_flip_boundary_exact);
    RUN_TEST(test_idempotent);
    RUN_TEST(test_state_only_depends_on_tick);
    return UNITY_END();
}
