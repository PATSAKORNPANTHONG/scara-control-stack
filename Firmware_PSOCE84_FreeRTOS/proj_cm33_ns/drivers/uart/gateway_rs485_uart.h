/* Half-duplex RS-485 transport, including DE/RE direction control. */
#ifndef GATEWAY_RS485_UART_H
#define GATEWAY_RS485_UART_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
bool gateway_rs485_uart_init(void);
/* Change the PSoC-side UART only. This never writes a baud setting to a drive. */
bool gateway_rs485_uart_set_baud_rate(uint32_t baud_rate);
uint32_t gateway_rs485_uart_get_baud_rate(void);
/* Actual rate from the configured peripheral divider and SCB oversampling. */
uint32_t gateway_rs485_uart_get_actual_baud_rate(void);
/* Runtime SCB RX/TX FIFO depth in the configured data-width entries. */
uint32_t gateway_rs485_uart_get_rx_fifo_depth(void);
/* Most recent start_tx() synchronous budget; zero means IRQ/service fallback. */
uint32_t gateway_rs485_uart_get_last_tx_sync_budget_us(void);
/* Count of observed sticky SCB RX FIFO overflow events (not bytes lost). */
uint32_t gateway_rs485_uart_rx_overflow_count(void);
/* Reinitialize only the PSoC SCB UART connected to the RS-485 transceiver.
 * Does not reset the PSoC or power-cycle the external transceiver/drives. */
bool gateway_rs485_uart_recover(void);

/* Half-duplex primitives. start_tx() can synchronously poll physical TX
 * completion for the computed 8N1 wire time plus margin, capped at 5 ms, when
 * the complete frame fits the hardware FIFO and DWT is available; longer
 * frames use TX_DONE IRQ plus the scheduler service_tx() fallback. Call
 * service_tx() from the scheduler until tx_complete() becomes true, then use
 * read_available() while RX is active. */
bool gateway_rs485_uart_start_tx(const uint8_t *data, size_t length);
void gateway_rs485_uart_service_tx(void);
bool gateway_rs485_uart_tx_complete(void);
void gateway_rs485_uart_abort(void);
size_t gateway_rs485_uart_read_available(uint8_t *data, size_t capacity);

/* Bring-up telemetry: identifies whether DE was released at the hardware
 * UART-DONE interrupt or by the slower scheduler fallback. */
uint32_t gateway_rs485_uart_tx_done_irq_count(void);
uint32_t gateway_rs485_uart_tx_done_sync_count(void);
uint32_t gateway_rs485_uart_tx_done_fallback_count(void);
#endif
