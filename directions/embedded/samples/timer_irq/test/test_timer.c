#include <unity.h>
#include "app.h"

static irq_state_t s;
void setUp(void)    { irq_init(&s); }
void tearDown(void) {}

/* REQ-1：每次调用计数加一 */
void test_counts_every_irq(void)
{
    for (uint32_t i = 0u; i < 10u; i++) irq_on_timer(&s);
    TEST_ASSERT_EQUAL_UINT32(10u, s.irq_count);
}

/* REQ-1：1000 次以内不翻转 */
void test_no_flip_before_1000(void)
{
    for (uint32_t i = 0u; i < IRQ_LED_TICKS - 1u; i++) {
        TEST_ASSERT_EQUAL_INT(0, irq_on_timer(&s));
    }
    TEST_ASSERT_EQUAL_INT(0, s.led);
}

/* REQ-1：第 1000 次触发时翻转 */
void test_flips_at_1000(void)
{
    for (uint32_t i = 0u; i < IRQ_LED_TICKS - 1u; i++) irq_on_timer(&s);
    TEST_ASSERT_EQUAL_INT(1, irq_on_timer(&s));   /* 第 1000 次 */
    TEST_ASSERT_EQUAL_INT(1, s.led);
    TEST_ASSERT_EQUAL_UINT32(0u, s.ms_since_flip);
}

/* REQ-1：2000 次后回到初始状态 */
void test_returns_after_2000(void)
{
    for (uint32_t i = 0u; i < 2u * IRQ_LED_TICKS; i++) irq_on_timer(&s);
    TEST_ASSERT_EQUAL_INT(0, s.led);
    TEST_ASSERT_EQUAL_UINT32(2000u, s.irq_count);
}

/* REQ-2：翻转后计数清零，不漏拍 */
void test_no_missed_flip(void)
{
    /* 连续跑 3000 次：应该翻转 3 次（1000/2000/3000） */
    int flips = 0;
    for (uint32_t i = 0u; i < 3000u; i++) flips += irq_on_timer(&s);
    TEST_ASSERT_EQUAL_INT(3, flips);
}

/* REQ-2：翻转周期精确，不漂移 */
void test_flip_period_exact(void)
{
    uint32_t last = 0u;
    for (uint32_t i = 1u; i <= 3000u; i++) {
        if (irq_on_timer(&s)) {
            TEST_ASSERT_EQUAL_UINT32(IRQ_LED_TICKS, i - last);
            last = i;
        }
    }
}

/* 空指针不崩 */
void test_null_safe(void)
{
    irq_init(0);
    TEST_ASSERT_EQUAL_INT(0, irq_on_timer(0));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_counts_every_irq);
    RUN_TEST(test_no_flip_before_1000);
    RUN_TEST(test_flips_at_1000);
    RUN_TEST(test_returns_after_2000);
    RUN_TEST(test_no_missed_flip);
    RUN_TEST(test_flip_period_exact);
    RUN_TEST(test_null_safe);
    return UNITY_END();
}
