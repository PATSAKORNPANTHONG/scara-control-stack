/*
 * SG90 360-degree continuous-rotation demonstration.
 *
 * A continuous SG90 has no position feedback. The -180..+180 degree value
 * below is therefore a virtual estimate based on elapsed time and a measured
 * speed constant; it is not an absolute position guarantee.
 */
#include "sg90_continuous_test.h"

#include <stdint.h>
#include <stdio.h>
#include "cy_syslib.h"
#include "gateway_pulse_output.h"

#define SG90_CR_STOP_US       (1500U)
#define SG90_CR_FORWARD_US    (2000U)
#define SG90_CR_REVERSE_US    (1000U)
#define SG90_CR_SPEED_DPS     (60U)     /* Calibrate with the real servo. */
#define SG90_CR_TRAVEL_DEG    (90U)
#define SG90_CR_SETTLE_MS     (500U)

static uint32_t travel_time_ms(void)
{
    return (SG90_CR_TRAVEL_DEG * 1000U) / SG90_CR_SPEED_DPS;
}

static bool command(uint16_t pulse_us)
{
    return gateway_pulse_output_start_servo_test(pulse_us);
}

bool sg90_continuous_test_run(void)
{
    uint32_t leg = 0U;
    const uint32_t duration_ms = travel_time_ms();

    printf("===============================================================\r\n");
    printf("SG90 continuous-rotation virtual-angle test, PULSE1 50 Hz\r\n");
    printf("Virtual motion: 0 -> LEFT -90 -> 0 -> RIGHT +90 -> 0 degrees\r\n");
    printf("Forward=%u us Reverse=%u us Stop=%u us, assumed speed=%u deg/s\r\n",
           (unsigned int)SG90_CR_FORWARD_US,
           (unsigned int)SG90_CR_REVERSE_US,
           (unsigned int)SG90_CR_STOP_US,
           (unsigned int)SG90_CR_SPEED_DPS);
    printf("Each 90-degree leg is timed for %lu ms; calibrate speed/neutral\r\n",
           (unsigned long)duration_ms);
    printf("WARNING: this is open-loop timing, not absolute angle control\r\n");
    printf("===============================================================\r\n");

    /* The standalone mode bypasses gateway_app_init(), so initialize TCPWM
     * and put every pulse output into its safe state explicitly first. */
    if (!gateway_pulse_output_init()) {
        printf("[SG90-CR] FAIL: PULSE1 TCPWM initialization rejected\r\n");
        gateway_pulse_output_apply_safe();
        return false;
    }

    /* Prove that the calibrated neutral command can stop the servo before
     * either direction is requested. */
    if (!command(SG90_CR_STOP_US)) {
        printf("[SG90-CR] FAIL: neutral command rejected\r\n");
        return false;
    }
    printf("[SG90-CR] neutral calibration check: STOP for 2000 ms\r\n");
    Cy_SysLib_Delay(2000U);

    for (;;) {
        if (!command(SG90_CR_REVERSE_US)) {
            printf("[SG90-CR] left command rejected; stopping\r\n");
            command(SG90_CR_STOP_US);
            return false;
        }
        printf("[SG90-CR] leg=%lu virtual=0 -> LEFT -90 deg\r\n",
               (unsigned long)leg);
        Cy_SysLib_Delay(duration_ms);
        command(SG90_CR_STOP_US);
        Cy_SysLib_Delay(SG90_CR_SETTLE_MS);

        if (!command(SG90_CR_FORWARD_US)) {
            printf("[SG90-CR] center-return command rejected; stopping\r\n");
            command(SG90_CR_STOP_US);
            return false;
        }
        printf("[SG90-CR] leg=%lu virtual=LEFT -90 -> 0 deg\r\n",
               (unsigned long)leg);
        Cy_SysLib_Delay(duration_ms);
        command(SG90_CR_STOP_US);
        Cy_SysLib_Delay(SG90_CR_SETTLE_MS);

        if (!command(SG90_CR_FORWARD_US)) {
            printf("[SG90-CR] right command rejected; stopping\r\n");
            command(SG90_CR_STOP_US);
            return false;
        }
        printf("[SG90-CR] leg=%lu virtual=0 -> RIGHT +90 deg\r\n",
               (unsigned long)leg);
        Cy_SysLib_Delay(duration_ms);
        command(SG90_CR_STOP_US);
        Cy_SysLib_Delay(SG90_CR_SETTLE_MS);

        if (!command(SG90_CR_REVERSE_US)) {
            printf("[SG90-CR] center-return command rejected; stopping\r\n");
            command(SG90_CR_STOP_US);
            return false;
        }
        printf("[SG90-CR] leg=%lu virtual=RIGHT +90 -> 0 deg\r\n",
               (unsigned long)leg);
        Cy_SysLib_Delay(duration_ms);
        command(SG90_CR_STOP_US);
        Cy_SysLib_Delay(SG90_CR_SETTLE_MS);
        leg++;
    }
}
