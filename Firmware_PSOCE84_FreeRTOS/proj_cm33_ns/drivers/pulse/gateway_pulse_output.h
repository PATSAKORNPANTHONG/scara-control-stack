/* Three-channel hardware TCPWM pulse-output service. */
#ifndef GATEWAY_PULSE_OUTPUT_H
#define GATEWAY_PULSE_OUTPUT_H

#include <stdbool.h>
#include <stdint.h>

/* Initialize all three independent TCPWM counters and force every pulse pin
 * to the safe LOW state. Returns false if any channel cannot initialize. */
bool gateway_pulse_output_init(void);

/* Apply the latest atomically committed Modbus pulse image. */
void gateway_pulse_output_poll(void);

/* Stop all three counters and force the MCU-side PULSE_GEN pins LOW. */
void gateway_pulse_output_apply_safe(void);

/* Diagnostics use zero-based channel indexes: 0=PULSE1, 1=PULSE2, 2=PULSE3. */
bool gateway_pulse_output_is_running(uint8_t channel_index);
uint32_t gateway_pulse_output_actual_frequency_hz(uint8_t channel_index);
uint32_t gateway_pulse_output_clock_hz(uint8_t channel_index);

/* Standalone commissioning API for an RC servo on PULSE1.  This bypasses the
 * Modbus register image and drives the same TCPWM hardware used in production.
 * The requested width is the active-HIGH width observed at the field terminal
 * after the inverting TPL7407 stage. */
bool gateway_pulse_output_start_servo_test(uint16_t pulse_width_us);

/* Stop PULSE1 and return its MCU pin to the safe LOW state (field sink off). */
void gateway_pulse_output_stop_servo_test(void);

#endif
