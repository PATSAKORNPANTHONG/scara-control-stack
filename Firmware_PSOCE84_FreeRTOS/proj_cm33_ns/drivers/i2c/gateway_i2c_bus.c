/*
 * Interrupt-driven SCB I2C transport.
 *
 * Infineon's PDL documents Cy_SCB_I2C_MasterRead/Write as non-blocking
 * high-level calls. Cy_SCB_I2C_Interrupt advances each transfer from the SCB
 * interrupt; the foreground tick only handles phase changes and deadlines.
 */
#include "gateway_i2c_bus.h"
#include "cycfg_peripherals.h"
#include "cycfg_pins.h"
#include "cy_scb_i2c.h"
#include "cy_sysint.h"
#include "cy_syslib.h"
#include "gateway_config.h"
#include <string.h>

#define I2C_TX_BUFFER_SIZE (16U)

typedef enum {
    I2C_PHASE_IDLE = 0,
    I2C_PHASE_WRITE,
    I2C_PHASE_REGISTER_POINTER,
    I2C_PHASE_READ,
    I2C_PHASE_ABORTING
} i2c_phase_t;

static cy_stc_scb_i2c_context_t context;
static cy_stc_scb_i2c_master_xfer_config_t transfer;
static uint8_t tx_buffer[I2C_TX_BUFFER_SIZE];
static uint8_t *pending_read_buffer;
static size_t pending_read_length;
static uint8_t pending_address;
static volatile uint32_t transfer_events;
static i2c_phase_t phase;
static gateway_i2c_result_t result;
static uint32_t deadline_ms;
static bool initialized;
static gateway_i2c_result_t recovery_result;
static uint32_t last_error_events;
static uint32_t last_error_status;
static gateway_i2c_event_hook_t event_hook;
static void *event_hook_context;

static bool time_reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

static void i2c_interrupt(void)
{
    Cy_SCB_I2C_Interrupt(CYBSP_FIELD_I2C_HW, &context);
}

static void i2c_event(uint32_t event)
{
    transfer_events |= event;
    if (event_hook != NULL) event_hook(event_hook_context);
}

static bool start_transfer(bool read, uint8_t address, uint8_t *buffer,
                           size_t length, bool pending)
{
    cy_en_scb_i2c_status_t status;
    transfer.slaveAddress = address;
    transfer.buffer = buffer;
    transfer.bufferSize = (uint32_t)length;
    transfer.xferPending = pending;
    transfer_events = 0U;
    status = read ? Cy_SCB_I2C_MasterRead(CYBSP_FIELD_I2C_HW, &transfer, &context)
                  : Cy_SCB_I2C_MasterWrite(CYBSP_FIELD_I2C_HW, &transfer, &context);
    return status == CY_SCB_I2C_SUCCESS;
}

static void begin_recovery(gateway_i2c_result_t cause, uint32_t now_ms,
                           uint32_t events, uint32_t status)
{
    last_error_events = events;
    last_error_status = status;
    if (phase == I2C_PHASE_READ)
        Cy_SCB_I2C_MasterAbortRead(CYBSP_FIELD_I2C_HW, &context);
    else
        Cy_SCB_I2C_MasterAbortWrite(CYBSP_FIELD_I2C_HW, &context);
    recovery_result = cause;
    deadline_ms = now_ms + GATEWAY_I2C_RECOVERY_TIMEOUT_MS;
    phase = I2C_PHASE_ABORTING;
}

static void finish_recovery(void)
{
    /* UM10204 bus-clear procedure: release SDA and clock SCL up to nine
     * times, then generate STOP. This is a rare fault path and is deliberately
     * bounded to well below 200 us; normal transfers remain interrupt driven. */
    NVIC_DisableIRQ(CYBSP_FIELD_I2C_IRQ);
    Cy_SCB_I2C_Disable(CYBSP_FIELD_I2C_HW, &context);

    Cy_GPIO_SetHSIOM(I2C_SCL_PORT, I2C_SCL_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetHSIOM(I2C_SDA_PORT, I2C_SDA_PIN, HSIOM_SEL_GPIO);
    Cy_GPIO_SetDrivemode(I2C_SCL_PORT, I2C_SCL_PIN, CY_GPIO_DM_OD_DRIVESLOW);
    Cy_GPIO_SetDrivemode(I2C_SDA_PORT, I2C_SDA_PIN, CY_GPIO_DM_OD_DRIVESLOW);
    Cy_GPIO_Write(I2C_SDA_PORT, I2C_SDA_PIN, 1U);
    Cy_GPIO_Write(I2C_SCL_PORT, I2C_SCL_PIN, 1U);
    Cy_SysLib_DelayUs(5U);
    for (uint8_t pulse = 0U;
         pulse < 9U && Cy_GPIO_Read(I2C_SDA_PORT, I2C_SDA_PIN) == 0U;
         ++pulse) {
        Cy_GPIO_Write(I2C_SCL_PORT, I2C_SCL_PIN, 0U);
        Cy_SysLib_DelayUs(5U);
        Cy_GPIO_Write(I2C_SCL_PORT, I2C_SCL_PIN, 1U);
        Cy_SysLib_DelayUs(5U);
    }
    Cy_GPIO_Write(I2C_SDA_PORT, I2C_SDA_PIN, 0U);
    Cy_SysLib_DelayUs(5U);
    Cy_GPIO_Write(I2C_SCL_PORT, I2C_SCL_PIN, 1U);
    Cy_SysLib_DelayUs(5U);
    Cy_GPIO_Write(I2C_SDA_PORT, I2C_SDA_PIN, 1U);
    Cy_SysLib_DelayUs(5U);

    Cy_GPIO_SetHSIOM(I2C_SCL_PORT, I2C_SCL_PIN, I2C_SCL_HSIOM);
    Cy_GPIO_SetHSIOM(I2C_SDA_PORT, I2C_SDA_PIN, I2C_SDA_HSIOM);
    Cy_GPIO_SetDrivemode(I2C_SCL_PORT, I2C_SCL_PIN, I2C_SCL_DRIVEMODE);
    Cy_GPIO_SetDrivemode(I2C_SDA_PORT, I2C_SDA_PIN, I2C_SDA_DRIVEMODE);
    Cy_SCB_I2C_Enable(CYBSP_FIELD_I2C_HW);
    NVIC_ClearPendingIRQ(CYBSP_FIELD_I2C_IRQ);
    NVIC_EnableIRQ(CYBSP_FIELD_I2C_IRQ);
    phase = I2C_PHASE_IDLE;
    result = recovery_result;
}

bool gateway_i2c_bus_init(void)
{
    const cy_stc_sysint_t interrupt_config = {
        .intrSrc = CYBSP_FIELD_I2C_IRQ,
        .intrPriority = 3U
    };
    initialized = false;
    phase = I2C_PHASE_IDLE;
    result = GATEWAY_I2C_RESULT_NONE;
    transfer_events = 0U;
    last_error_events = 0U;
    last_error_status = 0U;
    if (CY_SCB_I2C_SUCCESS != Cy_SCB_I2C_Init(CYBSP_FIELD_I2C_HW,
                                               &CYBSP_FIELD_I2C_config,
                                               &context))
        return false;
    if (CY_SYSINT_SUCCESS != Cy_SysInt_Init(&interrupt_config, i2c_interrupt))
        return false;
    Cy_SCB_I2C_RegisterEventCallback(CYBSP_FIELD_I2C_HW, i2c_event, &context);
    NVIC_ClearPendingIRQ(CYBSP_FIELD_I2C_IRQ);
    NVIC_EnableIRQ(CYBSP_FIELD_I2C_IRQ);
    Cy_SCB_I2C_Enable(CYBSP_FIELD_I2C_HW);
    initialized = true;
    return true;
}

void gateway_i2c_bus_set_event_hook(gateway_i2c_event_hook_t hook,
                                    void *hook_context)
{
    event_hook = hook;
    event_hook_context = hook_context;
}

bool gateway_i2c_bus_busy(void)
{
    return phase != I2C_PHASE_IDLE || result != GATEWAY_I2C_RESULT_NONE;
}

bool gateway_i2c_bus_start_write(uint8_t address, const uint8_t *data,
                                 size_t length, uint32_t now_ms)
{
    if (!initialized || gateway_i2c_bus_busy() || !data || length == 0U || length > sizeof(tx_buffer))
        return false;
    memcpy(tx_buffer, data, length);
    if (!start_transfer(false, address, tx_buffer, length, false)) return false;
    phase = I2C_PHASE_WRITE;
    deadline_ms = now_ms + GATEWAY_I2C_TIMEOUT_MS;
    return true;
}

bool gateway_i2c_bus_start_read(uint8_t address, uint8_t *data,
                                size_t length, uint32_t now_ms)
{
    if (!initialized || gateway_i2c_bus_busy() || !data || length == 0U) return false;
    if (!start_transfer(true, address, data, length, false)) return false;
    phase = I2C_PHASE_READ;
    deadline_ms = now_ms + GATEWAY_I2C_TIMEOUT_MS;
    return true;
}

bool gateway_i2c_bus_start_read_register(uint8_t address, uint8_t reg,
                                         uint8_t *data, size_t length,
                                         uint32_t now_ms)
{
    if (!initialized || gateway_i2c_bus_busy() || !data || length == 0U) return false;
    tx_buffer[0] = reg;
    pending_address = address;
    pending_read_buffer = data;
    pending_read_length = length;
    if (!start_transfer(false, address, tx_buffer, 1U, true)) return false;
    phase = I2C_PHASE_REGISTER_POINTER;
    deadline_ms = now_ms + GATEWAY_I2C_TIMEOUT_MS;
    return true;
}

void gateway_i2c_bus_tick(uint32_t now_ms)
{
    uint32_t events;
    uint32_t status;
    if (phase == I2C_PHASE_IDLE) return;
    if (phase == I2C_PHASE_ABORTING) {
        status = Cy_SCB_I2C_MasterGetStatus(CYBSP_FIELD_I2C_HW, &context);
        if ((status & CY_SCB_I2C_MASTER_BUSY) == 0U ||
            time_reached(now_ms, deadline_ms))
            finish_recovery();
        return;
    }
    events = transfer_events;
    status = Cy_SCB_I2C_MasterGetStatus(CYBSP_FIELD_I2C_HW, &context);
    /* A NAK can produce MASTER_ERR_EVENT without a WR/RD complete event.
     * Check errors first so the fault is reported immediately instead of
     * waiting until the software deadline and mislabelling it timeout. */
    if ((events & CY_SCB_I2C_MASTER_ERR_EVENT) != 0U ||
        (status & CY_SCB_I2C_MASTER_ERR) != 0U) {
        begin_recovery(GATEWAY_I2C_RESULT_ERROR, now_ms, events, status);
        return;
    }
    if ((events & (CY_SCB_I2C_MASTER_WR_CMPLT_EVENT |
                   CY_SCB_I2C_MASTER_RD_CMPLT_EVENT)) == 0U) {
        if (time_reached(now_ms, deadline_ms)) {
            begin_recovery(GATEWAY_I2C_RESULT_TIMEOUT, now_ms, events, status);
        }
        return;
    }
    if (phase == I2C_PHASE_REGISTER_POINTER) {
        if (!start_transfer(true, pending_address, pending_read_buffer,
                            pending_read_length, false)) {
            begin_recovery(GATEWAY_I2C_RESULT_ERROR, now_ms, events, status);
            return;
        }
        phase = I2C_PHASE_READ;
        deadline_ms = now_ms + GATEWAY_I2C_TIMEOUT_MS;
        return;
    }
    phase = I2C_PHASE_IDLE;
    result = GATEWAY_I2C_RESULT_SUCCESS;
}

gateway_i2c_result_t gateway_i2c_bus_take_result(void)
{
    gateway_i2c_result_t completed = result;
    result = GATEWAY_I2C_RESULT_NONE;
    return completed;
}

uint32_t gateway_i2c_bus_last_error_events(void) { return last_error_events; }
uint32_t gateway_i2c_bus_last_error_status(void) { return last_error_status; }
