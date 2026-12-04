/*
 * Standalone 2 Hz PULSE1 field-output test.
 *
 * P16.4 is driven as a normal push-pull GPIO. ISO6740 passes the logic state
 * without inversion. TPL7407 then acts as an inverting low-side switch:
 *
 *   MCU HIGH -> TPL7407 ON  -> PULSE1 is pulled LOW  -> load/LED ON
 *   MCU LOW  -> TPL7407 OFF -> external pull-up HIGH -> load/LED OFF
 *
 * Each state lasts 250 ms, so one complete ON/OFF period is 500 ms (2 Hz).
 * This diagnostic intentionally bypasses TCPWM, FreeRTOS, Modbus and W5500.
 */
#include "pulse1_2hz_test.h"

#include <stdint.h>
#include <stdio.h>
#include "cy_gpio.h"
#include "cy_syslib.h"
#include "cycfg_pins.h"

/* Select only the diagnostic pin. Normal gateway pin routing is unchanged. */
#if defined(GATEWAY_PULSE2_DC_TEST)
#define TEST_PORT PULSE_GEN_2_PORT
#define TEST_PIN PULSE_GEN_2_PIN
#define TEST_NAME "PULSE2"
#define TEST_PAD "P16.6"
#else
#define TEST_PORT PULSE_GEN_1_PORT
#define TEST_PIN PULSE_GEN_1_PIN
#define TEST_NAME "PULSE1"
#define TEST_PAD "P16.4"
#endif

#if defined(GATEWAY_PULSE1_DC_TEST)
/* Slow static levels for a DC multimeter, not a servo control waveform. */
#define PULSE1_HALF_PERIOD_MS (5000U)
#else
#define PULSE1_HALF_PERIOD_MS (250U)
#endif

bool pulse1_2hz_test_run(void)
{
    uint32_t cycle = 0U;

    /* Write the safe latch value before changing the pin to a strong output. */
    Cy_GPIO_Write(TEST_PORT, TEST_PIN, 0U);
    Cy_GPIO_SetHSIOM(TEST_PORT, TEST_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(TEST_PORT, TEST_PIN,
                         CY_GPIO_DM_STRONG_IN_OFF);

    printf("===============================================================\r\n");
#if defined(GATEWAY_PULSE1_DC_TEST)
    printf(TEST_NAME " DC meter test: each level held 5 seconds\r\n");
    printf("DISCONNECT servo SIGNAL; retain 4.7k pull-up to 5V.\r\n");
    printf("Black probe=GND_FIELD, red probe=" TEST_NAME ", meter=DC V.\r\n");
    printf("Terminal levels below are EXPECTED, not voltage measurements.\r\n");
#else
    printf("PULSE1 standalone GPIO test: 2 Hz, 50%% duty\r\n");
#endif
    printf(TEST_PAD " -> ISO6740 -> TPL7407 -> " TEST_NAME "\r\n");
    printf("Each state is %lu ms; TCPWM/RTOS/Modbus/W5500 disabled\r\n",
           (unsigned long)PULSE1_HALF_PERIOD_MS);
    printf("Expected: MCU HIGH = terminal LOW/load ON; "
           "MCU LOW = terminal pulled HIGH/load OFF\r\n");
    printf("An external load/pull-up supply and GND_FIELD are required\r\n");
    printf("===============================================================\r\n");

    for (;;) {
        Cy_GPIO_Write(TEST_PORT, TEST_PIN, 1U);
        printf("[" TEST_NAME "] cycle=%lu MCU=HIGH expected terminal=LOW (~0V)\r\n",
               (unsigned long)cycle);
        Cy_SysLib_Delay(PULSE1_HALF_PERIOD_MS);

        Cy_GPIO_Write(TEST_PORT, TEST_PIN, 0U);
        printf("[" TEST_NAME "] cycle=%lu MCU=LOW expected terminal=HIGH (pull-up rail)\r\n",
               (unsigned long)cycle);
        Cy_SysLib_Delay(PULSE1_HALF_PERIOD_MS);
        cycle++;
    }
}
