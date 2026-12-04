/* Snapshot of gateway health and timing shared with the register map. */
#ifndef IO_CACHE_H
#define IO_CACHE_H
#include <stdint.h>
typedef struct { uint32_t uptime_ms; uint8_t w5500_online; uint8_t safe_state; uint32_t i2c_errors; uint32_t spi_errors; uint32_t uart_errors; } io_cache_t;
void io_cache_init(void);
void io_cache_set_uptime(uint32_t uptime_ms);
void io_cache_set_w5500(uint8_t online);
void io_cache_set_safe(uint8_t safe);
void io_cache_note_i2c_error(void);
void io_cache_note_spi_error(void);
void io_cache_note_uart_error(void);
const io_cache_t *io_cache_get(void);
#endif
