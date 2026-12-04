/* Isolated positional-servo test modelled after Arduino Servo::write().
 * This diagnostic deliberately toggles the GPIO in software, like the core
 * idea of Arduino's timer ISR, to test the entire ISO6740/TPL7407 field path
 * independently of the PSoC TCPWM route. It is not production code. */
#include "mg90s_test.h"
#include "board_safe_state.h"
#include "cy_gpio.h"
#include "cy_syslib.h"
#include "cycfg_pins.h"
#include <stdint.h>
#include <stdio.h>

/* Defaults from Arduino Servo.h. Narrow these after mechanical calibration. */
#define SERVO_MIN_PULSE_US         (544U)
#define SERVO_MAX_PULSE_US        (2400U)
#define SERVO_DEFAULT_PULSE_US    (1500U)
#define SERVO_REFRESH_INTERVAL_US (20000U)
#define MG90S_HOLD_MS             (1500U)

_Static_assert(SERVO_MIN_PULSE_US >= 500U && SERVO_MAX_PULSE_US <= 2500U &&
               SERVO_MIN_PULSE_US < SERVO_DEFAULT_PULSE_US &&
               SERVO_DEFAULT_PULSE_US < SERVO_MAX_PULSE_US,
               "Invalid servo calibration");

/* Equivalent to Servo::write(): clamp the angle, then map attach(min,max).
 * Defaults produce 0=544 us, 90=1472 us and 180=2400 us. */
static uint16_t angle_to_pulse_us(uint16_t angle)
{
    const uint32_t span = SERVO_MAX_PULSE_US - SERVO_MIN_PULSE_US;
    if (angle > 180U) angle = 180U;
    return (uint16_t)(SERVO_MIN_PULSE_US +
                      (((uint32_t)angle * span) / 180U));
}

/* The field output is inverted by TPL7407:
 * MCU LOW  -> sink OFF -> PULSE1 HIGH (servo pulse active)
 * MCU HIGH -> sink ON  -> PULSE1 LOW  (remainder of the 20 ms frame) */
static void pulse1_gpio_write(uint32_t level)
{
    Cy_GPIO_Write(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, level);
}

static void hold_servo_pulse(uint16_t width_us)
{
    const uint32_t frame_count =
        ((uint32_t)MG90S_HOLD_MS * 1000U) / SERVO_REFRESH_INTERVAL_US;
    for (uint32_t frame = 0U; frame < frame_count; ++frame) {
        pulse1_gpio_write(0U);
        Cy_SysLib_DelayUs(width_us);
        pulse1_gpio_write(1U);
        Cy_SysLib_DelayUs(SERVO_REFRESH_INTERVAL_US - width_us);
    }
}

static bool servo_write(uint16_t angle)
{
    const uint16_t width = angle_to_pulse_us(angle);
    printf("[MG90S] target=%u deg (nominal) width=%u us actual=%lu Hz\r\n",
           angle, width, 50UL);
    hold_servo_pulse(width);
    return true;
}

bool mg90s_test_run(void)
{
    static const uint16_t angles[] = {0U, 90U, 180U, 90U};
    board_safe_state_init();
    printf("\r\nMG90S Arduino-Servo-compatible test: PULSE1, 50 Hz, sink inversion enabled\r\n");
    printf("attach range=%u..%u us, default=%u us, refresh=%u us\r\n",
           (unsigned int)SERVO_MIN_PULSE_US,
           (unsigned int)SERVO_MAX_PULSE_US,
           (unsigned int)SERVO_DEFAULT_PULSE_US,
           (unsigned int)SERVO_REFRESH_INTERVAL_US);
    printf("Center first; then 0 -> 90 -> 180 -> 90 -> 0, dwell=%u ms\r\n",
           (unsigned int)MG90S_HOLD_MS);
    printf("Test unloaded. Angles are commands, NOT measured encoder feedback.\r\n");
    printf("No CODESYS/Modbus/RTOS/TCPWM in this GPIO diagnostic image.\r\n");
    Cy_GPIO_Write(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, 0U);
    Cy_GPIO_SetHSIOM(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(PULSE_GEN_1_PORT, PULSE_GEN_1_PIN,
                         CY_GPIO_DM_STRONG_IN_OFF);
    /* Servo library initializes the stored pulse width to 1500 us. */
    printf("[MG90S] attach/default width=%u us actual=%lu Hz\r\n",
           (unsigned int)SERVO_DEFAULT_PULSE_US, 50UL);
    hold_servo_pulse(SERVO_DEFAULT_PULSE_US);
    for (;;) {
        for (unsigned int i=0U; i<sizeof(angles)/sizeof(angles[0]); ++i)
            if (!servo_write(angles[i])) return false;
    }
}
