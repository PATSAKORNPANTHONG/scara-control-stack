/* Host-only tests for the bounded RS-485 synchronous TX wait budget. */
#ifdef RS485_UART_TIMING_TEST
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

#include "gateway_rs485_uart_timing.h"

int main(void)
{
    assert(gateway_rs485_uart_tx_sync_budget_us(8U, 38400U) == 2334U);
    assert(gateway_rs485_uart_tx_sync_budget_us(17U, 38400U) == 4678U);
    assert(gateway_rs485_uart_tx_sync_budget_us(256U, 38400U) == 0U);

    assert(gateway_rs485_uart_tx_sync_budget_us(8U, 57600U) == 1639U);
    assert(gateway_rs485_uart_tx_sync_budget_us(17U, 57600U) == 3202U);
    assert(gateway_rs485_uart_tx_sync_budget_us(256U, 57600U) == 0U);

    assert(gateway_rs485_uart_tx_sync_budget_us(8U, 115200U) == 945U);
    assert(gateway_rs485_uart_tx_sync_budget_us(17U, 115200U) == 1726U);
    assert(gateway_rs485_uart_tx_sync_budget_us(256U, 115200U) == 0U);

    /* The ceiling is applied to 8N1 wire time before adding the margin. */
    assert(gateway_rs485_uart_tx_sync_budget_us(1U, 115200U) == 337U);
    assert(gateway_rs485_uart_tx_sync_budget_us(18U, 38400U) == 4938U);
    assert(gateway_rs485_uart_tx_sync_budget_us(19U, 38400U) == 0U);

    assert(gateway_rs485_uart_tx_sync_budget_us(0U, 57600U) == 0U);
    assert(gateway_rs485_uart_tx_sync_budget_us(8U, 0U) == 0U);

    /* Large sizes return before multiplication, avoiding uint64 overflow. */
    assert(gateway_rs485_uart_tx_sync_budget_us((size_t)-1, 1U) == 0U);
    assert(gateway_rs485_uart_tx_sync_budget_us((size_t)-1, UINT32_MAX) == 0U);
    return 0;
}
#endif
