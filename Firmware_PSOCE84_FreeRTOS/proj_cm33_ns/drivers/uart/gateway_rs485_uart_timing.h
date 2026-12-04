/* Pure timing calculation shared with the native UART timing tests. */
#ifndef GATEWAY_RS485_UART_TIMING_H
#define GATEWAY_RS485_UART_TIMING_H

#include <stddef.h>
#include <stdint.h>

#define GATEWAY_RS485_UART_TX_SYNC_MAX_US (5000U)
#define GATEWAY_RS485_UART_TX_SYNC_MARGIN_US (250U)
#define GATEWAY_RS485_UART_BITS_PER_BYTE_8N1 (10U)

/* Return a bounded synchronous wait budget, or zero to use TX_DONE/service. */
static inline uint32_t gateway_rs485_uart_tx_sync_budget_us(
    size_t frame_length, uint32_t actual_baud_rate)
{
    const uint32_t max_wire_time_us = GATEWAY_RS485_UART_TX_SYNC_MAX_US -
                                      GATEWAY_RS485_UART_TX_SYNC_MARGIN_US;
    uint64_t max_length;
    uint64_t wire_time_numerator;
    uint64_t wire_time_us;

    if (frame_length == 0U || actual_baud_rate == 0U) return 0U;

    /* Compare before multiplying so even a 64-bit size_t cannot overflow. */
    max_length = ((uint64_t)actual_baud_rate * max_wire_time_us) /
                 (GATEWAY_RS485_UART_BITS_PER_BYTE_8N1 * 1000000ULL);
    if ((uint64_t)frame_length > max_length) return 0U;

    wire_time_numerator = (uint64_t)frame_length *
                          GATEWAY_RS485_UART_BITS_PER_BYTE_8N1 * 1000000ULL;
    wire_time_us = (wire_time_numerator + actual_baud_rate - 1U) /
                   actual_baud_rate;
    return (uint32_t)(wire_time_us + GATEWAY_RS485_UART_TX_SYNC_MARGIN_US);
}

#endif /* GATEWAY_RS485_UART_TIMING_H */
