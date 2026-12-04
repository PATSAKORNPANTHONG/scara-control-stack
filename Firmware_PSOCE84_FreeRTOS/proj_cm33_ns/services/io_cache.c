/* In-memory health cache shared by the scheduler and Modbus register layer. */
#include "io_cache.h"
#include <string.h>
static io_cache_t cache;
void io_cache_init(void) { memset(&cache, 0, sizeof(cache)); cache.safe_state = 1U; }
void io_cache_set_uptime(uint32_t value) { cache.uptime_ms = value; }
void io_cache_set_w5500(uint8_t value) { cache.w5500_online = value; }
void io_cache_set_safe(uint8_t value) { cache.safe_state = value; }
void io_cache_note_i2c_error(void) { cache.i2c_errors++; }
void io_cache_note_spi_error(void) { cache.spi_errors++; }
void io_cache_note_uart_error(void) { cache.uart_errors++; }
const io_cache_t *io_cache_get(void) { return &cache; }
