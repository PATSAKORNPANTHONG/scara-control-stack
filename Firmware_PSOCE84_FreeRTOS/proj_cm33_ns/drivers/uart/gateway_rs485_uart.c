/* Half-duplex RS-485 transport. DE/RE is transmit-active and receive-idle. */
#include "gateway_rs485_uart.h"
#include "gateway_rs485_uart_timing.h"
#include "cycfg_peripherals.h"
#include "cycfg_pins.h"
#include "cy_sysint.h"
#include "cy_syslib.h"
#include "gateway_config.h"

/* SCB10 owns the otherwise-unused 8-bit divider 4 in PERI group 1. Do not
 * borrow 16-bit divider 2: the BSP assigns that divider to TCPWM0's general
 * purpose timer. UART oversampling is selected from 8..16 so the normal
 * 38400-baud field bus fits the 8-bit divider without borrowing BSP clocks. */
#define RS485_CLK_GROUP ((en_clk_dst_t)((1U << PERI_PCLK_GR_NUM_Pos) | \
                                        (0U << PERI_PCLK_INST_NUM_Pos)))
#define RS485_CLK_DIV_TYPE (CY_SYSCLK_DIV_8_BIT)
#define RS485_CLK_DIV_NUM (4U)
#define RS485_CLOCK_HZ (100000000U)
#define RS485_OVERSAMPLE_MIN (8U)
#define RS485_OVERSAMPLE_MAX (16U)
#define RS485_DIVIDER_MAX (256U)

static cy_stc_scb_uart_context_t context;
static const uint8_t *tx_data;
static volatile size_t tx_length;
static volatile size_t tx_offset;
static volatile bool tx_active;
static volatile uint32_t tx_done_irq_count;
static volatile uint32_t tx_done_sync_count;
static volatile uint32_t tx_done_fallback_count;
static volatile uint32_t last_tx_sync_budget_us;
static volatile uint32_t rx_overflow_event_count;
static bool initialized;
static bool cycle_counter_available;
static uint32_t current_baud_rate;
static uint32_t current_actual_baud_rate;
static uint32_t current_oversample = RS485_OVERSAMPLE_MIN;

static void enable_cycle_counter(void)
{
    uint32_t start_cycles;

    CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
    DWT->CYCCNT = 0U;
    DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;
    cycle_counter_available = false;
    if ((DWT->CTRL & DWT_CTRL_CYCCNTENA_Msk) != 0U) {
        start_cycles = DWT->CYCCNT;
        for (volatile uint32_t i = 0U; i < 16U; ++i) __NOP();
        cycle_counter_available = DWT->CYCCNT != start_cycles;
    }
}

static bool set_clock_for_baud(uint32_t baud_rate)
{
    uint32_t divisor;
    uint32_t oversample = RS485_OVERSAMPLE_MIN;
    if (baud_rate < 1200U || baud_rate > 1000000U) return false;
    divisor = (RS485_CLOCK_HZ + ((oversample * baud_rate) / 2U)) /
              (oversample * baud_rate);
    if (divisor > RS485_DIVIDER_MAX) {
        oversample = RS485_OVERSAMPLE_MAX;
        divisor = (RS485_CLOCK_HZ + ((oversample * baud_rate) / 2U)) /
                  (oversample * baud_rate);
    }
    if (divisor == 0U || divisor > RS485_DIVIDER_MAX) return false;
    Cy_SysClk_PeriPclkDisableDivider(RS485_CLK_GROUP,
                                     RS485_CLK_DIV_TYPE,
                                     RS485_CLK_DIV_NUM);
    if (CY_SYSCLK_SUCCESS != Cy_SysClk_PeriPclkSetDivider(
            RS485_CLK_GROUP, RS485_CLK_DIV_TYPE,
            RS485_CLK_DIV_NUM, divisor - 1U))
        return false;
    if (CY_SYSCLK_SUCCESS != Cy_SysClk_PeriPclkEnableDivider(
            RS485_CLK_GROUP, RS485_CLK_DIV_TYPE,
            RS485_CLK_DIV_NUM))
        return false;
    Cy_SysClk_PeriPclkAssignDivider(PCLK_SCB10_CLOCK_SCB_EN,
                                    RS485_CLK_DIV_TYPE,
                                    RS485_CLK_DIV_NUM);
    current_oversample = oversample;
    current_actual_baud_rate = RS485_CLOCK_HZ / (divisor * oversample);
    return true;
}

typedef enum {
    RS485_RELEASE_FALLBACK = 0,
    RS485_RELEASE_IRQ,
    RS485_RELEASE_SYNC
} rs485_release_source_t;

static void rs485_release_tx(rs485_release_source_t source)
{
    const uint32_t interrupt_state = __get_PRIMASK();

    /* TX_DONE, the synchronous waiter, and the scheduler fallback can all
     * observe physical completion at nearly the same time. Claim the release
     * once while the UART IRQ is excluded, then restore the caller's mask. */
    __disable_irq();
    if (!tx_active) {
        if ((interrupt_state & 1U) == 0U) __enable_irq();
        return;
    }
    tx_active = false;
    Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW, 0U);
    Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                            CY_SCB_UART_TX_DONE);
    Cy_GPIO_Write(DIR_CTRL_PORT, DIR_CTRL_PIN, 0U);
    if (source == RS485_RELEASE_IRQ) ++tx_done_irq_count;
    else if (source == RS485_RELEASE_SYNC) ++tx_done_sync_count;
    else ++tx_done_fallback_count;
    if ((interrupt_state & 1U) == 0U) __enable_irq();
}

static bool wait_for_tx_complete_sync(uint32_t timeout_us)
{
    const uint32_t cycles_per_us = SystemCoreClock / 1000000U;
    const uint64_t timeout_cycles_64 =
        (((uint64_t)SystemCoreClock * timeout_us) + 999999U) / 1000000U;
    uint32_t start_cycles;
    uint32_t timeout_cycles;

    /* If DWT is unavailable, leave completion to TX_DONE/service_tx. Never
     * use an iteration counter as a pretend wall-clock timeout. */
    if (timeout_us == 0U || !cycle_counter_available || cycles_per_us == 0U ||
        timeout_cycles_64 == 0U || timeout_cycles_64 > UINT32_MAX) {
        return false;
    }

    start_cycles = DWT->CYCCNT;
    timeout_cycles = (uint32_t)timeout_cycles_64;
    while ((uint32_t)(DWT->CYCCNT - start_cycles) < timeout_cycles) {
        if (!tx_active) return true;
        if (Cy_SCB_UART_IsTxComplete(CYBSP_RS485_UART_HW)) {
            if (tx_active) rs485_release_tx(RS485_RELEASE_SYNC);
            return true;
        }
    }

    /* Catch completion at the timeout boundary before enabling the fallback. */
    if (!tx_active) return true;
    if (Cy_SCB_UART_IsTxComplete(CYBSP_RS485_UART_HW)) {
        if (tx_active) rs485_release_tx(RS485_RELEASE_SYNC);
        return true;
    }
    return false;
}

static void rs485_uart_interrupt(void)
{
    const uint32_t tx_status =
        Cy_SCB_GetTxInterruptStatusMasked(CYBSP_RS485_UART_HW);

    if ((tx_status & CY_SCB_UART_TX_DONE) != 0U) {
        Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                                CY_SCB_UART_TX_DONE);
        /* TX_DONE includes the shift register. Releasing DE here, rather
         * than at the next 1 ms communication-task tick, lets a fast MKS
         * slave begin its response immediately after the final stop bit. */
        if (tx_active && tx_offset == tx_length) {
            rs485_release_tx(RS485_RELEASE_IRQ);
        }
    }
}

bool gateway_rs485_uart_init(void)
{
    cy_stc_scb_uart_config_t uart_config = CYBSP_RS485_UART_config;
    const cy_stc_sysint_t interrupt_config = {
        .intrSrc = CYBSP_RS485_UART_IRQ,
        .intrPriority = 2U
    };

    initialized = false;
    if (current_baud_rate == 0U) current_baud_rate = GATEWAY_RS485_BAUD_RATE;
    if (!set_clock_for_baud(current_baud_rate)) return false;
    uart_config.oversample = current_oversample;
    if (CY_SCB_UART_SUCCESS != Cy_SCB_UART_Init(CYBSP_RS485_UART_HW, &uart_config, &context)) return false;
    if (CY_SYSINT_SUCCESS !=
        Cy_SysInt_Init(&interrupt_config, rs485_uart_interrupt)) return false;
    Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW, 0U);
    Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                            CY_SCB_UART_TX_INTR_MASK);
    NVIC_ClearPendingIRQ(CYBSP_RS485_UART_IRQ);
    NVIC_EnableIRQ(CYBSP_RS485_UART_IRQ);
    Cy_SCB_UART_Enable(CYBSP_RS485_UART_HW);
    enable_cycle_counter();
    Cy_GPIO_Write(DIR_CTRL_PORT, DIR_CTRL_PIN, 0U);
    tx_data = NULL;
    tx_length = 0U;
    tx_offset = 0U;
    tx_active = false;
    initialized = true;
    return true;
}

bool gateway_rs485_uart_set_baud_rate(uint32_t baud_rate)
{
    const bool was_initialized = initialized;
    const uint32_t previous_baud_rate = gateway_rs485_uart_get_baud_rate();
    if (baud_rate == 0U || tx_active) return false;
    if (was_initialized) {
        Cy_SCB_UART_Disable(CYBSP_RS485_UART_HW, &context);
        Cy_SCB_UART_DeInit(CYBSP_RS485_UART_HW);
        NVIC_DisableIRQ(CYBSP_RS485_UART_IRQ);
        NVIC_ClearPendingIRQ(CYBSP_RS485_UART_IRQ);
        initialized = false;
    }
    current_baud_rate = baud_rate;
    if (!set_clock_for_baud(baud_rate)) {
        current_baud_rate = previous_baud_rate;
        (void)set_clock_for_baud(previous_baud_rate);
        if (was_initialized) (void)gateway_rs485_uart_init();
        return false;
    }
    if (was_initialized && !gateway_rs485_uart_init()) {
        current_baud_rate = previous_baud_rate;
        (void)set_clock_for_baud(previous_baud_rate);
        (void)gateway_rs485_uart_init();
        return false;
    }
    return true;
}

uint32_t gateway_rs485_uart_get_baud_rate(void)
{
    return current_baud_rate == 0U ? GATEWAY_RS485_BAUD_RATE : current_baud_rate;
}

uint32_t gateway_rs485_uart_get_actual_baud_rate(void)
{
    return current_actual_baud_rate;
}

uint32_t gateway_rs485_uart_get_rx_fifo_depth(void)
{
    return initialized ? Cy_SCB_GetFifoSize(CYBSP_RS485_UART_HW) : 0U;
}

uint32_t gateway_rs485_uart_get_last_tx_sync_budget_us(void)
{
    return last_tx_sync_budget_us;
}

uint32_t gateway_rs485_uart_rx_overflow_count(void)
{
    return rx_overflow_event_count;
}

bool gateway_rs485_uart_recover(void)
{
    if (!initialized) return gateway_rs485_uart_init();

    /* The caller must invoke this only between RTU transactions. Put the
     * transceiver in receive mode, tear down SCB state, then rebuild the same
     * UART configuration and IRQ binding. This is not a board/drive reset. */
    gateway_rs485_uart_abort();
    Cy_SCB_UART_Disable(CYBSP_RS485_UART_HW, &context);
    Cy_SCB_UART_DeInit(CYBSP_RS485_UART_HW);
    NVIC_DisableIRQ(CYBSP_RS485_UART_IRQ);
    NVIC_ClearPendingIRQ(CYBSP_RS485_UART_IRQ);
    initialized = false;
    return gateway_rs485_uart_init();
}

bool gateway_rs485_uart_start_tx(const uint8_t *data, size_t length)
{
    uint32_t interrupt_state;

    if (!initialized || !data || length == 0U || tx_active) return false;

    /* A new RTU request starts with no stale response bytes. ClearRxFifo is a
     * constant-time hardware operation; it does not wait for serial data. */
    Cy_SCB_UART_ClearRxFifo(CYBSP_RS485_UART_HW);
    Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW, 0U);
    Cy_GPIO_Write(DIR_CTRL_PORT, DIR_CTRL_PIN, 1U);
    tx_data = data;
    tx_length = length;
    tx_offset = 0U;

    /* Queue the initial FIFO chunk immediately. TX_DONE releases DE at the
     * physical final stop bit when the frame is fully queued. Arm that IRQ
     * before the optional wire-time poll so a higher-priority task cannot
     * leave DE asserted while a fast slave starts its reply. The short critical
     * section protects FIFO count, software offset and IRQ arming as one step;
     * it never spans the physical transmit interval. */
    interrupt_state = __get_PRIMASK();
    __disable_irq();
    tx_active = true;
    Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                            CY_SCB_UART_TX_INTR_MASK);
    tx_offset = (size_t)Cy_SCB_UART_PutArray(CYBSP_RS485_UART_HW,
                                             (void *)tx_data,
                                             (uint32_t)tx_length);
    if (tx_offset == tx_length) {
        last_tx_sync_budget_us = gateway_rs485_uart_tx_sync_budget_us(
            tx_length, current_actual_baud_rate);
        Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW,
                                  CY_SCB_UART_TX_DONE);
    } else {
        last_tx_sync_budget_us = 0U;
    }
    if ((interrupt_state & 1U) == 0U) __enable_irq();

    /* If the caller entered with PRIMASK set, leave TX_DONE armed and return;
     * never spin across wire time while the caller's interrupts stay masked. */
    if (tx_offset == tx_length && (interrupt_state & 1U) == 0U) {
        /* Poll physical completion against elapsed core cycles, not a loop
         * iteration count whose duration grows with function-call overhead.
         * TX_DONE is already armed, and release_tx() claims DE release once
         * if its ISR ran before this waiter resumed. */
        (void)wait_for_tx_complete_sync(last_tx_sync_budget_us);
    }
    return true;
}

void gateway_rs485_uart_service_tx(void)
{
    if (!initialized || !tx_active) return;

    /* One bounded FIFO-fill attempt per scheduler call. PutArray returns
     * immediately with the number accepted; remaining bytes wait for a later
     * tick instead of being handled by an inner polling loop. */
    if (tx_offset < tx_length) {
        const uint32_t interrupt_state = __get_PRIMASK();

        __disable_irq();
        /* A previous FIFO chunk may have raised TX_DONE while more software
         * bytes were pending. Clear that event before refilling, so a final
         * chunk that drains inside this section leaves its new event pending. */
        Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                                CY_SCB_UART_TX_DONE);
        const uint32_t written = Cy_SCB_UART_PutArray(
            CYBSP_RS485_UART_HW, (void *)&tx_data[tx_offset],
            (uint32_t)(tx_length - tx_offset));
        tx_offset += (size_t)written;

        /* Arm TX_DONE only after the complete software frame has entered the
         * FIFO. Otherwise a temporarily empty FIFO on a long frame could
         * release DE before the remaining bytes are queued. */
        if (tx_offset == tx_length) {
            Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW,
                                      CY_SCB_UART_TX_DONE);
        }
        if ((interrupt_state & 1U) == 0U) __enable_irq();
    }

    /* IsTxComplete includes both FIFO and shift register, so changing DE/RE
     * here cannot truncate the final stop bit. */
    if (tx_offset == tx_length && Cy_SCB_UART_IsTxComplete(CYBSP_RS485_UART_HW)) {
        rs485_release_tx(RS485_RELEASE_FALLBACK);
    }
}

bool gateway_rs485_uart_tx_complete(void)
{
    return initialized && !tx_active;
}

void gateway_rs485_uart_abort(void)
{
    if (!initialized) return;
    Cy_SCB_SetTxInterruptMask(CYBSP_RS485_UART_HW, 0U);
    Cy_SCB_ClearTxInterrupt(CYBSP_RS485_UART_HW,
                            CY_SCB_UART_TX_INTR_MASK);
    Cy_SCB_UART_ClearTxFifo(CYBSP_RS485_UART_HW);
    Cy_SCB_UART_ClearRxFifo(CYBSP_RS485_UART_HW);
    Cy_GPIO_Write(DIR_CTRL_PORT, DIR_CTRL_PIN, 0U);
    tx_active = false;
    tx_data = NULL;
    tx_length = 0U;
    tx_offset = 0U;
}

size_t gateway_rs485_uart_read_available(uint8_t *data, size_t capacity)
{
    size_t received = 0U;

    if (initialized && data && capacity != 0U) {
        const uint32_t available =
            Cy_SCB_UART_GetNumInRxFifo(CYBSP_RS485_UART_HW);
        const uint32_t take =
            (available < capacity) ? available : (uint32_t)capacity;
        if (take != 0U) {
            received = (size_t)Cy_SCB_UART_GetArray(
                CYBSP_RS485_UART_HW, data, take);
        }
    }

    /* The overflow bit is sticky and independent of RX FIFO contents. Sample
     * it on every drain call, including calls where no bytes are available. */
    if (initialized &&
        ((Cy_SCB_UART_GetRxFifoStatus(CYBSP_RS485_UART_HW) &
          CY_SCB_UART_RX_OVERFLOW) != 0U)) {
        ++rx_overflow_event_count;
        Cy_SCB_UART_ClearRxFifoStatus(CYBSP_RS485_UART_HW,
                                      CY_SCB_UART_RX_OVERFLOW);
    }

    return received;
}

uint32_t gateway_rs485_uart_tx_done_irq_count(void)
{
    return tx_done_irq_count;
}

uint32_t gateway_rs485_uart_tx_done_sync_count(void)
{
    return tx_done_sync_count;
}

uint32_t gateway_rs485_uart_tx_done_fallback_count(void)
{
    return tx_done_fallback_count;
}
