/* Non-blocking service for fitted DI, AI, AO and three INA226 channels. */
#ifndef FIELD_I2C_SERVICE_H
#define FIELD_I2C_SERVICE_H
#include <stdint.h>
#include <stdbool.h>
void field_i2c_service_init(void);
void field_i2c_service_tick(uint32_t uptime_ms);
/* True only when a service state or pending-transaction state advanced. */
bool field_i2c_service_step(uint32_t uptime_ms);
/* Request zero commands on all MCP4728 outputs. Completion is reported only
 * after the volatile zero writes have completed successfully; this is a DAC
 * bus acknowledgement, not terminal-voltage/current feedback. */
void field_i2c_service_apply_safe(void);
bool field_i2c_service_safe_applied(void);
/* Readiness bits: bit0 DI, bit2 MCP4728, bits3..5 INA J1..J3, bit6 ADS1015.
 * Bit1 is reserved for the inactive local DO expander and stays clear. */
uint8_t field_i2c_service_ready_mask(void);
#endif
