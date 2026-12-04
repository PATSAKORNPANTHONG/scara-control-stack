/* Interactive debug-UART -> PSoC RS-485 -> MKS SERVO42D test. */
#ifndef MKS_SERIAL_INJECT_TEST_H
#define MKS_SERIAL_INJECT_TEST_H

#include <stdbool.h>
#include <stdint.h>

bool mks_serial_inject_test_init(void);
void mks_serial_inject_test_poll(uint32_t now_ms);

#endif /* MKS_SERIAL_INJECT_TEST_H */
