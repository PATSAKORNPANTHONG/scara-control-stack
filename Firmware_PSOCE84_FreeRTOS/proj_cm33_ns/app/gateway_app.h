/* Top-level gateway lifecycle and 1 ms scheduler interface. */
#ifndef GATEWAY_APP_H
#define GATEWAY_APP_H
#include <stdint.h>
#include <stdbool.h>
void gateway_app_init(void);
/* Compatibility wrapper used by the original bare-metal design. */
void gateway_app_poll(void);
/* FreeRTOS ownership boundaries: the field task owns I2C/TCPWM while the
 * communication task owns W5500/SPI and RS-485. */
void gateway_app_poll_field_io(uint32_t now_ms);
/* Lean RTOS split: the first function advances only the I2C state machine and
 * may be called repeatedly after an ISR notification. Housekeeping touches
 * the shared Modbus map/TCPWM image only once per task iteration. */
bool gateway_app_poll_field_i2c(uint32_t now_ms);
void gateway_app_poll_field_housekeeping(uint32_t now_ms);
void gateway_app_poll_communication(uint32_t now_ms);
void gateway_app_run_1ms(void);
void gateway_app_run_at(uint32_t now_ms);
/* Atomically admit PLC activity only while the current watchdog lease is
 * live, or after a completed SAFE transition on the newly accepted session. */
bool gateway_app_try_note_plc_activity(void);
/* Admit exact Direct ARM inside a local map write-admission callback.
 * A DI trip requires fresh released DI, completed SAFE and all MKS STOP ACKs. */
bool gateway_app_try_arm_direct(void);
/* Acknowledge an existing DI STOP latch only after the completed-SAFE and
 * confirmed-drive-stop checks pass. Call as a local map admission callback;
 * this does not clear SAFE, renew the lease, or arm Direct ownership. */
bool gateway_app_try_acknowledge_di_stop(void);
/* Refresh an already-live PLC lease without recovering a latched SAFE state.
 * Used only by an explicitly armed socket-bound direct-client lease. */
bool gateway_app_try_note_live_plc_activity(void);
/* True after communication SAFE requests are dispatched and all four DAC zero
 * writes receive I2C success. This does not represent measured output voltage. */
bool gateway_app_safe_transition_is_applied(void);
/* Read-only gate for opaque transparent MKS PDUs. Never renews the lease or
 * recovers a latched SAFE transition. */
bool gateway_app_plc_lease_is_live(void);
/* Linearize an opaque RTU TX start against the watchdog SAFE pass. The UART
 * start is bounded but may wait up to 2 ms for physical TX completion; release
 * immediately when it returns. The frame may still be transmitting then. */
bool gateway_app_try_reserve_opaque_plc_tx(void);
void gateway_app_release_opaque_plc_tx(void);
#endif
