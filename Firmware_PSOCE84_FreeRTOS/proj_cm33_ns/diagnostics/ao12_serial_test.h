/* Isolated MCP4728 AO1/AO2 serial diagnostic application. */
#ifndef AO12_SERIAL_TEST_H
#define AO12_SERIAL_TEST_H

#include <stdbool.h>
#include <stdint.h>

bool ao12_serial_test_init(void);
void ao12_serial_test_poll(uint32_t now_ms);

#endif /* AO12_SERIAL_TEST_H */
