/*
 * Standalone SG90 test on PULSE1.
 *
 * No CODESYS, Modbus, W5500, I2C or FreeRTOS task is involved. TCPWM creates
 * a continuous 50 Hz waveform while the CPU waits between positions. The
 * MCU waveform is inverted deliberately because ISO6740 + TPL7407 produces
 * an additional inversion at the open-collector field terminal.
 */
#include "sg90_serial_test.h"

#include <stdint.h>
#include <stdio.h>
#include "cy_syslib.h"
#include "gateway_pulse_output.h"

#define SG90_POSITION_HOLD_MS (300U)
#define SG90_MIN_ANGLE_DEG    (0U)
#define SG90_MAX_ANGLE_DEG    (180U)
#define SG90_STEP_DEG         (10U)
#define SG90_MIN_PULSE_US     (1000U)
#define SG90_MAX_PULSE_US     (2000U)

/* Linear starting calibration for a nominal 0--180 degree SG90. Individual
 * servos may require narrower endpoints or a shifted center. */
static uint16_t angle_to_pulse_us(uint16_t angle_deg)
{
    return (uint16_t)(SG90_MIN_PULSE_US +
        (((uint32_t)(SG90_MAX_PULSE_US - SG90_MIN_PULSE_US) * angle_deg) /
         SG90_MAX_ANGLE_DEG));
}

bool sg90_serial_test_run(void)
{
    uint16_t angle_deg = SG90_MIN_ANGLE_DEG;
    int16_t direction = 1;
    uint32_t sweep = 0U;

    printf("===============================================================\r\n");
    printf("SG90 standalone TCPWM test: PULSE1, 50 Hz\r\n");
    printf("Sequence: 0 -> 180 -> 0 degrees, step=%u degrees, "
           "pulse=%u..%u us, hold=%lu ms\r\n",
           (unsigned int)SG90_STEP_DEG,
           (unsigned int)SG90_MIN_PULSE_US,
           (unsigned int)SG90_MAX_PULSE_US,
           (unsigned long)SG90_POSITION_HOLD_MS);
    printf("CODESYS, Modbus, W5500, I2C and gateway tasks are disabled\r\n");
    printf("Field wiring: 5V--4.7k--PULSE1; servo signal=PULSE1; common GND\r\n");
    printf("Never connect the SG90 signal pull-up to 24 V\r\n");
    printf("===============================================================\r\n");

    if (!gateway_pulse_output_init()) {
        printf("[SG90] FAIL: TCPWM/PULSE initialization failed\r\n");
        gateway_pulse_output_apply_safe();
        return false;
    }

    printf("[SG90] PULSE1 TCPWM clock=%lu Hz\r\n",
           (unsigned long)gateway_pulse_output_clock_hz(0U));

    for (;;) {
        const uint16_t pulse_width_us = angle_to_pulse_us(angle_deg);

        if (!gateway_pulse_output_start_servo_test(pulse_width_us)) {
            printf("[SG90] FAIL: angle=%u width=%u us rejected; output stopped\r\n",
                   (unsigned int)angle_deg, (unsigned int)pulse_width_us);
            gateway_pulse_output_stop_servo_test();
            return false;
        }

        printf("[SG90] sweep=%lu angle=%u deg width=%u us actual=%lu Hz\r\n",
               (unsigned long)sweep, (unsigned int)angle_deg,
               (unsigned int)pulse_width_us,
               (unsigned long)
                   gateway_pulse_output_actual_frequency_hz(0U));

        /* This delay pauses only the CPU. TCPWM continues producing the
         * complete 50 Hz servo waveform autonomously in hardware. */
        Cy_SysLib_Delay(SG90_POSITION_HOLD_MS);

        if (direction > 0) {
            if (angle_deg >= SG90_MAX_ANGLE_DEG) {
                direction = -1;
                angle_deg = SG90_MAX_ANGLE_DEG - SG90_STEP_DEG;
                sweep++;
            } else {
                angle_deg = (uint16_t)(angle_deg + SG90_STEP_DEG);
            }
        } else if (angle_deg <= SG90_MIN_ANGLE_DEG) {
            direction = 1;
            angle_deg = SG90_MIN_ANGLE_DEG + SG90_STEP_DEG;
            sweep++;
        } else {
            angle_deg = (uint16_t)(angle_deg - SG90_STEP_DEG);
        }
    }
}
