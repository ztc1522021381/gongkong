#include "app.h"

int main(void)
{
    /* 跑到 2000 tick（4 个周期）结束，返回最后一个状态。 */
    return led_state_at(1999u);
}
