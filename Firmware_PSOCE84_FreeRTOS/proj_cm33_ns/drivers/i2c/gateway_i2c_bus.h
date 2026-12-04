/* Interrupt-driven board I2C transport shared by all field devices. */
#ifndef GATEWAY_I2C_BUS_H
#define GATEWAY_I2C_BUS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    GATEWAY_I2C_RESULT_NONE = 0,
    GATEWAY_I2C_RESULT_SUCCESS,
    GATEWAY_I2C_RESULT_ERROR,
    GATEWAY_I2C_RESULT_TIMEOUT
} gateway_i2c_result_t;

/* Optional completion hook.  It runs in the SCB interrupt context and lets
 * the FreeRTOS I2C-owner task sleep until the hardware advances. */
typedef void (*gateway_i2c_event_hook_t)(void *context);

bool gateway_i2c_bus_init(void);
void gateway_i2c_bus_set_event_hook(gateway_i2c_event_hook_t hook,
                                    void *context);
void gateway_i2c_bus_tick(uint32_t now_ms);
bool gateway_i2c_bus_busy(void);
bool gateway_i2c_bus_start_write(uint8_t address, const uint8_t *data,
                                 size_t length, uint32_t now_ms);
bool gateway_i2c_bus_start_read(uint8_t address, uint8_t *data,
                                size_t length, uint32_t now_ms);
bool gateway_i2c_bus_start_read_register(uint8_t address, uint8_t reg,
                                         uint8_t *data, size_t length,
                                         uint32_t now_ms);
gateway_i2c_result_t gateway_i2c_bus_take_result(void);
/* Diagnostic snapshots from the most recently failed transfer.  The values
 * use Infineon CY_SCB_I2C_MASTER_* event/status bits and remain valid until
 * another transfer failure occurs. */
uint32_t gateway_i2c_bus_last_error_events(void);
uint32_t gateway_i2c_bus_last_error_status(void);

#endif
