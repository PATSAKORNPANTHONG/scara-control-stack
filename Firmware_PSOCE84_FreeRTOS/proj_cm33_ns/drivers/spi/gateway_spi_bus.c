/*
 * Hybrid SCB11 transport dedicated to the W5500.
 *
 * Small register accesses use the PDL high-level interrupt transfer. Larger
 * socket payloads use paired TX/RX DataWire channels, with up to three chained
 * descriptors per direction because one PSoC DMA X-loop is limited to 256
 * elements. Software owns SCS in both paths, so a W5500 VDM header and its
 * payload always remain one uninterrupted SPI transaction.
 */
#include "gateway_spi_bus.h"
#include "cycfg_dmas.h"
#include "cycfg_peripherals.h"
#include "cycfg_pins.h"
#include "cy_dma.h"
#include "cy_scb_spi.h"
#include "cy_sysclk.h"
#include "cy_syslib.h"
#include "cy_sysint.h"
#include "gateway_config.h"

#define DMA_DESCRIPTOR_COUNT (3U)
#define DMA_DESCRIPTOR_BYTES (256U)
#define DMA_MAX_TRANSFER_BYTES (DMA_DESCRIPTOR_COUNT * DMA_DESCRIPTOR_BYTES)

static cy_stc_scb_spi_context_t context;
static volatile uint32_t transfer_event;
static volatile bool dma_tx_done;
static volatile bool dma_rx_done;
static volatile bool dma_fault;
static gateway_spi_result_t result;
static bool active;
static bool dma_active;
static bool dma_operational;
static uint32_t deadline_ms;
static uint32_t transfer_start_ms;
static uint32_t active_transfer_length;
static uint16_t active_transfer_address;
static uint8_t active_transfer_bsb;
static uint8_t active_transfer_write;
static volatile uint32_t transfer_callback_count;
static volatile uint32_t transfer_callback_events;
static bool initialized;
static gateway_spi_event_hook_t event_hook;
static void *event_hook_context;
static uint32_t spi_clock_hz;
static gateway_spi_diagnostics_t spi_diagnostics;

/* CM33 on PSoC E84 has no D-cache, so these ordinary SRAM descriptors and
 * buffers are coherent with DataWire. Keep descriptor alignment explicit for
 * the DMA engine and for portability to future device revisions. */
static CY_ALIGN(8) cy_stc_dma_descriptor_t tx_dma_descriptor[DMA_DESCRIPTOR_COUNT];
static CY_ALIGN(8) cy_stc_dma_descriptor_t rx_dma_descriptor[DMA_DESCRIPTOR_COUNT];

static bool time_reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

static void restore_interrupt_fifo_levels(void)
{
    Cy_SCB_SetRxFifoLevel(CYBSP_W5500_SPI_HW,
                          CYBSP_W5500_SPI_config.rxFifoTriggerLevel);
    Cy_SCB_SetTxFifoLevel(CYBSP_W5500_SPI_HW,
                          CYBSP_W5500_SPI_config.txFifoTriggerLevel);
}

static void stop_dma_transfer(void)
{
    /* Stop both request consumers before deasserting SCS.  Raising SCS before
     * clearing the SCB FIFOs terminates a partial W5500 frame immediately and
     * prevents stale bytes from being clocked into the next transaction. */
    Cy_DMA_Channel_Disable(CYBSP_W5500_SPI_TX_DMA_HW,
                           CYBSP_W5500_SPI_TX_DMA_CHANNEL);
    Cy_DMA_Channel_Disable(CYBSP_W5500_SPI_RX_DMA_HW,
                           CYBSP_W5500_SPI_RX_DMA_CHANNEL);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_TX_DMA_HW,
                                  CYBSP_W5500_SPI_TX_DMA_CHANNEL);
    Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_RX_DMA_HW,
                                  CYBSP_W5500_SPI_RX_DMA_CHANNEL);
    Cy_SCB_SPI_ClearTxFifo(CYBSP_W5500_SPI_HW);
    Cy_SCB_SPI_ClearRxFifo(CYBSP_W5500_SPI_HW);
    restore_interrupt_fifo_levels();
    dma_active = false;
}

static bool configure_dma_chain(cy_stc_dma_descriptor_t descriptor[],
                                uint8_t *memory,
                                volatile uint32_t const *fifo,
                                size_t length,
                                bool memory_is_source)
{
    size_t remaining = length;
    size_t offset = 0U;
    uint32_t index = 0U;
    void const *fifo_address = (void const *)(uintptr_t)fifo;

    while (remaining != 0U && index < DMA_DESCRIPTOR_COUNT) {
        uint32_t chunk = (uint32_t)(remaining > DMA_DESCRIPTOR_BYTES
                                        ? DMA_DESCRIPTOR_BYTES
                                        : remaining);
        if (memory_is_source) {
            Cy_DMA_Descriptor_SetSrcAddress(&descriptor[index],
                                            &memory[offset]);
            Cy_DMA_Descriptor_SetDstAddress(&descriptor[index],
                                            fifo_address);
        } else {
            Cy_DMA_Descriptor_SetSrcAddress(&descriptor[index],
                                            fifo_address);
            Cy_DMA_Descriptor_SetDstAddress(&descriptor[index],
                                            &memory[offset]);
        }
        Cy_DMA_Descriptor_SetXloopDataCount(&descriptor[index], chunk);
        remaining -= chunk;
        offset += chunk;
        Cy_DMA_Descriptor_SetNextDescriptor(
            &descriptor[index], remaining != 0U ? &descriptor[index + 1U] : NULL);
        Cy_DMA_Descriptor_SetChannelState(
            &descriptor[index], remaining != 0U ? CY_DMA_CHANNEL_ENABLED
                                                : CY_DMA_CHANNEL_DISABLED);
        ++index;
    }
    return remaining == 0U;
}

static void dma_tx_interrupt(void)
{
    cy_en_dma_intr_cause_t cause = Cy_DMA_Channel_GetStatus(
        CYBSP_W5500_SPI_TX_DMA_HW, CYBSP_W5500_SPI_TX_DMA_CHANNEL);
    spi_diagnostics.dma_last_tx_cause = (uint32_t)cause;
    Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_TX_DMA_HW,
                                  CYBSP_W5500_SPI_TX_DMA_CHANNEL);
    /* A final descriptor whose next pointer is intentionally NULL can report
     * CURR_PTR_NULL instead of COMPLETION. Infineon's official SCB SPI DMA
     * example treats both causes as successful TX termination. */
    if (cause == CY_DMA_INTR_CAUSE_COMPLETION ||
        cause == CY_DMA_INTR_CAUSE_CURR_PTR_NULL) {
        dma_tx_done = true;
    } else if (cause != CY_DMA_INTR_CAUSE_NO_INTR) {
        dma_fault = true;
    }
    if ((dma_tx_done || dma_fault) && event_hook != NULL)
        event_hook(event_hook_context);
}

static void dma_rx_interrupt(void)
{
    cy_en_dma_intr_cause_t cause = Cy_DMA_Channel_GetStatus(
        CYBSP_W5500_SPI_RX_DMA_HW, CYBSP_W5500_SPI_RX_DMA_CHANNEL);
    spi_diagnostics.dma_last_rx_cause = (uint32_t)cause;
    Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_RX_DMA_HW,
                                  CYBSP_W5500_SPI_RX_DMA_CHANNEL);
    if (cause == CY_DMA_INTR_CAUSE_COMPLETION ||
        cause == CY_DMA_INTR_CAUSE_CURR_PTR_NULL) {
        dma_rx_done = true;
    } else if (cause != CY_DMA_INTR_CAUSE_NO_INTR) {
        dma_fault = true;
    }
    /* RX completion means the final clocked byte has left the SCB FIFO. Wake
     * the communication task so it can release SCS without a 1 ms tick wait. */
    if ((dma_rx_done || dma_fault) && event_hook != NULL)
        event_hook(event_hook_context);
}

bool gateway_spi_bus_line_test(gateway_spi_line_test_t *test)
{
    if (!test || active || initialized) return false;

    /* The generated SCS mode is STRONG_IN_OFF.  That is correct for normal
     * output operation, but Cy_GPIO_Read() cannot then validate the pad.  Use
     * STRONG temporarily so both output and input buffers are enabled. */
    Cy_GPIO_SetHSIOM(SPI_SCS_PORT, SPI_SCS_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_GPIO_SetDrivemode(SPI_SCS_PORT, SPI_SCS_PIN, CY_GPIO_DM_STRONG);
    Cy_SysLib_DelayUs(10U);
    test->cs_high_level =
        (uint8_t)Cy_GPIO_Read(SPI_SCS_PORT, SPI_SCS_PIN);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 0U);
    Cy_SysLib_DelayUs(10U);
    test->cs_low_level =
        (uint8_t)Cy_GPIO_Read(SPI_SCS_PORT, SPI_SCS_PIN);

    /* Leave SCS high before checking that the W5500 releases MISO. */
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_SysLib_DelayUs(10U);

    Cy_GPIO_SetHSIOM(SPI_MISO_PORT, SPI_MISO_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(SPI_MISO_PORT, SPI_MISO_PIN, CY_GPIO_DM_PULLUP);
    Cy_SysLib_DelayUs(10U);
    test->miso_with_pull_up =
        (uint8_t)Cy_GPIO_Read(SPI_MISO_PORT, SPI_MISO_PIN);

    Cy_GPIO_SetDrivemode(SPI_MISO_PORT, SPI_MISO_PIN, CY_GPIO_DM_PULLDOWN);
    Cy_SysLib_DelayUs(10U);
    test->miso_with_pull_down =
        (uint8_t)Cy_GPIO_Read(SPI_MISO_PORT, SPI_MISO_PIN);

    /* Restore the generated SCB11 MISO routing before SPI initialization. */
    Cy_GPIO_SetDrivemode(SPI_MISO_PORT, SPI_MISO_PIN, SPI_MISO_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_MISO_PORT, SPI_MISO_PIN, SPI_MISO_HSIOM);

    /* Restore the generated output-only drive mode used during operation. */
    Cy_GPIO_SetDrivemode(SPI_SCS_PORT, SPI_SCS_PIN, SPI_SCS_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_SCS_PORT, SPI_SCS_PIN, HSIOM_SEL_GPIO);
    return true;
}

bool gateway_spi_bus_bitbang_version_test(uint8_t rx[4])
{
    static const uint8_t tx[4] = {0x00U, 0x39U, 0x00U, 0x00U};
    size_t byte_index;
    uint8_t bit_index;

    if (!rx || active || initialized) return false;

    /* W5500 supports SPI mode 0: MOSI is sampled on each rising SCLK edge and
     * MISO changes on the falling edge.  Use slow GPIO clocks here so this
     * test is independent of the SCB11 peripheral and its clock routing. */
    Cy_GPIO_SetHSIOM(SPI_SCS_PORT, SPI_SCS_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(SPI_SCLK_PORT, SPI_SCLK_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(SPI_MOSI_PORT, SPI_MOSI_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(SPI_MISO_PORT, SPI_MISO_PIN, HSIOM_SEL_GPIO);

    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_GPIO_Write(SPI_SCLK_PORT, SPI_SCLK_PIN, 0U);
    Cy_GPIO_Write(SPI_MOSI_PORT, SPI_MOSI_PIN, 0U);
    Cy_GPIO_SetDrivemode(SPI_SCS_PORT, SPI_SCS_PIN, CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetDrivemode(SPI_SCLK_PORT, SPI_SCLK_PIN, CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetDrivemode(SPI_MOSI_PORT, SPI_MOSI_PIN, CY_GPIO_DM_STRONG_IN_OFF);
    Cy_GPIO_SetDrivemode(SPI_MISO_PORT, SPI_MISO_PIN, CY_GPIO_DM_HIGHZ);

    Cy_SysLib_DelayUs(10U);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 0U);
    Cy_SysLib_DelayUs(10U);

    for (byte_index = 0U; byte_index < 4U; byte_index++) {
        uint8_t received = 0U;
        for (bit_index = 0U; bit_index < 8U; bit_index++) {
            uint8_t mask = (uint8_t)(0x80U >> bit_index);
            Cy_GPIO_Write(SPI_MOSI_PORT, SPI_MOSI_PIN,
                          (tx[byte_index] & mask) != 0U ? 1U : 0U);
            Cy_SysLib_DelayUs(2U);
            Cy_GPIO_Write(SPI_SCLK_PORT, SPI_SCLK_PIN, 1U);
            Cy_SysLib_DelayUs(2U);
            received = (uint8_t)((received << 1U) |
                       ((uint8_t)Cy_GPIO_Read(SPI_MISO_PORT, SPI_MISO_PIN) & 1U));
            Cy_GPIO_Write(SPI_SCLK_PORT, SPI_SCLK_PIN, 0U);
            Cy_SysLib_DelayUs(2U);
        }
        rx[byte_index] = received;
    }

    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    Cy_GPIO_Write(SPI_MOSI_PORT, SPI_MOSI_PIN, 0U);
    Cy_GPIO_Write(SPI_SCLK_PORT, SPI_SCLK_PIN, 0U);

    /* Restore the generated SCB pin routing before normal initialization. */
    Cy_GPIO_SetDrivemode(SPI_MISO_PORT, SPI_MISO_PIN, SPI_MISO_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_MISO_PORT, SPI_MISO_PIN, SPI_MISO_HSIOM);
    Cy_GPIO_SetDrivemode(SPI_MOSI_PORT, SPI_MOSI_PIN, SPI_MOSI_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_MOSI_PORT, SPI_MOSI_PIN, SPI_MOSI_HSIOM);
    Cy_GPIO_SetDrivemode(SPI_SCLK_PORT, SPI_SCLK_PIN, SPI_SCLK_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_SCLK_PORT, SPI_SCLK_PIN, SPI_SCLK_HSIOM);
    Cy_GPIO_SetDrivemode(SPI_SCS_PORT, SPI_SCS_PIN, SPI_SCS_DRIVEMODE);
    Cy_GPIO_SetHSIOM(SPI_SCS_PORT, SPI_SCS_PIN, HSIOM_SEL_GPIO);
    return true;
}

static void spi_interrupt(void)
{
    Cy_SCB_SPI_Interrupt(CYBSP_W5500_SPI_HW, &context);
}

static void spi_event(uint32_t event)
{
    transfer_event |= event;
    transfer_callback_count++;
    transfer_callback_events |= event;
    if ((event & (CY_SCB_SPI_TRANSFER_CMPLT_EVENT |
                  CY_SCB_SPI_TRANSFER_ERR_EVENT)) != 0U) {
        Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
        if (event_hook != NULL) event_hook(event_hook_context);
    }
}

static void capture_timeout_diagnostics(uint32_t now_ms)
{
    spi_diagnostics.last_timeout_length = active_transfer_length;
    spi_diagnostics.last_timeout_elapsed_ms = now_ms - transfer_start_ms;
    spi_diagnostics.last_timeout_callback_count = transfer_callback_count;
    spi_diagnostics.last_timeout_callback_events = transfer_callback_events;
    spi_diagnostics.last_timeout_transfer_event = transfer_event;
    spi_diagnostics.last_timeout_transfer_status = context.status;
    spi_diagnostics.last_timeout_tx_remaining = dma_active ? 0U
                                                            : context.txBufSize;
    spi_diagnostics.last_timeout_rx_remaining = dma_active ? 0U
                                                            : context.rxBufSize;
    spi_diagnostics.last_timeout_tx_fifo_count =
        Cy_SCB_GetNumInTxFifo(CYBSP_W5500_SPI_HW);
    spi_diagnostics.last_timeout_rx_fifo_count =
        Cy_SCB_GetNumInRxFifo(CYBSP_W5500_SPI_HW);
    spi_diagnostics.last_timeout_tx_fifo_status =
        Cy_SCB_SPI_GetTxFifoStatus(CYBSP_W5500_SPI_HW);
    spi_diagnostics.last_timeout_rx_fifo_status =
        Cy_SCB_SPI_GetRxFifoStatus(CYBSP_W5500_SPI_HW);
    spi_diagnostics.last_timeout_irq_pending =
        (uint32_t)NVIC_GetPendingIRQ(CYBSP_W5500_SPI_IRQ);
    spi_diagnostics.last_timeout_address = active_transfer_address;
    spi_diagnostics.last_timeout_bsb = active_transfer_bsb;
    spi_diagnostics.last_timeout_write = active_transfer_write;
    spi_diagnostics.last_timeout_dma = dma_active ? 1U : 0U;
}

void gateway_spi_bus_set_event_hook(gateway_spi_event_hook_t hook,
                                    void *hook_context)
{
    event_hook = hook;
    event_hook_context = hook_context;
}

uint32_t gateway_spi_bus_clock_hz(void)
{
    return spi_clock_hz;
}

bool gateway_spi_bus_dma_enabled(void)
{
    return initialized && dma_operational;
}

uint32_t gateway_spi_bus_dma_threshold(void)
{
    return GATEWAY_W5500_SPI_DMA_THRESHOLD;
}

void gateway_spi_bus_get_diagnostics(gateway_spi_diagnostics_t *diagnostics)
{
    if (diagnostics != NULL) *diagnostics = spi_diagnostics;
}

static bool initialize_dma(void)
{
    cy_stc_dma_descriptor_config_t tx_config =
        CYBSP_W5500_SPI_TX_DMA_Descriptor_0_config;
    cy_stc_dma_descriptor_config_t rx_config =
        CYBSP_W5500_SPI_RX_DMA_Descriptor_0_config;
    cy_stc_dma_channel_config_t tx_channel =
        CYBSP_W5500_SPI_TX_DMA_channelConfig;
    cy_stc_dma_channel_config_t rx_channel =
        CYBSP_W5500_SPI_RX_DMA_channelConfig;
    const cy_stc_sysint_t tx_interrupt_config = {
        .intrSrc = CYBSP_W5500_SPI_TX_DMA_IRQ,
        .intrPriority = 3U
    };
    const cy_stc_sysint_t rx_interrupt_config = {
        .intrSrc = CYBSP_W5500_SPI_RX_DMA_IRQ,
        .intrPriority = 3U
    };

    /* A chain interrupt is generated only after the last linked descriptor.
     * Individual descriptors are re-linked and resized for every transfer. */
    tx_config.interruptType = CY_DMA_DESCR_CHAIN;
    rx_config.interruptType = CY_DMA_DESCR_CHAIN;
    tx_config.xCount = 1U;
    rx_config.xCount = 1U;
    tx_config.nextDescriptor = NULL;
    rx_config.nextDescriptor = NULL;
    for (uint32_t index = 0U; index < DMA_DESCRIPTOR_COUNT; ++index) {
        if (CY_DMA_SUCCESS != Cy_DMA_Descriptor_Init(&tx_dma_descriptor[index],
                                                      &tx_config) ||
            CY_DMA_SUCCESS != Cy_DMA_Descriptor_Init(&rx_dma_descriptor[index],
                                                      &rx_config))
            return false;
    }

    tx_channel.descriptor = &tx_dma_descriptor[0];
    rx_channel.descriptor = &rx_dma_descriptor[0];
    if (CY_DMA_SUCCESS != Cy_DMA_Channel_Init(CYBSP_W5500_SPI_TX_DMA_HW,
                                               CYBSP_W5500_SPI_TX_DMA_CHANNEL,
                                               &tx_channel) ||
        CY_DMA_SUCCESS != Cy_DMA_Channel_Init(CYBSP_W5500_SPI_RX_DMA_HW,
                                               CYBSP_W5500_SPI_RX_DMA_CHANNEL,
                                               &rx_channel))
        return false;
    Cy_DMA_Channel_SetInterruptMask(CYBSP_W5500_SPI_TX_DMA_HW,
                                    CYBSP_W5500_SPI_TX_DMA_CHANNEL,
                                    CY_DMA_INTR_MASK);
    Cy_DMA_Channel_SetInterruptMask(CYBSP_W5500_SPI_RX_DMA_HW,
                                    CYBSP_W5500_SPI_RX_DMA_CHANNEL,
                                    CY_DMA_INTR_MASK);
    if (CY_SYSINT_SUCCESS != Cy_SysInt_Init(&tx_interrupt_config,
                                             dma_tx_interrupt) ||
        CY_SYSINT_SUCCESS != Cy_SysInt_Init(&rx_interrupt_config,
                                             dma_rx_interrupt))
        return false;
    NVIC_ClearPendingIRQ(CYBSP_W5500_SPI_TX_DMA_IRQ);
    NVIC_ClearPendingIRQ(CYBSP_W5500_SPI_RX_DMA_IRQ);
    NVIC_EnableIRQ(CYBSP_W5500_SPI_TX_DMA_IRQ);
    NVIC_EnableIRQ(CYBSP_W5500_SPI_RX_DMA_IRQ);
    Cy_DMA_Enable(CYBSP_W5500_SPI_TX_DMA_HW);
    return true;
}

bool gateway_spi_bus_init(void)
{
    const cy_stc_sysint_t interrupt_config = {
        .intrSrc = CYBSP_W5500_SPI_IRQ,
        .intrPriority = 3U
    };
    initialized = false;
    active = false;
    dma_active = false;
    dma_operational = false;
    dma_tx_done = false;
    dma_rx_done = false;
    dma_fault = false;
    result = GATEWAY_SPI_RESULT_NONE;
    transfer_event = 0U;
    transfer_start_ms = 0U;
    active_transfer_length = 0U;
    active_transfer_address = 0U;
    active_transfer_bsb = 0U;
    active_transfer_write = 0U;
    transfer_callback_count = 0U;
    transfer_callback_events = 0U;
    spi_clock_hz = 0U;
    spi_diagnostics = (gateway_spi_diagnostics_t){0};

    /* SPI_SCS is intentionally controlled by software so one W5500 VDM
     * header and its payload stay in a single transaction.  An older BSP
     * routing connected P17.7 to SCB11 SPI_SELECT1; in that configuration a
     * Cy_GPIO_Write only updates the GPIO data register and cannot drive the
     * physical pin.  Force the pin mux back to GPIO before the first CS write.
     * The source Device Configurator routing is corrected as well, while this
     * guard keeps existing generated BSP files safe until regeneration. */
    Cy_GPIO_SetHSIOM(SPI_SCS_PORT, SPI_SCS_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
    cy_stc_scb_spi_config_t spi_config = CYBSP_W5500_SPI_config;
    /* Return to the previously observed 25 MHz W5500 clock. */
    spi_config.oversample = 4U;
    if (CY_SCB_SPI_SUCCESS != Cy_SCB_SPI_Init(CYBSP_W5500_SPI_HW,
                                               &spi_config,
                                               &context))
        return false;
    if (CY_SYSINT_SUCCESS != Cy_SysInt_Init(&interrupt_config, spi_interrupt))
        return false;
    Cy_SCB_SPI_RegisterCallback(CYBSP_W5500_SPI_HW, spi_event, &context);
    NVIC_ClearPendingIRQ(CYBSP_W5500_SPI_IRQ);
    NVIC_EnableIRQ(CYBSP_W5500_SPI_IRQ);
    Cy_SCB_SPI_Enable(CYBSP_W5500_SPI_HW);
    if (GATEWAY_W5500_SPI_DMA_ENABLE != 0U) {
        if (!initialize_dma()) return false;
        dma_operational = true;
    }
    if (spi_config.oversample != 0U) {
        const uint32_t scb_input_hz = Cy_SysClk_PeriPclkGetFrequency(
            CYBSP_W5500_SPI_clock_ref.clk_dst,
            CYBSP_W5500_SPI_clock_ref.div_type,
            CYBSP_W5500_SPI_clock_ref.div_num);
        spi_clock_hz = scb_input_hz / spi_config.oversample;
    }
    initialized = true;
    return true;
}

bool gateway_spi_bus_busy(void)
{
    return active || result != GATEWAY_SPI_RESULT_NONE;
}

bool gateway_spi_bus_start_transfer(uint8_t *tx, uint8_t *rx, size_t length,
                                    uint32_t now_ms)
{
    bool use_dma;
    if (!initialized || gateway_spi_bus_busy() || !tx || !rx || length == 0U ||
        length > UINT32_MAX)
        return false;
    transfer_event = 0U;
    dma_tx_done = false;
    dma_rx_done = false;
    dma_fault = false;
    transfer_start_ms = now_ms;
    active_transfer_length = (uint32_t)length;
    active_transfer_address = (uint16_t)(((uint16_t)tx[0] << 8U) | tx[1]);
    active_transfer_bsb = (uint8_t)(tx[2] >> 3U);
    active_transfer_write = (uint8_t)((tx[2] & 0x04U) != 0U);
    transfer_callback_count = 0U;
    transfer_callback_events = 0U;
    use_dma = dma_operational &&
              length >= GATEWAY_W5500_SPI_DMA_THRESHOLD &&
              length <= DMA_MAX_TRANSFER_BYTES;

    if (use_dma) {
        if (!configure_dma_chain(tx_dma_descriptor, tx,
                                 &CYBSP_W5500_SPI_HW->TX_FIFO_WR,
                                 length, true) ||
            !configure_dma_chain(rx_dma_descriptor, rx,
                                 &CYBSP_W5500_SPI_HW->RX_FIFO_RD,
                                 length, false))
            return false;

        Cy_DMA_Channel_SetDescriptor(CYBSP_W5500_SPI_TX_DMA_HW,
                                     CYBSP_W5500_SPI_TX_DMA_CHANNEL,
                                     &tx_dma_descriptor[0]);
        Cy_DMA_Channel_SetDescriptor(CYBSP_W5500_SPI_RX_DMA_HW,
                                     CYBSP_W5500_SPI_RX_DMA_CHANNEL,
                                     &rx_dma_descriptor[0]);
        Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_TX_DMA_HW,
                                      CYBSP_W5500_SPI_TX_DMA_CHANNEL);
        Cy_DMA_Channel_ClearInterrupt(CYBSP_W5500_SPI_RX_DMA_HW,
                                      CYBSP_W5500_SPI_RX_DMA_CHANNEL);
        Cy_SCB_SPI_ClearTxFifo(CYBSP_W5500_SPI_HW);
        Cy_SCB_SPI_ClearRxFifo(CYBSP_W5500_SPI_HW);
        Cy_SCB_SPI_ClearTxFifoStatus(CYBSP_W5500_SPI_HW,
                                     CY_SCB_SPI_TX_INTR_MASK);
        Cy_SCB_SPI_ClearRxFifoStatus(CYBSP_W5500_SPI_HW,
                                     CY_SCB_SPI_RX_INTR_MASK);
        Cy_SCB_SetRxFifoLevel(CYBSP_W5500_SPI_HW, 0U);
        Cy_SCB_SetTxFifoLevel(CYBSP_W5500_SPI_HW, 63U);
        deadline_ms = now_ms + GATEWAY_SPI_TRANSFER_TIMEOUT_MS;
        dma_active = true;
        active = true;
        __DMB();

        /* RX must be armed before TX can generate the first SCLK. Assert SCS
         * only after RX is ready, then enable TX to start the transaction. */
        Cy_DMA_Channel_Enable(CYBSP_W5500_SPI_RX_DMA_HW,
                              CYBSP_W5500_SPI_RX_DMA_CHANNEL);
        Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 0U);
        Cy_DMA_Channel_Enable(CYBSP_W5500_SPI_TX_DMA_HW,
                              CYBSP_W5500_SPI_TX_DMA_CHANNEL);
        spi_diagnostics.dma_transfers++;
        spi_diagnostics.dma_bytes += (uint32_t)length;
        return true;
    } else {
        restore_interrupt_fifo_levels();
        Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 0U);
        if (CY_SCB_SPI_SUCCESS != Cy_SCB_SPI_Transfer(CYBSP_W5500_SPI_HW,
                                                      tx, rx, (uint32_t)length,
                                                      &context)) {
            Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
            return false;
        }
        spi_diagnostics.interrupt_transfers++;
        spi_diagnostics.interrupt_bytes += (uint32_t)length;
    }
    active = true;
    deadline_ms = now_ms + GATEWAY_SPI_TRANSFER_TIMEOUT_MS;
    return true;
}

void gateway_spi_bus_tick(uint32_t now_ms)
{
    uint32_t event;
    uint32_t status;
    if (!active) return;

    if (dma_active) {
        if (dma_fault) {
            stop_dma_transfer();
            dma_operational = false;
            active = false;
            result = GATEWAY_SPI_RESULT_ERROR;
            spi_diagnostics.dma_errors++;
            spi_diagnostics.dma_fallbacks++;
            return;
        }
        if (dma_tx_done && dma_rx_done &&
            Cy_SCB_SPI_IsTxComplete(CYBSP_W5500_SPI_HW)) {
            uint32_t fifo_errors =
                Cy_SCB_SPI_GetTxFifoStatus(CYBSP_W5500_SPI_HW) &
                    (CY_SCB_SPI_TX_OVERFLOW | CY_SCB_SPI_TX_UNDERFLOW);
            fifo_errors |=
                Cy_SCB_SPI_GetRxFifoStatus(CYBSP_W5500_SPI_HW) &
                    (CY_SCB_SPI_RX_OVERFLOW | CY_SCB_SPI_RX_UNDERFLOW);
            stop_dma_transfer();
            active = false;
            result = fifo_errors == 0U ? GATEWAY_SPI_RESULT_SUCCESS
                                       : GATEWAY_SPI_RESULT_ERROR;
            if (fifo_errors != 0U) {
                dma_operational = false;
                spi_diagnostics.dma_errors++;
                spi_diagnostics.dma_fallbacks++;
            }
            return;
        }
        if (time_reached(now_ms, deadline_ms)) {
            capture_timeout_diagnostics(now_ms);
            stop_dma_transfer();
            dma_operational = false;
            active = false;
            result = GATEWAY_SPI_RESULT_TIMEOUT;
            spi_diagnostics.dma_errors++;
            spi_diagnostics.dma_fallbacks++;
        }
        return;
    }

    event = transfer_event;
    if ((event & CY_SCB_SPI_TRANSFER_ERR_EVENT) != 0U) {
        Cy_SCB_SPI_AbortTransfer(CYBSP_W5500_SPI_HW, &context);
        Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
        active = false;
        result = GATEWAY_SPI_RESULT_ERROR;
        return;
    }
    if ((event & CY_SCB_SPI_TRANSFER_CMPLT_EVENT) != 0U) {
        status = Cy_SCB_SPI_GetTransferStatus(CYBSP_W5500_SPI_HW, &context);
        active = false;
        result = (status & (CY_SCB_SPI_TRANSFER_OVERFLOW |
                            CY_SCB_SPI_SLAVE_TRANSFER_ERR)) == 0U
                     ? GATEWAY_SPI_RESULT_SUCCESS
                     : GATEWAY_SPI_RESULT_ERROR;
        return;
    }
    if (time_reached(now_ms, deadline_ms)) {
        capture_timeout_diagnostics(now_ms);
        Cy_SCB_SPI_AbortTransfer(CYBSP_W5500_SPI_HW, &context);
        Cy_GPIO_Write(SPI_SCS_PORT, SPI_SCS_PIN, 1U);
        active = false;
        result = GATEWAY_SPI_RESULT_TIMEOUT;
    }
}

gateway_spi_result_t gateway_spi_bus_take_result(void)
{
    gateway_spi_result_t completed = result;
    result = GATEWAY_SPI_RESULT_NONE;
    return completed;
}
