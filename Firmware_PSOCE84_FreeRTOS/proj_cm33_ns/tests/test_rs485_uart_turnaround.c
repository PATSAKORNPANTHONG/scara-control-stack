/* Host regression tests compile and exercise the production RS-485 driver. */
#ifdef RS485_UART_TURNAROUND_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "cy_scb_uart.h"
#include "cy_sysint.h"
#include "cy_syslib.h"
#include "gateway_rs485_uart.h"
#include "rs485_uart_test_stubs.h"

rs485_test_dwt_t rs485_test_dwt;
rs485_test_core_debug_t rs485_test_core_debug;
rs485_test_scb_t rs485_test_scb;
rs485_uart_test_hardware_t rs485_uart_test_hardware;
uint32_t SystemCoreClock = 100000000U;

static void dispatch_if_pending(void)
{
    if (rs485_uart_test_hardware.nvic_enabled &&
        rs485_uart_test_hardware.global_interrupts_enabled &&
        rs485_uart_test_hardware.irq_handler != NULL &&
        (rs485_uart_test_hardware.tx_interrupt_mask &
         rs485_uart_test_hardware.tx_interrupt_status &
         RS485_TEST_TX_DONE) != 0U) {
        ++rs485_uart_test_hardware.tx_done_dispatch_count;
        rs485_uart_test_hardware.irq_handler();
    }
}

void rs485_uart_test_dispatch_irq(void)
{
    dispatch_if_pending();
}

uint32_t rs485_uart_test_get_primask(void)
{
    return rs485_uart_test_hardware.global_interrupts_enabled ? 0U : 1U;
}

void rs485_uart_test_disable_irq(void)
{
    rs485_uart_test_hardware.global_interrupts_enabled = false;
}

void rs485_uart_test_enable_irq(void)
{
    rs485_uart_test_hardware.global_interrupts_enabled = true;
    dispatch_if_pending();
}

void rs485_uart_test_complete_tx(void)
{
    rs485_uart_test_hardware.tx_complete = true;
    rs485_uart_test_hardware.fifo_used = 0U;
    rs485_uart_test_hardware.tx_interrupt_status |= RS485_TEST_TX_DONE;
    dispatch_if_pending();
}

void rs485_uart_test_drain_fifo(void)
{
    rs485_uart_test_hardware.tx_complete = true;
    rs485_uart_test_hardware.fifo_used = 0U;
    rs485_uart_test_hardware.tx_interrupt_status |= RS485_TEST_TX_DONE;
    dispatch_if_pending();
}

void rs485_uart_test_begin_slave_response(const uint8_t *data, size_t length)
{
    assert(data != NULL);
    assert(length <= sizeof(rs485_uart_test_hardware.rx_bytes) -
                     rs485_uart_test_hardware.rx_length);
    rs485_uart_test_hardware.response_started = true;
    rs485_uart_test_hardware.de_high_at_response =
        rs485_uart_test_hardware.direction_high;
    memcpy(&rs485_uart_test_hardware.rx_bytes[
               rs485_uart_test_hardware.rx_length], data, length);
    rs485_uart_test_hardware.rx_length += length;
}

uint32_t Cy_SysClk_PeriPclkSetDivider(en_clk_dst_t group,
                                     cy_en_sysclk_divider_t type,
                                     uint32_t number,
                                     uint32_t divider)
{
    (void)group;
    (void)type;
    (void)number;
    (void)divider;
    return CY_SYSCLK_SUCCESS;
}

uint32_t Cy_SysClk_PeriPclkEnableDivider(en_clk_dst_t group,
                                         cy_en_sysclk_divider_t type,
                                         uint32_t number)
{
    (void)group;
    (void)type;
    (void)number;
    return CY_SYSCLK_SUCCESS;
}

void Cy_SysClk_PeriPclkDisableDivider(en_clk_dst_t group,
                                      cy_en_sysclk_divider_t type,
                                      uint32_t number)
{
    (void)group;
    (void)type;
    (void)number;
}

void Cy_SysClk_PeriPclkAssignDivider(uint32_t clock,
                                     cy_en_sysclk_divider_t type,
                                     uint32_t number)
{
    (void)clock;
    (void)type;
    (void)number;
}

void Cy_GPIO_Write(uint32_t port, uint32_t pin, uint32_t value)
{
    (void)port;
    (void)pin;
    if (value != 0U) {
        ++rs485_uart_test_hardware.direction_high_writes;
        rs485_uart_test_hardware.direction_high = true;
    } else {
        ++rs485_uart_test_hardware.direction_low_writes;
        rs485_uart_test_hardware.direction_high = false;
    }
}

uint32_t Cy_SysInt_Init(const cy_stc_sysint_t *config,
                        void (*handler)(void))
{
    assert(config != NULL);
    rs485_uart_test_hardware.irq_handler = handler;
    return CY_SYSINT_SUCCESS;
}

void NVIC_ClearPendingIRQ(int32_t irq)
{
    (void)irq;
}

void NVIC_EnableIRQ(int32_t irq)
{
    (void)irq;
    rs485_uart_test_hardware.nvic_enabled = true;
    dispatch_if_pending();
}

void NVIC_DisableIRQ(int32_t irq)
{
    (void)irq;
    rs485_uart_test_hardware.nvic_enabled = false;
}

uint32_t Cy_SCB_UART_Init(void *hw,
                          const cy_stc_scb_uart_config_t *config,
                          cy_stc_scb_uart_context_t *context)
{
    (void)hw;
    assert(config != NULL);
    assert(context != NULL);
    return CY_SCB_UART_SUCCESS;
}

void Cy_SCB_UART_Enable(void *hw) { (void)hw; }
void Cy_SCB_UART_Disable(void *hw, cy_stc_scb_uart_context_t *context)
{ (void)hw; (void)context; }
void Cy_SCB_UART_DeInit(void *hw) { (void)hw; }

uint32_t Cy_SCB_GetFifoSize(void *hw)
{
    (void)hw;
    return rs485_uart_test_hardware.fifo_capacity;
}

void Cy_SCB_SetTxInterruptMask(void *hw, uint32_t mask)
{
    (void)hw;
    rs485_uart_test_hardware.tx_interrupt_mask = mask;
    dispatch_if_pending();
}

void Cy_SCB_ClearTxInterrupt(void *hw, uint32_t mask)
{
    (void)hw;
    rs485_uart_test_hardware.tx_interrupt_status &= ~mask;
}

uint32_t Cy_SCB_GetTxInterruptStatusMasked(void *hw)
{
    (void)hw;
    return rs485_uart_test_hardware.tx_interrupt_status &
           rs485_uart_test_hardware.tx_interrupt_mask;
}

bool Cy_SCB_UART_IsTxComplete(void *hw)
{
    (void)hw;
    ++rs485_uart_test_hardware.tx_complete_poll_count;
    if (!rs485_uart_test_hardware.global_interrupts_enabled)
        ++rs485_uart_test_hardware.tx_complete_poll_masked_count;
    if (rs485_uart_test_hardware.dwt_available)
        rs485_test_dwt.CYCCNT += 100U;
    if (rs485_uart_test_hardware.complete_on_poll &&
        !rs485_uart_test_hardware.tx_complete) {
        rs485_uart_test_complete_tx();
        if (rs485_uart_test_hardware.response_on_completion) {
            static const uint8_t response[] = {
                0x02U, 0x04U, 0x02U, 0x00U, 0x01U, 0x78U, 0xF0U
            };
            rs485_uart_test_begin_slave_response(response, sizeof(response));
        }
    }
    return rs485_uart_test_hardware.tx_complete;
}

uint32_t Cy_SCB_UART_PutArray(void *hw, void *data, uint32_t length)
{
    const uint32_t free_bytes =
        rs485_uart_test_hardware.fifo_capacity -
        rs485_uart_test_hardware.fifo_used;
    const uint32_t written = length < free_bytes ? length : free_bytes;
    (void)hw;
    (void)data;
    rs485_uart_test_hardware.fifo_used += written;
    rs485_uart_test_hardware.bytes_queued += written;
    if (written != 0U) rs485_uart_test_hardware.tx_complete = false;
    if (rs485_uart_test_hardware.complete_during_put && written != 0U) {
        rs485_uart_test_hardware.complete_during_put = false;
        rs485_uart_test_complete_tx();
    }
    return written;
}

void Cy_SCB_UART_ClearRxFifo(void *hw)
{
    (void)hw;
    ++rs485_uart_test_hardware.rx_fifo_clear_count;
    rs485_uart_test_hardware.rx_length = 0U;
}

void Cy_SCB_UART_ClearTxFifo(void *hw)
{
    (void)hw;
    ++rs485_uart_test_hardware.tx_fifo_clear_count;
    rs485_uart_test_hardware.fifo_used = 0U;
}

uint32_t Cy_SCB_UART_GetNumInRxFifo(void *hw)
{
    (void)hw;
    return (uint32_t)rs485_uart_test_hardware.rx_length;
}

uint32_t Cy_SCB_UART_GetArray(void *hw, uint8_t *data, uint32_t length)
{
    const uint32_t take = rs485_uart_test_hardware.rx_length < length ?
        (uint32_t)rs485_uart_test_hardware.rx_length : length;
    (void)hw;
    memcpy(data, rs485_uart_test_hardware.rx_bytes, take);
    memmove(rs485_uart_test_hardware.rx_bytes,
            &rs485_uart_test_hardware.rx_bytes[take],
            rs485_uart_test_hardware.rx_length - take);
    rs485_uart_test_hardware.rx_length -= take;
    return take;
}

uint32_t Cy_SCB_UART_GetRxFifoStatus(void *hw)
{
    (void)hw;
    return rs485_uart_test_hardware.rx_fifo_status;
}

void Cy_SCB_UART_ClearRxFifoStatus(void *hw, uint32_t mask)
{
    (void)hw;
    rs485_uart_test_hardware.rx_fifo_status &= ~mask;
}

static void reset_hardware(bool dwt_available)
{
    memset(&rs485_uart_test_hardware, 0,
           sizeof(rs485_uart_test_hardware));
    rs485_uart_test_hardware.fifo_capacity = 8U;
    rs485_uart_test_hardware.global_interrupts_enabled = true;
    rs485_uart_test_hardware.dwt_available = dwt_available;
    memset(&rs485_test_dwt, 0, sizeof(rs485_test_dwt));
    memset(&rs485_test_core_debug, 0, sizeof(rs485_test_core_debug));
    assert(gateway_rs485_uart_init());
}

static void test_interrupt_releases_de_while_waiter_is_delayed(void)
{
    static const uint8_t request[] = {
        0x02U, 0x04U, 0x00U, 0xF1U, 0x00U, 0x01U, 0x60U, 0x0AU
    };
    uint8_t response[8];
    const uint32_t low_writes_before =
        rs485_uart_test_hardware.direction_low_writes;
    const uint32_t irq_count_before = gateway_rs485_uart_tx_done_irq_count();
    const uint32_t sync_count_before = gateway_rs485_uart_tx_done_sync_count();

    rs485_uart_test_hardware.complete_on_poll = true;
    rs485_uart_test_hardware.response_on_completion = true;
    assert(gateway_rs485_uart_start_tx(request, sizeof(request)));
    assert(rs485_uart_test_hardware.response_started);
    assert(!rs485_uart_test_hardware.de_high_at_response);
    assert(gateway_rs485_uart_tx_complete());
    assert(gateway_rs485_uart_tx_done_irq_count() == irq_count_before + 1U);
    assert(gateway_rs485_uart_tx_done_sync_count() == sync_count_before);
    assert(rs485_uart_test_hardware.direction_low_writes ==
           low_writes_before + 1U);

    /* TX_DONE must not flush the bytes that arrived as DE returned to RX. */
    assert(rs485_uart_test_hardware.rx_fifo_clear_count == 1U);
    assert(gateway_rs485_uart_read_available(response, sizeof(response)) == 7U);
    assert(memcmp(response,
                  (const uint8_t[]){
                      0x02U, 0x04U, 0x02U, 0x00U, 0x01U, 0x78U, 0xF0U
                  },
                  7U) == 0);
    assert(rs485_uart_test_hardware.rx_fifo_clear_count == 1U);
}

static void test_initial_queue_preserves_done_and_callers_interrupt_mask(void)
{
    static const uint8_t request[] = {0U, 1U, 2U, 3U, 4U, 5U, 6U, 7U};
    uint32_t irq_count_before;
    uint32_t sync_count_before;
    uint32_t low_writes_before;
    uint32_t tx_poll_count_before;

    reset_hardware(true);
    irq_count_before = gateway_rs485_uart_tx_done_irq_count();
    sync_count_before = gateway_rs485_uart_tx_done_sync_count();
    low_writes_before = rs485_uart_test_hardware.direction_low_writes;
    tx_poll_count_before = rs485_uart_test_hardware.tx_complete_poll_count;
    rs485_uart_test_hardware.complete_during_put = true;
    /* A nested caller may already have PRIMASK set. The driver must preserve
     * it, leaving the pending TX_DONE for the caller to service after return. */
    rs485_uart_test_hardware.global_interrupts_enabled = false;

    assert(gateway_rs485_uart_start_tx(request, sizeof(request)));
    assert(!rs485_uart_test_hardware.global_interrupts_enabled);
    assert(rs485_uart_test_hardware.tx_complete_poll_count ==
           tx_poll_count_before);
    assert(rs485_uart_test_hardware.tx_complete_poll_masked_count == 0U);
    assert((rs485_uart_test_hardware.tx_interrupt_status &
            RS485_TEST_TX_DONE) != 0U);
    assert(rs485_uart_test_hardware.direction_high);
    assert(gateway_rs485_uart_tx_done_irq_count() == irq_count_before);

    rs485_uart_test_enable_irq();
    assert(rs485_uart_test_hardware.global_interrupts_enabled);
    assert(gateway_rs485_uart_tx_complete());
    assert(gateway_rs485_uart_tx_done_irq_count() == irq_count_before + 1U);
    assert(gateway_rs485_uart_tx_done_sync_count() == sync_count_before);
    assert(rs485_uart_test_hardware.direction_low_writes ==
           low_writes_before + 1U);
}

static void test_long_frame_waits_for_all_bytes_before_arming_done(void)
{
    uint8_t request[17] = {0U};
    uint32_t low_writes_before;
    uint32_t irq_count_before;

    reset_hardware(true);
    low_writes_before = rs485_uart_test_hardware.direction_low_writes;
    irq_count_before = gateway_rs485_uart_tx_done_irq_count();
    rs485_uart_test_hardware.complete_on_poll = false;
    assert(gateway_rs485_uart_start_tx(request, sizeof(request)));
    assert(rs485_uart_test_hardware.bytes_queued == 8U);
    assert(rs485_uart_test_hardware.tx_interrupt_mask == 0U);
    rs485_uart_test_drain_fifo();
    assert(rs485_uart_test_hardware.direction_high);

    gateway_rs485_uart_service_tx();
    assert(rs485_uart_test_hardware.bytes_queued == 16U);
    assert(rs485_uart_test_hardware.tx_interrupt_mask == 0U);
    rs485_uart_test_drain_fifo();

    /* The last byte may finish as the driver is enabling TX_DONE. Its event
     * must wait for the short critical section, then release exactly once. */
    rs485_uart_test_hardware.complete_during_put = true;
    gateway_rs485_uart_service_tx();
    assert(rs485_uart_test_hardware.bytes_queued == sizeof(request));
    assert(rs485_uart_test_hardware.tx_interrupt_mask == 0U);
    assert(gateway_rs485_uart_tx_complete());
    assert(gateway_rs485_uart_tx_done_irq_count() == irq_count_before + 1U);
    assert(rs485_uart_test_hardware.direction_low_writes ==
           low_writes_before + 1U);
}

static void test_dwt_unavailable_still_uses_tx_done_irq(void)
{
    static const uint8_t request[] = {0U, 1U, 2U, 3U, 4U, 5U, 6U, 7U};
    uint32_t irq_count_before;
    uint32_t low_writes_before;

    reset_hardware(false);
    irq_count_before = gateway_rs485_uart_tx_done_irq_count();
    low_writes_before = rs485_uart_test_hardware.direction_low_writes;
    assert(gateway_rs485_uart_start_tx(request, sizeof(request)));
    assert(!gateway_rs485_uart_tx_complete());
    assert(rs485_uart_test_hardware.tx_interrupt_mask == RS485_TEST_TX_DONE);
    assert(rs485_uart_test_hardware.direction_high);
    rs485_uart_test_complete_tx();
    assert(gateway_rs485_uart_tx_complete());
    assert(gateway_rs485_uart_tx_done_irq_count() == irq_count_before + 1U);
    assert(rs485_uart_test_hardware.direction_low_writes ==
           low_writes_before + 1U);
}

static void test_abort_releases_de_and_clears_pending_tx(void)
{
    static const uint8_t request[] = {0U, 1U, 2U, 3U, 4U, 5U, 6U, 7U};
    uint32_t low_writes_before;

    reset_hardware(true);
    low_writes_before = rs485_uart_test_hardware.direction_low_writes;
    rs485_uart_test_hardware.complete_on_poll = false;
    assert(gateway_rs485_uart_start_tx(request, sizeof(request)));
    assert(!gateway_rs485_uart_tx_complete());
    assert(rs485_uart_test_hardware.direction_high);
    gateway_rs485_uart_abort();
    assert(gateway_rs485_uart_tx_complete());
    assert(!rs485_uart_test_hardware.direction_high);
    assert(rs485_uart_test_hardware.direction_low_writes ==
           low_writes_before + 1U);
    assert(rs485_uart_test_hardware.tx_fifo_clear_count == 1U);
}

int main(void)
{
    reset_hardware(true);
    test_interrupt_releases_de_while_waiter_is_delayed();
    test_initial_queue_preserves_done_and_callers_interrupt_mask();
    test_long_frame_waits_for_all_bytes_before_arming_done();
    test_dwt_unavailable_still_uses_tx_done_irq();
    test_abort_releases_de_and_clears_pending_tx();
    return 0;
}
#endif
