/* Interrupt-driven SPI transport dedicated to the W5500. */
#ifndef GATEWAY_SPI_BUS_H
#define GATEWAY_SPI_BUS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef enum {
    GATEWAY_SPI_RESULT_NONE = 0,
    GATEWAY_SPI_RESULT_SUCCESS,
    GATEWAY_SPI_RESULT_ERROR,
    GATEWAY_SPI_RESULT_TIMEOUT
} gateway_spi_result_t;

/* Optional ISR hook used by the FreeRTOS communication owner.  The hook must
 * only perform ISR-safe work (normally vTaskNotifyGiveFromISR). */
typedef void (*gateway_spi_event_hook_t)(void *context);

typedef struct {
    uint8_t cs_high_level;
    uint8_t cs_low_level;
    uint8_t miso_with_pull_up;
    uint8_t miso_with_pull_down;
} gateway_spi_line_test_t;

typedef struct {
    uint32_t interrupt_transfers;
    uint32_t interrupt_bytes;
    uint32_t dma_transfers;
    uint32_t dma_bytes;
    uint32_t dma_errors;
    uint32_t dma_fallbacks;
    uint32_t dma_last_tx_cause;
    uint32_t dma_last_rx_cause;
    uint32_t last_timeout_length;
    uint32_t last_timeout_elapsed_ms;
    uint32_t last_timeout_callback_count;
    uint32_t last_timeout_callback_events;
    uint32_t last_timeout_transfer_event;
    uint32_t last_timeout_transfer_status;
    uint32_t last_timeout_tx_remaining;
    uint32_t last_timeout_rx_remaining;
    uint32_t last_timeout_tx_fifo_count;
    uint32_t last_timeout_rx_fifo_count;
    uint32_t last_timeout_tx_fifo_status;
    uint32_t last_timeout_rx_fifo_status;
    uint32_t last_timeout_irq_pending;
    uint16_t last_timeout_address;
    uint8_t last_timeout_bsb;
    uint8_t last_timeout_write;
    uint8_t last_timeout_dma;
} gateway_spi_diagnostics_t;

/* Electrical sanity check performed before SCB11 is initialized.  SCS is
 * temporarily configured with its input buffer enabled, then driven high and
 * low so the reported levels reflect the physical pad.  With SCS high, W5500
 * MISO must be high-impedance: the weak MCU pull-up should read 1 and the weak
 * pull-down should read 0. */
bool gateway_spi_bus_line_test(gateway_spi_line_test_t *test);
/* Diagnostic-only W5500 VERSIONR read using GPIO SPI mode 0.  This runs before
 * SCB11 initialization and returns all four received bytes (three header
 * clocks plus the register byte), allowing SCB and wiring faults to be
 * distinguished. */
bool gateway_spi_bus_bitbang_version_test(uint8_t rx[4]);
bool gateway_spi_bus_init(void);
void gateway_spi_bus_set_event_hook(gateway_spi_event_hook_t hook,
                                    void *context);
/* Actual SCLK derived from the generated peripheral clock and SCB oversample,
 * rather than merely echoing the requested Device Configurator data rate. */
uint32_t gateway_spi_bus_clock_hz(void);
bool gateway_spi_bus_dma_enabled(void);
uint32_t gateway_spi_bus_dma_threshold(void);
void gateway_spi_bus_get_diagnostics(gateway_spi_diagnostics_t *diagnostics);
void gateway_spi_bus_tick(uint32_t now_ms);
bool gateway_spi_bus_start_transfer(uint8_t *tx, uint8_t *rx, size_t length,
                                    uint32_t now_ms);
bool gateway_spi_bus_busy(void);
gateway_spi_result_t gateway_spi_bus_take_result(void);

#endif
