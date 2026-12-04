/* Isolated INA226 CH1 serial diagnostic application. */
#ifndef INA226_SERIAL_TEST_H
#define INA226_SERIAL_TEST_H

#include <stdbool.h>
#include <stdint.h>

bool ina226_serial_test_init(void);
void ina226_serial_test_poll(uint32_t now_ms);

#endif
