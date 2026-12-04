/*
 * Hardware-watchdog ownership interface.
 *
 * Only the top-level application scheduler may call
 * board_watchdog_kick_from_scheduler(). Drivers and protocol handlers must
 * never refresh the watchdog: a blocked scheduler must reset the MCU.
 */
#ifndef BOARD_WATCHDOG_H
#define BOARD_WATCHDOG_H

#include <stdbool.h>
#include <stdint.h>

bool board_watchdog_init(void);
void board_watchdog_kick_from_scheduler(void);
bool board_watchdog_is_running(void);
uint32_t board_watchdog_clock_hz(void);
uint32_t board_watchdog_timeout_ms(void);
uint32_t board_watchdog_last_reset_reason(void);
#endif
