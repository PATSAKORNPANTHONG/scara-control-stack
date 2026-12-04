/* Isolated PULSE1/TCPWM SG90 commissioning application. */
#ifndef SG90_SERIAL_TEST_H
#define SG90_SERIAL_TEST_H

#include <stdbool.h>

/* This function does not return during a successful test. */
bool sg90_serial_test_run(void);

#endif /* SG90_SERIAL_TEST_H */
