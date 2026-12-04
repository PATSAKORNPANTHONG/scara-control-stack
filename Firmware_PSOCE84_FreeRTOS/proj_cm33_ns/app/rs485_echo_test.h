/* Dedicated non-blocking RS-485 packet echo test. */
#ifndef RS485_ECHO_TEST_H
#define RS485_ECHO_TEST_H

#include <stdbool.h>
#include <stdint.h>

bool rs485_echo_test_init(void);
void rs485_echo_test_poll(uint32_t now_ms);

#endif /* RS485_ECHO_TEST_H */
