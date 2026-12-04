/* Board-level output policy: force all controlled outputs to the safe value. */
#ifndef BOARD_SAFE_STATE_H
#define BOARD_SAFE_STATE_H
#include <stdbool.h>
void board_safe_state_init(void);
void board_safe_state_apply(void);
void board_w5500_set_reset(bool asserted);
#endif
