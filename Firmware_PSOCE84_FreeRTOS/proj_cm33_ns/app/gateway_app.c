/*
 * Application coordinator.  This module does not implement a peripheral
 * protocol itself; it coordinates owner tasks and elapsed-time safety policy.
 */
#include <stdbool.h>
#include <string.h>
#include "retarget_io_init.h"
#include <stdio.h>
#include "gateway_app.h"
#include "gateway_di_identity.h"
#include "gateway_di_stop.h"
#include "board_safe_state.h"
#include "board_watchdog.h"
#include "gateway_i2c_bus.h"
#include "gateway_spi_bus.h"
#include "gateway_rs485_uart.h"
#include "gateway_rs485_uart_timing.h"
#include "gateway_pulse_output.h"
#include "w5500_manager.h"
#include "modbus_tcp_server.h"
#include "telemetry_stream.h"
#include "lan_relay_service.h"
#include "io_cache.h"
#include "gateway_config.h"
#include "field_i2c_service.h"
#include "gateway_io_map.h"
#include "modbus_rtu_bridge.h"
#include "mks_motion_coordinator.h"
#include "gateway_rtos.h"
#include "cy_syslib.h"
#if defined(GATEWAY_USE_FREERTOS)
#include "FreeRTOS.h"
#include "task.h"
#endif

#define APP_STATUS_SAFE          (1U << 0)
#define APP_STATUS_I2C_INIT_FAIL (1U << 1)
#define APP_STATUS_SPI_INIT_FAIL (1U << 2)
#define APP_STATUS_UART_INIT_FAIL (1U << 3)
#define APP_STATUS_PULSE_INIT_FAIL (1U << 4)

static uint32_t uptime_ms;
static uint32_t last_plc_activity_ms;
static bool safe_latched;
static gateway_di_stop_t di_stop_state;
static uint16_t di_cached_inputs;
static uint16_t di_cached_status;
static uint32_t di_cached_acquisition_ms;
static bool di_cached_sample_valid;
static bool plc_status_publish_pending;
/* Brief reservation that linearizes opaque transparent RTU start against the
 * watchdog SAFE transition. Opaque PDUs never update last_plc_activity_ms. */
static bool opaque_plc_tx_reserved;
/* Set after the SAFE RAM image, communication SAFE dispatch and enabled field
 * output safety work complete. I2C AO confirmation comes from the field task. */
static bool safe_transition_applied;
static bool i2c_ready;
static bool spi_ready;
static bool uart_ready;
static uint16_t peripheral_faults;
static volatile bool field_safe_requested;
static bool field_safe_dispatched;
static bool field_safe_applied;
static volatile bool communication_safe_requested;
#if GATEWAY_W5500_DIAGNOSTICS
static volatile uint32_t plc_timeout_detect_ms;
static volatile uint32_t plc_timeout_last_activity_ms;
static volatile uint32_t plc_timeout_age_ms;
#endif
static uint32_t last_bringup_publish_ms;
static uint32_t last_field_housekeeping_ms;
static uint16_t last_stop_masks;
static bool stop_masks_published;
static bool last_emergency_status_latched;
static uint8_t last_network_online;

/* Caller holds the app-state critical section. */
static void update_safe_transition_applied_locked(void)
{
    safe_transition_applied = safe_latched && field_safe_applied &&
                              !field_safe_requested &&
                              !communication_safe_requested;
}

static uint32_t watchdog_now_ms(void)
{
#if defined(GATEWAY_USE_FREERTOS)
    /* gateway_rtos.c uses this same 1 kHz, 32-bit RTOS tick for run_at(). */
    return (uint32_t)xTaskGetTickCount();
#else
    return uptime_ms;
#endif
}

static void update_gateway_status(bool safe, bool emergency_latched)
{
    gateway_io_map_set_gateway_status((uint16_t)(peripheral_faults |
        (safe ? APP_STATUS_SAFE : 0U) |
        GATEWAY_STATUS_EMERGENCY_STATUS_SUPPORTED |
        (emergency_latched ? GATEWAY_STATUS_EMERGENCY_LATCHED : 0U)));
}

void gateway_app_init(void)
{
    gateway_spi_line_test_t spi_line_test;

    /* Initialize safety first so outputs have a known state during bring-up. */
    board_safe_state_init();
#if GATEWAY_W5500_DIAGNOSTICS
    printf("[DIAG] W5500/Modbus event logs enabled; PLC watchdog=%u ms; "
           "Modbus summary=1 s; revision=feedback-age-v2/logger-fairness-v1/home-trace-v1\r\n",
           (unsigned int)GATEWAY_PLC_TIMEOUT_MS);
#endif
    if (gateway_spi_bus_line_test(&spi_line_test)) {
        printf("[W5500] line test: CS(high)=%u CS(low)=%u "
               "MISO(pull-up)=%u MISO(pull-down)=%u expected=1,0,1,0\r\n",
               (unsigned int)spi_line_test.cs_high_level,
               (unsigned int)spi_line_test.cs_low_level,
               (unsigned int)spi_line_test.miso_with_pull_up,
               (unsigned int)spi_line_test.miso_with_pull_down);
    } else {
        printf("[W5500] line test could not run\r\n");
    }

    /* Do not reset or probe W5500 here: its external/module supply can start
     * later than the CPU.  The asynchronous manager releases RSTn, waits for
     * the first valid VERSIONR response, and only then performs reset/config. */
    if (!board_watchdog_init()) handle_app_error();
    io_cache_init();
    gateway_io_map_init();
    {
        const gateway_di_identity_t identity = gateway_di_identity_get();
        gateway_io_map_set_di_boot_identity(identity.nonce, identity.valid);
    }
    mks_motion_coordinator_init();
    gateway_io_map_set_boot_diagnostics(board_watchdog_last_reset_reason(),
                                        (uint16_t)board_watchdog_timeout_ms());
    peripheral_faults = 0U;
    i2c_ready = gateway_i2c_bus_init();
    if (!i2c_ready) {
        io_cache_note_i2c_error();
        peripheral_faults |= APP_STATUS_I2C_INIT_FAIL;
    }
    /* Fixed-address discovery and device configuration now advance one
     * interrupt-driven transaction at a time inside field_i2c_service_tick. */
    field_i2c_service_init();
    spi_ready = gateway_spi_bus_init();
    if (!spi_ready) {
        io_cache_note_spi_error();
        peripheral_faults |= APP_STATUS_SPI_INIT_FAIL;
    } else {
        printf("[W5500] SCB11 SPI actual SCLK=%lu Hz, hybrid DMA=%u, "
               "threshold=%lu bytes, DW0 TX/RX channels=2/3\r\n",
               (unsigned long)gateway_spi_bus_clock_hz(),
               gateway_spi_bus_dma_enabled() ? 1U : 0U,
               (unsigned long)gateway_spi_bus_dma_threshold());
    }
    uart_ready = gateway_rs485_uart_init();
    if (!uart_ready) {
        io_cache_note_uart_error();
        peripheral_faults |= APP_STATUS_UART_INIT_FAIL;
    } else {
        const uint32_t actual_baud = gateway_rs485_uart_get_actual_baud_rate();
        printf("[RS485] requested_baud=%lu actual_baud=%lu 8N1 "
               "rx_fifo_depth=%lu tx_sync_8B_us=%lu tx_sync_17B_us=%lu "
               "(0=IRQ; DE released by physical TX_DONE)\r\n",
               (unsigned long)gateway_rs485_uart_get_baud_rate(),
               (unsigned long)actual_baud,
               (unsigned long)gateway_rs485_uart_get_rx_fifo_depth(),
               (unsigned long)gateway_rs485_uart_tx_sync_budget_us(8U, actual_baud),
               (unsigned long)gateway_rs485_uart_tx_sync_budget_us(17U, actual_baud));
    }
    if (!gateway_pulse_output_init()) {
        peripheral_faults |= APP_STATUS_PULSE_INIT_FAIL;
        printf("[PULSE] one or more TCPWM channels failed to initialize\r\n");
    } else {
        printf("[PULSE] channels 1..3 ready; clocks=%lu,%lu,%lu Hz, "
               "range=20000..50000 Hz\r\n",
               (unsigned long)gateway_pulse_output_clock_hz(0U),
               (unsigned long)gateway_pulse_output_clock_hz(1U),
               (unsigned long)gateway_pulse_output_clock_hz(2U));
    }
    if (spi_ready) (void)w5500_manager_init();
    io_cache_set_w5500(0U); /* reset/configuration continues asynchronously */
    modbus_tcp_server_init();
    telemetry_stream_init();
    lan_relay_service_init();
    last_plc_activity_ms = 0U;
    uptime_ms = 0U;
    safe_latched = false;
    gateway_di_stop_init(&di_stop_state);
    di_cached_inputs = 0U;
    di_cached_status = GATEWAY_STATUS_STALE;
    di_cached_acquisition_ms = 0U;
    di_cached_sample_valid = false;
    plc_status_publish_pending = false;
    opaque_plc_tx_reserved = false;
    safe_transition_applied = false;
    field_safe_requested = false;
    field_safe_dispatched = false;
    field_safe_applied = false;
    communication_safe_requested = false;
    last_bringup_publish_ms = 0U;
    last_field_housekeeping_ms = UINT32_MAX;
    stop_masks_published = false;
    last_stop_masks = 0U;
    last_network_online = 0U;
    last_emergency_status_latched = false;
    update_gateway_status(true, last_emergency_status_latched);
}

void gateway_app_run_1ms(void)
{
    gateway_app_run_at(uptime_ms + 1U);
}

void gateway_app_run_at(uint32_t now_ms)
{
    uint32_t activity_age;
    uint32_t elapsed_ms;
    uint32_t di_acquisition_time_ms = 0U;
    uint16_t di_inputs = 0U;
    uint16_t di_status = GATEWAY_STATUS_STALE;
    bool di_sample_fresh;
    bool apply_safe = false;
    bool publish_activity_status = false;
    bool publish_emergency_status = false;
    bool gateway_safe;
    bool emergency_latched;

    /* The stop source shares the 1 kHz RTOS epoch with this supervisor. Do
     * not trust the status bit alone: a producer that stalls after a valid
     * sample must fail closed once the acquisition timestamp ages out. */
    switch (gateway_io_map_try_get_di_sample(
                &di_inputs, &di_status, &di_acquisition_time_ms)) {
    case GATEWAY_DI_SAMPLE_AVAILABLE:
        di_cached_inputs = di_inputs;
        di_cached_status = di_status;
        di_cached_acquisition_ms = di_acquisition_time_ms;
        di_cached_sample_valid = true;
        break;
    case GATEWAY_DI_SAMPLE_BUSY:
        /* A short map-lock collision does not mean the input changed. Keep
         * using only the last coherent acquisition until its age expires. */
        di_inputs = di_cached_inputs;
        di_status = di_cached_status;
        di_acquisition_time_ms = di_cached_acquisition_ms;
        break;
    case GATEWAY_DI_SAMPLE_UNAVAILABLE:
    default:
        di_cached_sample_valid = false;
        break;
    }
    di_sample_fresh = di_cached_sample_valid &&
        ((di_status & (GATEWAY_STATUS_VALID | GATEWAY_STATUS_STALE)) ==
         GATEWAY_STATUS_VALID) &&
        ((uint32_t)(now_ms - di_acquisition_time_ms) <=
         GATEWAY_SOFTWARE_STOP_DI_MAX_AGE_MS);

    /* Process elapsed time once even after a delayed supervisor wake-up. */
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    elapsed_ms = now_ms - uptime_ms;
    uptime_ms = now_ms;
    activity_age = uptime_ms - last_plc_activity_ms;
    (void)gateway_di_stop_update(&di_stop_state, di_sample_fresh, di_inputs);
    if (activity_age >= GATEWAY_PLC_TIMEOUT_MS) {
        if (!safe_latched && !opaque_plc_tx_reserved) {
            safe_latched = true;
            safe_transition_applied = false;
            plc_status_publish_pending = false;
            apply_safe = true;
#if GATEWAY_W5500_DIAGNOSTICS
            plc_timeout_detect_ms = uptime_ms;
            plc_timeout_last_activity_ms = last_plc_activity_ms;
            plc_timeout_age_ms = activity_age;
#endif
        }
    } else if (gateway_di_stop_is_ready(&di_stop_state) &&
               !field_safe_requested && !communication_safe_requested) {
        safe_latched = false;
        safe_transition_applied = false;
        if (plc_status_publish_pending) {
            plc_status_publish_pending = false;
            publish_activity_status = true;
        }
    }
    /* The supplemental input stop is independent of the PLC watchdog lease.
     * It shares the existing output-safe and MKS emergency-stop path, but its
     * latch cannot be recovered by PLC traffic. Preserve an already-reserved
     * opaque RTU start's ordering; the next supervisor pass applies SAFE. */
    if (gateway_di_stop_is_latched(&di_stop_state) && !safe_latched &&
        !opaque_plc_tx_reserved) {
        safe_latched = true;
        safe_transition_applied = false;
        plc_status_publish_pending = false;
        apply_safe = true;
    }
    gateway_safe = safe_latched;
    emergency_latched = gateway_di_stop_is_latched(&di_stop_state);
    if (emergency_latched != last_emergency_status_latched) {
        last_emergency_status_latched = emergency_latched;
        publish_emergency_status = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif

    gateway_io_map_advance_time(elapsed_ms,
        (uint16_t)(activity_age > 65535U ? 65535U : activity_age));
    io_cache_set_uptime(uptime_ms);
    if (apply_safe) {
            gateway_io_map_apply_safe();
#if defined(GATEWAY_USE_FREERTOS)
            taskENTER_CRITICAL();
#endif
            field_safe_requested = true;
            field_safe_dispatched = false;
            field_safe_applied = false;
            communication_safe_requested = true;
            safe_transition_applied = false;
#if defined(GATEWAY_USE_FREERTOS)
            taskEXIT_CRITICAL();
#endif
            io_cache_set_safe(1U);
            update_gateway_status(gateway_safe, emergency_latched);
    } else if (publish_activity_status) {
        io_cache_set_safe(0U);
        update_gateway_status(gateway_safe, emergency_latched);
    } else if (publish_emergency_status) {
        update_gateway_status(gateway_safe, emergency_latched);
    }
}

bool gateway_app_poll_field_i2c(uint32_t now_ms)
{
    bool apply_safe = false;
    bool advanced;

#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    if (field_safe_requested && !field_safe_dispatched) {
        apply_safe = true;
        field_safe_dispatched = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    if (apply_safe) {
        gateway_pulse_output_apply_safe();
        field_i2c_service_apply_safe();
    }

    /* This function is owned exclusively by the FreeRTOS field-I/O task. */
    advanced = i2c_ready && field_i2c_service_step(now_ms);
    if (i2c_ready && field_i2c_service_safe_applied()) {
#if defined(GATEWAY_USE_FREERTOS)
        taskENTER_CRITICAL();
#endif
        if (field_safe_requested && field_safe_dispatched) {
            field_safe_requested = false;
            field_safe_dispatched = false;
            field_safe_applied = true;
            update_safe_transition_applied_locked();
        }
#if defined(GATEWAY_USE_FREERTOS)
        taskEXIT_CRITICAL();
#endif
    }
    return advanced;
}

void gateway_app_poll_field_housekeeping(uint32_t now_ms)
{
    static uint8_t published_ready_mask;
    static bool ready_mask_published;
    uint8_t ready_mask;

    if (now_ms == last_field_housekeeping_ms) return;
    last_field_housekeeping_ms = now_ms;

    ready_mask = field_i2c_service_ready_mask();
    if (!ready_mask_published || ready_mask != published_ready_mask) {
        published_ready_mask = ready_mask;
        ready_mask_published = true;
        gateway_io_map_set_i2c_ready_mask(ready_mask);
    }
    gateway_pulse_output_poll();
}

void gateway_app_poll_field_io(uint32_t now_ms)
{
    gateway_app_poll_field_i2c(now_ms);
    gateway_app_poll_field_housekeeping(now_ms);
}

void gateway_app_poll_communication(uint32_t now_ms)
{
    bool apply_safe = false;
    uint8_t online;
    uint8_t stop_success;
    uint8_t stop_failure;
    uint16_t stop_masks;
#if GATEWAY_W5500_DIAGNOSTICS
    uint32_t timeout_detect_ms = 0U;
    uint32_t timeout_last_activity_ms = 0U;
    uint32_t timeout_age_ms = 0U;
#endif

#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    if (communication_safe_requested) {
        apply_safe = true;
#if GATEWAY_W5500_DIAGNOSTICS
        timeout_detect_ms = plc_timeout_detect_ms;
        timeout_last_activity_ms = plc_timeout_last_activity_ms;
        timeout_age_ms = plc_timeout_age_ms;
#endif
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    if (apply_safe) {
#if GATEWAY_W5500_DIAGNOSTICS
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.event = GATEWAY_DIAG_EVENT_PLC_WD_EXPIRED;
        record.observed_ms = now_ms;
        record.detail_a = timeout_detect_ms;
        record.detail_b = now_ms;
        record.detail_c = timeout_age_ms;
        record.detail_d = timeout_last_activity_ms;
        record.detail_e = GATEWAY_PLC_TIMEOUT_MS;
        record.detail_clients = w5500_manager_modbus_client_count();
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
#endif
        /* Latch a board-wide OFF even when the requested DO image is already
         * zero. If the relay link is down it is delivered on reconnection. */
        lan_relay_service_request_close_all();
        modbus_tcp_server_enter_safe_state();
#if GATEWAY_W5500_DIAGNOSTICS
        {
            gateway_timing_diagnostic_t record;
            memset(&record, 0, sizeof(record));
            record.event = GATEWAY_DIAG_EVENT_PLC_WD_SAFE_APPLIED;
            record.detail_a = modbus_tcp_server_safe_disconnect_count();
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);
        }
#endif
        mks_motion_coordinator_apply_safe();
        modbus_rtu_bridge_request_mks_emergency_stop();
#if defined(GATEWAY_USE_FREERTOS)
        taskENTER_CRITICAL();
#endif
        communication_safe_requested = false;
        update_safe_transition_applied_locked();
#if defined(GATEWAY_USE_FREERTOS)
        taskEXIT_CRITICAL();
#endif
    }

    /* W5500 and Modbus TCP share one owner task; RTU advances here too so a
     * TCP request and its serial response cannot race across two tasks. */
    if (spi_ready) w5500_manager_tick(now_ms);
    /* Publish connection-generation loss before admitting any DO writes.
     * Commands accepted below are transported on the next cooperative pass. */
    lan_relay_service_tick(now_ms);
    gateway_io_map_set_lan_relay_ready(lan_relay_service_connected());
    online = w5500_manager_online() ? 1U : 0U;
    if (online != last_network_online) {
        io_cache_set_w5500(online);
        last_network_online = online;
    }
    if ((uint32_t)(now_ms - last_bringup_publish_ms) >=
        GATEWAY_STATUS_PUBLISH_PERIOD_MS) {
        last_bringup_publish_ms = now_ms;
        gateway_io_map_set_bringup(now_ms, w5500_manager_version(),
                                   w5500_manager_online(),
                                   w5500_manager_modbus_client_count() != 0U);
    }
    /* Advance RTU independently of the TCP socket. This is essential because
     * the safety-stop sequence must finish even after the PLC disconnects. */
    modbus_rtu_bridge_tick(now_ms);
    stop_success = modbus_rtu_bridge_safety_success_mask();
    stop_failure = modbus_rtu_bridge_safety_failure_mask();
    stop_masks = (uint16_t)(((uint16_t)stop_success << 8U) | stop_failure);
    if (!stop_masks_published || stop_masks != last_stop_masks) {
        gateway_io_map_set_mks_stop_status(stop_success, stop_failure);
        last_stop_masks = stop_masks;
        stop_masks_published = true;
    }
    modbus_tcp_server_tick(now_ms);
    /* The local Unit-100 SCARA mailbox runs after servicing pending TCP work.
     * It only borrows an idle RTU bridge, so legacy transparent Unit 1..3
     * requests remain valid and cannot race the coordinator on RS-485. */
    mks_motion_coordinator_tick(now_ms);
    /* Telemetry runs after control and self-throttles whenever Modbus work is
     * pending. It never attempts PLC watchdog admission. */
    telemetry_stream_tick(now_ms);
}

void gateway_app_poll(void)
{
    gateway_app_poll_field_io(uptime_ms);
    gateway_app_poll_communication(uptime_ms);
}

/* The local write-admission callback holds the map mutex. Caller also
 * holds the app-state critical section and owns communication/RTU. */
static bool acknowledge_di_stop_locked(uint32_t now_ms)
{
    uint16_t inputs, status;
    uint32_t acquired_ms;
    const uint8_t all_drives = (uint8_t)((1U <<
        (GATEWAY_MKS_UNIT_ID_LAST - GATEWAY_MKS_UNIT_ID_FIRST + 1U)) - 1U);

    return safe_latched && safe_transition_applied &&
        gateway_di_stop_is_latched(&di_stop_state) &&
        !modbus_rtu_bridge_safety_active() &&
        modbus_rtu_bridge_safety_success_mask() == all_drives &&
        modbus_rtu_bridge_safety_failure_mask() == 0U &&
        gateway_io_map_get_di_sample_during_admission(
            &inputs, &status, &acquired_ms) ==
            GATEWAY_DI_SAMPLE_AVAILABLE &&
        (status & (GATEWAY_STATUS_VALID | GATEWAY_STATUS_STALE)) ==
            GATEWAY_STATUS_VALID &&
        (uint32_t)(now_ms - acquired_ms) <= GATEWAY_SOFTWARE_STOP_DI_MAX_AGE_MS &&
        gateway_di_stop_acknowledge(&di_stop_state, inputs);
}

static bool try_note_plc_activity(bool explicit_direct_arm)
{
    uint32_t now_ms;
    uint32_t activity_age;
    bool safe_transition_pending;
    bool admitted = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    /* Sample the same monotonic RTOS tick while holding the decision lock, so
     * lease age cannot cross its configured timeout during admission. */
    now_ms = watchdog_now_ms();
    activity_age = now_ms - last_plc_activity_ms;
    safe_transition_pending = field_safe_requested ||
                              communication_safe_requested;
    if (!safe_transition_pending &&
        (gateway_di_stop_is_ready(&di_stop_state) ||
         (explicit_direct_arm && acknowledge_di_stop_locked(now_ms)))) {
        if (!safe_latched && activity_age < GATEWAY_PLC_TIMEOUT_MS) {
            admitted = true;
        } else if (safe_latched && safe_transition_applied) {
            /* Recovery is only available after the SAFE image was installed
             * and both owner tasks finished their pending applications. */
            admitted = true;
            safe_latched = false;
            safe_transition_applied = false;
        }
    }
    if (admitted) {
        last_plc_activity_ms = now_ms;
        plc_status_publish_pending = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    if (!admitted) return false;

    return true;
}

bool gateway_app_try_note_plc_activity(void)
{
    return try_note_plc_activity(false);
}

bool gateway_app_try_arm_direct(void)
{
    return try_note_plc_activity(true);
}

bool gateway_app_try_acknowledge_di_stop(void)
{
    uint32_t now_ms;
    bool safe_transition_pending;
    bool acknowledged = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    now_ms = watchdog_now_ms();
    safe_transition_pending = field_safe_requested ||
                              communication_safe_requested;
    if (!safe_transition_pending)
        acknowledged = acknowledge_di_stop_locked(now_ms);
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return acknowledged;
}

bool gateway_app_try_note_live_plc_activity(void)
{
    uint32_t now_ms;
    uint32_t activity_age;
    bool safe_transition_pending;
    bool admitted = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    /* Direct keepalives may extend a currently-live lease only. In particular,
     * this path never clears safe_latched or accepts an already-expired lease. */
    now_ms = watchdog_now_ms();
    activity_age = now_ms - last_plc_activity_ms;
    safe_transition_pending = field_safe_requested ||
                              communication_safe_requested;
    if (!safe_transition_pending && gateway_di_stop_is_ready(&di_stop_state) &&
        !safe_latched &&
        !safe_transition_applied && activity_age < GATEWAY_PLC_TIMEOUT_MS) {
        last_plc_activity_ms = now_ms;
        plc_status_publish_pending = true;
        admitted = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return admitted;
}

bool gateway_app_safe_transition_is_applied(void)
{
    bool applied;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    applied = safe_latched && safe_transition_applied &&
              !field_safe_requested && !communication_safe_requested;
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return applied;
}

bool gateway_app_plc_lease_is_live(void)
{
    uint32_t now_ms;
    uint32_t activity_age;
    bool lease_live;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    /* This path protects opaque transparent PDUs. It checks the same lease
     * and SAFE state as write admission but can never refresh or recover it. */
    now_ms = watchdog_now_ms();
    activity_age = now_ms - last_plc_activity_ms;
    lease_live = !safe_latched && !safe_transition_applied &&
                 !field_safe_requested && !communication_safe_requested &&
                 gateway_di_stop_is_ready(&di_stop_state) &&
                 activity_age < GATEWAY_PLC_TIMEOUT_MS;
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return lease_live;
}

bool gateway_app_try_reserve_opaque_plc_tx(void)
{
    uint32_t now_ms;
    uint32_t activity_age;
    bool reserved = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    /* The reservation closes the live-check-to-UART-start race. The timeout
     * supervisor defers only while this short, synchronous start is active. */
    now_ms = watchdog_now_ms();
    activity_age = now_ms - last_plc_activity_ms;
    if (!opaque_plc_tx_reserved && !safe_latched &&
        !safe_transition_applied && !field_safe_requested &&
        !communication_safe_requested &&
        gateway_di_stop_is_ready(&di_stop_state) &&
        activity_age < GATEWAY_PLC_TIMEOUT_MS) {
        opaque_plc_tx_reserved = true;
        reserved = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return reserved;
}

void gateway_app_release_opaque_plc_tx(void)
{
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    opaque_plc_tx_reserved = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
}
