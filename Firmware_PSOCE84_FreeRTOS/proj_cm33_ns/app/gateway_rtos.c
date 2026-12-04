/*
 * FreeRTOS execution model for Gateway V1.
 *
 * - Supervisor: 1 ms safety/age timebase and watchdog qualification.
 * - Field I/O: sole owner of SCB5 I2C and TCPWM output commits.
 * - Communication: sole owner of W5500 SPI, Modbus TCP and Modbus RTU.
 *
 * All task stacks are static so an exhausted heap cannot prevent a safety
 * task from starting.  The watchdog is refreshed only after both worker
 * tasks prove forward progress during the preceding health window.
 */
#include "gateway_rtos.h"
#include "gateway_comm_fairness.h"
#include "gateway_app.h"
#include "gateway_i2c_bus.h"
#include "gateway_spi_bus.h"
#include "board_watchdog.h"
#include "cm55_datalog_producer.h"
#include "gateway_config.h"
#include "gateway_rs485_uart.h"
#include "modbus_tcp_server.h"
#include "mks_motion_coordinator.h"
#include "w5500_manager.h"
#include "FreeRTOS.h"
#include "task.h"
#include "event_groups.h"
#include <stdio.h>

#define SUPERVISOR_PRIORITY      (configMAX_PRIORITIES - 1U)
#define FIELD_IO_PRIORITY        (configMAX_PRIORITIES - 2U)
#define COMMUNICATION_PRIORITY   (configMAX_PRIORITIES - 3U)
#define TIMING_LOG_PRIORITY     (COMMUNICATION_PRIORITY - 1U)
/* Datalog snapshots are short RAM-only copies. Keep them at communication
 * priority so a continuously-ready W5500 service loop cannot starve the
 * 100 Hz publisher; field I/O and supervisor retain higher priority. */
#define DATALOG_PRIORITY         COMMUNICATION_PRIORITY

#define SUPERVISOR_STACK_WORDS   (512U)
#define FIELD_IO_STACK_WORDS     (768U)
#define COMMUNICATION_STACK_WORDS (1536U)
#define DATALOG_STACK_WORDS      (768U)
#define TIMING_LOG_STACK_WORDS   (768U)
#define HEALTH_WINDOW_MS         (100U)
#define I2C_EVENT_WAIT_MS        (1U)
#define FIELD_PROGRESS_PASSES    (12U)
#define COMMUNICATION_PROGRESS_PASSES (24U)

#define HEALTH_FIELD_BIT         (1U << 0)
#define HEALTH_COMM_BIT          (1U << 1)
#define HEALTH_REQUIRED_BITS     (HEALTH_FIELD_BIT | HEALTH_COMM_BIT)

static StaticTask_t supervisor_tcb;
static StaticTask_t field_io_tcb;
static StaticTask_t communication_tcb;
static StaticTask_t datalog_tcb;
static StaticTask_t timing_log_tcb;
static StackType_t supervisor_stack[SUPERVISOR_STACK_WORDS];
static StackType_t field_io_stack[FIELD_IO_STACK_WORDS];
static StackType_t communication_stack[COMMUNICATION_STACK_WORDS];
static StackType_t datalog_stack[DATALOG_STACK_WORDS];
static StackType_t timing_log_stack[TIMING_LOG_STACK_WORDS];
static TaskHandle_t field_io_handle;
static TaskHandle_t datalog_task_handle;
static TaskHandle_t timing_log_task_handle;
static volatile uint32_t datalog_loop_count;
static gateway_timing_diagnostic_queue_t timing_diagnostic_queue;

static StaticEventGroup_t health_event_storage;
static EventGroupHandle_t health_events;

/* Timing code uses a 32-bit millisecond tick, including rollover arithmetic. */
_Static_assert(configTICK_RATE_HZ == 1000U, "Gateway requires a 1 kHz RTOS tick");
_Static_assert(sizeof(TickType_t) == sizeof(uint32_t), "Gateway requires 32-bit ticks");
static uint32_t now_ms(void);

_Static_assert(configMAX_PRIORITIES > 4U,
               "Gateway requires a priority below communication for diagnostics");

static void report_progress(EventBits_t bit, uint32_t *last_ms)
{
    const uint32_t current = now_ms();
    if (current != *last_ms) {
        *last_ms = current;
        xEventGroupSetBits(health_events, bit);
    }
}

static uint32_t now_ms(void)
{
    return gateway_rtos_now_ms();
}

uint32_t gateway_rtos_now_ms(void)
{
    return (uint32_t)xTaskGetTickCount();
}

bool gateway_rtos_timing_diagnostic_enqueue(
    const gateway_timing_diagnostic_t *record)
{
    bool queued;

    taskENTER_CRITICAL();
    queued = gateway_timing_diagnostic_queue_push(
        &timing_diagnostic_queue, record);
    taskEXIT_CRITICAL();

    if (queued && timing_log_task_handle != NULL)
        (void)xTaskNotifyGive(timing_log_task_handle);
    return queued;
}

uint32_t gateway_rtos_timing_diagnostic_dropped(void)
{
    uint32_t dropped;
    taskENTER_CRITICAL();
    dropped = timing_diagnostic_queue.dropped;
    taskEXIT_CRITICAL();
    return dropped;
}

void gateway_rtos_timing_logger_notify(void)
{
    if (timing_log_task_handle != NULL)
        (void)xTaskNotifyGive(timing_log_task_handle);
}

static const char *timing_diagnostic_event_text(uint8_t event)
{
    switch ((gateway_diag_event_t)event) {
    case GATEWAY_DIAG_EVENT_SEND_OK: return "SEND_OK";
    case GATEWAY_DIAG_EVENT_SEND_TIMEOUT: return "SEND_TIMEOUT";
    case GATEWAY_DIAG_EVENT_SEND_COMMAND_TIMEOUT:
        return "SEND_COMMAND_TIMEOUT";
    case GATEWAY_DIAG_EVENT_PEER_CLOSE: return "PEER_CLOSE";
    case GATEWAY_DIAG_EVENT_QUEUE_FAIL: return "QUEUE_FAIL";
    case GATEWAY_DIAG_EVENT_MODBUS_ADMIT: return "MODBUS_ADMIT";
    case GATEWAY_DIAG_EVENT_MODBUS_SUMMARY: return "MODBUS_SUMMARY";
    case GATEWAY_DIAG_EVENT_MODBUS_RX_GAP: return "MODBUS_RX_GAP";
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE: return "PLC_WD_SAFE_CLOSE";
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT:
        return "PLC_WD_SAFE_DISCONNECT";
    case GATEWAY_DIAG_EVENT_PLC_WD_EXPIRED: return "PLC_WD_EXPIRED";
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_APPLIED:
        return "PLC_WD_SAFE_APPLIED";
    case GATEWAY_DIAG_EVENT_W5500_CLOSE: return "W5500_CLOSE";
    case GATEWAY_DIAG_EVENT_W5500_RESTART: return "W5500_RESTART";
    case GATEWAY_DIAG_EVENT_W5500_SPI_STATS: return "W5500_SPI_STATS";
    case GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT:
        return "W5500_SPI_TIMEOUT";
    case GATEWAY_DIAG_EVENT_MOTION_RTU_FAILURE:
        return "MOTION_RTU_FAILURE";
    case GATEWAY_DIAG_EVENT_MOTION_RTU_RESYNC:
        return "MOTION_RTU_RESYNC";
    case GATEWAY_DIAG_EVENT_MOTION_RTU_INVALID:
        return "MOTION_RTU_INVALID";
    default: return "UNKNOWN";
    }
}

static void format_rtu_hex_preview(const uint8_t *bytes, uint8_t length,
                                   char *output, size_t output_size)
{
    size_t used = 0U;
    if (output == NULL || output_size == 0U) return;
    output[0] = '\0';
    for (uint8_t i = 0U; bytes != NULL && i < length; ++i) {
        const int written = snprintf(&output[used], output_size - used,
                                     i == 0U ? "%02X" : " %02X",
                                     (unsigned int)bytes[i]);
        if (written < 0 || (size_t)written >= output_size - used) break;
        used += (size_t)written;
    }
    if (used == 0U) (void)snprintf(output, output_size, "none");
}

static const char *w5500_restart_reason_text(uint32_t reason)
{
    switch ((w5500_restart_reason_t)reason) {
    case W5500_RESTART_SPI_ERROR: return "SPI_ERROR";
    case W5500_RESTART_SPI_TIMEOUT: return "SPI_TIMEOUT";
    case W5500_RESTART_BAD_VERSION: return "BAD_VERSION";
    case W5500_RESTART_COMMAND_TIMEOUT: return "COMMAND_TIMEOUT";
    case W5500_RESTART_OPEN_STATUS: return "OPEN_STATUS";
    case W5500_RESTART_LISTEN_STATUS: return "LISTEN_STATUS";
    case W5500_RESTART_SEND_TIMEOUT: return "SEND_TIMEOUT";
    case W5500_RESTART_SEND_IRQ_TIMEOUT: return "SEND_IRQ_TIMEOUT";
    case W5500_RESTART_SW_RESET_TIMEOUT: return "SW_RESET_TIMEOUT";
    default: return "NONE";
    }
}

static const char *w5500_close_reason_text(uint32_t reason)
{
    switch ((gateway_w5500_close_reason_t)reason) {
    case GATEWAY_W5500_CLOSE_SEND_DEADLINE: return "SEND_DEADLINE";
    case GATEWAY_W5500_CLOSE_SEND_TIMEOUT: return "SEND_TIMEOUT";
    case GATEWAY_W5500_CLOSE_PEER: return "PEER_CLOSE_WAIT";
    case GATEWAY_W5500_CLOSE_MALFORMED_STREAM: return "MALFORMED_STREAM";
    case GATEWAY_W5500_CLOSE_MODBUS_IDLE_TIMEOUT:
        return "MODBUS_IDLE_TIMEOUT";
    case GATEWAY_W5500_CLOSE_OTHER: return "OTHER";
    case GATEWAY_W5500_CLOSE_ABNORMAL_STATUS: return "ABNORMAL_STATUS";
    default: return "UNKNOWN";
    }
}

static const char *modbus_tcp_admission_denial_reason_text(
    modbus_tcp_admission_denial_reason_t reason)
{
    switch (reason) {
    case MODBUS_TCP_ADMISSION_DENIAL_OWNER_OTHER: return "owner_other";
    case MODBUS_TCP_ADMISSION_DENIAL_RECOVERY_REQUIRED:
        return "recovery_required";
    case MODBUS_TCP_ADMISSION_DENIAL_LEASE_OR_SAFE:
        return "lease_or_safe";
    case MODBUS_TCP_ADMISSION_DENIAL_NONE: return "none";
    default: return "unknown";
    }
}

static void timing_log_record(const gateway_timing_diagnostic_t *record)
{
    static bool have_summary_log = false;
    static uint32_t last_summary_log_ms = 0U;

    switch ((gateway_diag_event_t)record->event) {
    case GATEWAY_DIAG_EVENT_SEND_OK:
    case GATEWAY_DIAG_EVENT_MODBUS_RX_GAP:
        /* Keep the serial console focused on faults and RTU recovery instead
         * of emitting a line for every successful TCP exchange or RX gap. */
        break;
    case GATEWAY_DIAG_EVENT_MODBUS_SUMMARY:
        /* Keep counters available for log-loss checks without emitting the
         * full Modbus/DATALOG/RTOS block on every one-second sample. */
        if (have_summary_log &&
            (uint32_t)(record->observed_ms - last_summary_log_ms) < 10000U)
            break;
        have_summary_log = true;
        last_summary_log_ms = record->observed_ms;
        printf("[MODBUS-TCP] rx=%lu/s max_gap=%lu ms last_age=%lu ms "
               "last=sock%u/unit%u/fc%u/tid=%u "
               "local_tx_valid=%u local_tx_sock=%u local_tx_fc=%u local_tx_tid=%u "
               "clients=%u stream_err=%lu stale=%lu safe_disc=%lu "
               "timing_diag_dropped=%lu "
               "rs485_tx_irq=%lu rs485_tx_sync=%lu rs485_tx_fallback=%lu "
               "rs485_rx_overflow=%lu\r\n",
               (unsigned long)record->detail_a,
               (unsigned long)record->detail_b,
               (unsigned long)record->detail_c,
               (unsigned int)record->detail_socket,
               (unsigned int)record->detail_unit,
               (unsigned int)record->detail_function,
               (unsigned int)record->detail_tid,
               (unsigned int)record->detail_local_tx_valid,
               (unsigned int)record->detail_local_socket,
               (unsigned int)record->detail_local_function,
               (unsigned int)record->detail_local_tid,
               (unsigned int)record->detail_clients,
               (unsigned long)record->detail_d,
               (unsigned long)record->detail_e,
               (unsigned long)record->detail_f,
               (unsigned long)record->detail_g,
               (unsigned long)gateway_rs485_uart_tx_done_irq_count(),
               (unsigned long)gateway_rs485_uart_tx_done_sync_count(),
               (unsigned long)gateway_rs485_uart_tx_done_fallback_count(),
               (unsigned long)gateway_rs485_uart_rx_overflow_count());
        {
            modbus_tcp_admission_snapshot_t admission;
            modbus_tcp_server_get_admission_snapshot(&admission);
            printf("[MODBUS-ADMISSION] admitted=%lu denied=%lu "
                   "last_reason=%s last=sock%u/gen%lu/fc%u "
                   "owner=%u/sock%u/gen%lu rearm=%u safe_applied=%u\r\n",
                   (unsigned long)admission.admitted_count,
                   (unsigned long)admission.denied_count,
                   modbus_tcp_admission_denial_reason_text(
                       admission.last_denial_reason),
                   (unsigned int)admission.last_denied_socket,
                   (unsigned long)admission.last_denied_generation,
                   (unsigned int)admission.last_denied_function,
                   (unsigned int)admission.direct_owner_active,
                   (unsigned int)admission.direct_owner_socket,
                   (unsigned long)admission.direct_owner_generation,
                   (unsigned int)admission.direct_rearm_required,
                   (unsigned int)admission.safe_applied);
        }
#if defined(GATEWAY_USE_FREERTOS)
        /* These reports used to share diagnostics_tick's communication-task
         * call path. Keep them ordered after its summary, but print here from
         * the lower-priority logger task. */
        cm55_datalog_producer_report();
        gateway_rtos_datalog_task_report();
#endif
        break;
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE:
        printf("[PLC-WD] SAFE_CLOSE Modbus TCP socket=%u\r\n",
               (unsigned int)record->socket_index);
        break;
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT:
        printf("[PLC-WD] safe disconnect total=%lu\r\n",
               (unsigned long)record->detail_a);
        break;
    case GATEWAY_DIAG_EVENT_PLC_WD_EXPIRED:
        printf("[PLC-WD] EXPIRED detected=%lu ms handled=%lu ms age=%lu ms "
               "last_valid_ADU=%lu ms limit=%lu ms modbus_clients=%u\r\n",
               (unsigned long)record->detail_a,
               (unsigned long)record->detail_b,
               (unsigned long)record->detail_c,
               (unsigned long)record->detail_d,
               (unsigned long)record->detail_e,
               (unsigned int)record->detail_clients);
        break;
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_APPLIED:
        printf("[PLC-WD] SAFE applied; cumulative_safe_disconnects=%lu\r\n",
               (unsigned long)record->detail_a);
        break;
    case GATEWAY_DIAG_EVENT_W5500_CLOSE:
        if (record->detail_a == GATEWAY_W5500_CLOSE_ABNORMAL_STATUS) {
            printf("[W5500] socket %u CLOSE t=%lu reason=%s sr=0x%02X "
                   "dwell_ms=%lu\r\n",
                   (unsigned int)record->socket_index,
                   (unsigned long)record->observed_ms,
                   w5500_close_reason_text(record->detail_a),
                   (unsigned int)(uint8_t)record->detail_b,
                   (unsigned long)record->detail_c);
        } else {
            printf("[W5500] socket %u CLOSE t=%lu reason=%s\r\n",
                   (unsigned int)record->socket_index,
                   (unsigned long)record->observed_ms,
                   w5500_close_reason_text(record->detail_a));
        }
        break;
    case GATEWAY_DIAG_EVENT_W5500_RESTART:
        printf("[W5500] restart #%lu t=%lu reason=%s manager=%u socket=%u "
               "sock_state=%u action=%u deadline=%lu overdue=%lu "
               "polls=%u last_cr=%02X cmd_age=%lu scratch_reg=%02X "
               "tx_pending=%u tx_len=%lu rx_len=%lu rx_pending=%lu "
               "op_pending=%u op_owner=%u op_len=%u last_spi=%02X:%02X:%02X "
               "version=%02X tick_ms=1\r\n",
               (unsigned long)record->detail_b,
               (unsigned long)record->observed_ms,
               w5500_restart_reason_text(record->detail_a),
               (unsigned int)record->detail_manager_state,
               (unsigned int)record->socket_index,
               (unsigned int)record->detail_socket_state,
               (unsigned int)record->detail_action,
               (unsigned long)record->detail_c,
               (unsigned long)record->detail_d,
               (unsigned int)record->detail_tid,
               (unsigned int)record->detail_socket,
               (unsigned long)record->detail_e,
               (unsigned int)record->detail_unit,
               (unsigned int)record->detail_function,
               (unsigned long)record->detail_f,
               (unsigned long)record->detail_g,
               (unsigned long)record->detail_h,
               (unsigned int)record->detail_previous_function,
               (unsigned int)record->detail_local_tx_valid,
               (unsigned int)record->detail_local_tid,
               (unsigned int)record->detail_spi_byte0,
               (unsigned int)record->detail_spi_byte1,
               (unsigned int)record->detail_spi_byte2,
               (unsigned int)record->detail_local_socket);
        break;
    case GATEWAY_DIAG_EVENT_W5500_SPI_STATS:
        printf("[W5500] SPI stats irq=%lu/%luB dma=%lu/%luB "
               "dma_err=%lu fallback=%lu cause_tx/rx=%lu/%lu\r\n",
               (unsigned long)record->detail_a,
               (unsigned long)record->detail_b,
               (unsigned long)record->detail_c,
               (unsigned long)record->detail_d,
               (unsigned long)record->detail_e,
               (unsigned long)record->detail_f,
               (unsigned long)record->detail_g,
               (unsigned long)record->detail_h);
        break;
    case GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT:
        printf("[W5500] SPI timeout bsb=%u addr=%04X write=%u wire_bytes=%lu "
               "elapsed=%lu sclk=%lu dma=%u cb=%lu cb_events=%08lX "
               "event=%08lX status=%08lX tx_rem=%lu rx_rem=%lu "
               "fifo=%lu/%lu fifo_status=%08lX/%08lX irq_pending=%lu "
               "tick_ms=1\r\n",
               (unsigned int)record->detail_a,
               (unsigned int)record->detail_b,
               (unsigned int)record->detail_c,
               (unsigned long)record->detail_d,
               (unsigned long)record->detail_e,
               (unsigned long)record->detail_f,
               (unsigned int)record->detail_g,
               (unsigned long)record->detail_h,
               (unsigned long)record->detail_i,
               (unsigned long)record->detail_j,
               (unsigned long)record->detail_k,
               (unsigned long)record->detail_l,
               (unsigned long)record->detail_m,
               (unsigned long)record->detail_n,
               (unsigned long)record->detail_o,
               (unsigned long)record->detail_p,
               (unsigned long)record->detail_q,
               (unsigned long)record->detail_r);
        break;
    case GATEWAY_DIAG_EVENT_MOTION_RTU_FAILURE:
        {
            char tx_preview_hex[
                GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH * 3U + 1U];
            char rx_preview_hex[
                GATEWAY_MOTION_RTU_PREVIEW_LENGTH * 3U + 1U];
            size_t tx_preview_chars = 0U;
            size_t preview_chars = 0U;
            tx_preview_hex[0] = '\0';
            rx_preview_hex[0] = '\0';
            for (uint8_t i = 0U;
                 i < record->motion_rtu_tx_preview_length &&
                 i < GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH; ++i) {
                const int written = snprintf(
                    &tx_preview_hex[tx_preview_chars],
                    sizeof(tx_preview_hex) - tx_preview_chars,
                    i == 0U ? "%02X" : " %02X",
                    (unsigned int)record->motion_rtu_tx_preview[i]);
                if (written < 0 ||
                    (size_t)written >=
                        sizeof(tx_preview_hex) - tx_preview_chars)
                    break;
                tx_preview_chars += (size_t)written;
            }
            if (tx_preview_chars == 0U)
                (void)snprintf(tx_preview_hex, sizeof(tx_preview_hex), "none");
            for (uint8_t i = 0U;
                 i < record->motion_rtu_rx_preview_length &&
                 i < GATEWAY_MOTION_RTU_PREVIEW_LENGTH; ++i) {
                const int written = snprintf(
                    &rx_preview_hex[preview_chars],
                    sizeof(rx_preview_hex) - preview_chars,
                    i == 0U ? "%02X" : " %02X",
                    (unsigned int)record->motion_rtu_rx_preview[i]);
                if (written < 0 ||
                    (size_t)written >= sizeof(rx_preview_hex) - preview_chars)
                    break;
                preview_chars += (size_t)written;
            }
            if (preview_chars == 0U)
                (void)snprintf(rx_preview_hex, sizeof(rx_preview_hex), "none");
        printf("[MOTION-RTU-FAIL] ms=%lu seq=%u cmd=%u phase=%u txn=%u "
               "axis=%u result=%u elapsed_ms=%lu rxlen=%lu response_taken=%u "
               "rtu_id=%lu rtu_reason=%u rtu_unit=%u rtu_fc=%u rtu_owner=%u "
               "expected=%lu actual=%lu tx_done=%u first_rx=%u tx_ms=%lu "
               "first_rx_after_tx_ms=%lu rx_span_ms=%lu max_service_gap_ms=%lu "
               "tx_len=%u tx_preview=%s rx_preview=%s\r\n",
               (unsigned long)record->observed_ms,
               (unsigned int)record->transaction_id,
               (unsigned int)record->detail_a,
               (unsigned int)record->detail_g,
               (unsigned int)record->detail_b,
               (unsigned int)record->detail_c,
               (unsigned int)record->detail_d,
               (unsigned long)record->detail_e,
               (unsigned long)record->detail_f,
               (unsigned int)record->detail_h,
               (unsigned long)record->detail_i,
               (unsigned int)record->detail_j,
               (unsigned int)(record->detail_k & 0xFFU),
               (unsigned int)((record->detail_k >> 8U) & 0xFFU),
               (unsigned int)((record->detail_k >> 16U) & 0xFFU),
               (unsigned long)record->detail_l,
               (unsigned long)record->detail_m,
               (unsigned int)(record->detail_n & 1U),
               (unsigned int)((record->detail_n >> 1U) & 1U),
               (unsigned long)record->detail_o,
               (unsigned long)record->detail_p,
               (unsigned long)record->detail_q,
               (unsigned long)record->detail_r,
               (unsigned int)record->motion_rtu_tx_length,
               tx_preview_hex,
               rx_preview_hex);
        }
        break;
    case GATEWAY_DIAG_EVENT_MOTION_RTU_RESYNC:
        {
            char tx_preview_hex[
                GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH * 3U + 1U];
            char rx_preview_hex[
                GATEWAY_MOTION_RTU_PREVIEW_LENGTH * 3U + 1U];
            size_t tx_chars = 0U;
            size_t rx_chars = 0U;
            tx_preview_hex[0] = '\0';
            rx_preview_hex[0] = '\0';
            for (uint8_t i = 0U;
                 i < record->motion_rtu_tx_preview_length &&
                 i < GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH; ++i) {
                const int written = snprintf(
                    &tx_preview_hex[tx_chars], sizeof(tx_preview_hex) - tx_chars,
                    i == 0U ? "%02X" : " %02X",
                    (unsigned int)record->motion_rtu_tx_preview[i]);
                if (written < 0 || (size_t)written >=
                    sizeof(tx_preview_hex) - tx_chars) break;
                tx_chars += (size_t)written;
            }
            for (uint8_t i = 0U;
                 i < record->motion_rtu_rx_preview_length &&
                 i < GATEWAY_MOTION_RTU_PREVIEW_LENGTH; ++i) {
                const int written = snprintf(
                    &rx_preview_hex[rx_chars], sizeof(rx_preview_hex) - rx_chars,
                    i == 0U ? "%02X" : " %02X",
                    (unsigned int)record->motion_rtu_rx_preview[i]);
                if (written < 0 || (size_t)written >=
                    sizeof(rx_preview_hex) - rx_chars) break;
                rx_chars += (size_t)written;
            }
            if (tx_chars == 0U)
                (void)snprintf(tx_preview_hex, sizeof(tx_preview_hex), "none");
            if (rx_chars == 0U)
                (void)snprintf(rx_preview_hex, sizeof(rx_preview_hex), "none");
            printf("[MOTION-RTU-RESYNC] ms=%lu id=%lu unit=%lu fc=%lu "
                   "raw_len=%lu prefix_bytes=%lu frame_len=%lu "
                   "tx_len=%u tx=%s rx=%s\r\n",
                   (unsigned long)record->observed_ms,
                   (unsigned long)record->detail_a,
                   (unsigned long)record->detail_b,
                   (unsigned long)record->detail_c,
                   (unsigned long)record->detail_d,
                   (unsigned long)record->detail_e,
                   (unsigned long)record->detail_f,
                   (unsigned int)record->motion_rtu_tx_length,
                   tx_preview_hex, rx_preview_hex);
        }
        break;
    case GATEWAY_DIAG_EVENT_MOTION_RTU_INVALID:
        {
            char tx_hex[GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH * 3U + 1U];
            char rx_hex[GATEWAY_MOTION_RTU_PREVIEW_LENGTH * 3U + 1U];
            const uint32_t flags = record->detail_p;
            format_rtu_hex_preview(record->motion_rtu_tx_preview,
                                   record->motion_rtu_tx_preview_length,
                                   tx_hex, sizeof(tx_hex));
            format_rtu_hex_preview(record->motion_rtu_rx_preview,
                                   record->motion_rtu_rx_preview_length,
                                   rx_hex, sizeof(rx_hex));
            printf("[MOTION-RTU-INVALID] ms=%lu id=%lu owner=%lu unit=%u fc=%u "
                   "stage=%s expected=%lu actual=%lu rx_hint=%lu "
                   "unit_ok=%u fc_ok=%u crc_have=%u crc_ok=%u "
                   "crc_rx=%04lX crc_calc=%04lX "
                   "valid=%u accepted=%u tx_ms=%lu first_rx_ms=%lu "
                   "rx_span_ms=%lu max_gap_ms=%lu tx=%s rx=%s\r\n",
                   (unsigned long)record->observed_ms,
                   (unsigned long)record->detail_a,
                   (unsigned long)record->detail_b,
                   (unsigned int)record->unit_id,
                   (unsigned int)record->function_code,
                   record->detail_c == 1U ? "complete" : "quiet_gap",
                   (unsigned long)record->detail_d,
                   (unsigned long)record->detail_e,
                   (unsigned long)record->detail_f,
                   (unsigned int)((flags >> 0U) & 1U),
                   (unsigned int)((flags >> 1U) & 1U),
                   (unsigned int)((flags >> 5U) & 1U),
                   (unsigned int)((flags >> 2U) & 1U),
                   (unsigned long)record->detail_n,
                   (unsigned long)record->detail_o,
                   (unsigned int)((flags >> 3U) & 1U),
                   (unsigned int)((flags >> 4U) & 1U),
                   (unsigned long)record->detail_j,
                   (unsigned long)record->detail_k,
                   (unsigned long)record->detail_l,
                   (unsigned long)record->detail_m,
                   tx_hex, rx_hex);
        }
        break;
    default:
        if (record->detail_r == 0x524C5944UL) {
            char relay_tx_hex[sizeof(record->relay_tx_preview) * 3U + 1U];
            uint8_t relay_tx_length = record->relay_tx_preview_length;
            if (relay_tx_length > sizeof(record->relay_tx_preview))
                relay_tx_length = sizeof(record->relay_tx_preview);
            format_rtu_hex_preview(record->relay_tx_preview, relay_tx_length,
                                   relay_tx_hex, sizeof(relay_tx_hex));
            printf("[LAN-RELAY-TIMEOUT] event=%s socket=%u observed_ms=%lu "
                   "generation=%lu state=%lu action=%lu established=%lu "
                   "peer_valid=%lu tx_pending=%lu tx_offset=%lu tx_length=%lu "
                   "tx_bounds_valid=%lu cached_cr=%lu polls=%lu "
                   "deadline_remaining_ms=%lu deadline_overdue_ms=%lu "
                   "ir_valid=%lu ir=0x%02lX cr_send_age_ms=%ld\r\n",
                   timing_diagnostic_event_text(record->event),
                   (unsigned int)record->socket_index,
                   (unsigned long)record->observed_ms,
                   (unsigned long)record->detail_a, (unsigned long)record->detail_b,
                   (unsigned long)record->detail_c, (unsigned long)record->detail_d,
                   (unsigned long)record->detail_e, (unsigned long)record->detail_f,
                   (unsigned long)record->detail_g, (unsigned long)record->detail_h,
                   (unsigned long)record->detail_i, (unsigned long)record->detail_j,
                   (unsigned long)record->detail_k, (unsigned long)record->detail_l,
                   (unsigned long)record->detail_m, (unsigned long)record->detail_n,
                   (unsigned long)record->detail_o,
                   (long)record->cr_send_to_observation_ms);
            printf("[LAN-RELAY-SEND-TRACE] generation=%lu valid=0x%02X "
                   "pre_ir=0x%02X pre_ms=%lu send_ms=%lu "
                   "post_ir=0x%02X post_ms=%lu tx_length=%lu tx=%s\r\n",
                   (unsigned long)record->detail_a,
                   (unsigned int)record->relay_valid_flags,
                   (unsigned int)record->relay_preflight_ir,
                   (unsigned long)record->relay_preflight_ms,
                   (unsigned long)record->relay_cr_send_ms,
                   (unsigned int)record->relay_post_ir,
                   (unsigned long)record->relay_post_ir_ms,
                   (unsigned long)record->relay_tx_length, relay_tx_hex);
            break;
        }
        printf("[GATEWAY_TIMING] event=%s socket=%u tid=%04X unit=%u fc=%u "
               "observed_ms=%lu tick_ms=1 "
               "frame_complete_to_dispatch_ms=%ld dispatch_to_ready_ms=%ld "
               "ready_to_stage_ms=%ld stage_to_commit_ms=%ld "
               "commit_to_cr_send_ms=%ld cr_send_to_observation_ms=%ld "
               "ready_to_observation_ms=%ld "
               "frame_complete_to_observation_ms=%ld "
               "tx_stage_valid=%u tx_commit_valid=%u cr_send_valid=%u "
               "frame_complete_semantics=server_observed_complete_adu "
               "SEND_OK_semantics=remote_peer_ack_not_first_byte_wire_time\r\n",
               timing_diagnostic_event_text(record->event),
               (unsigned int)record->socket_index,
               (unsigned int)record->transaction_id,
               (unsigned int)record->unit_id,
               (unsigned int)record->function_code,
               (unsigned long)record->observed_ms,
               (long)record->frame_complete_to_dispatch_ms,
               (long)record->dispatch_to_ready_ms,
               (long)record->ready_to_stage_ms,
               (long)record->stage_to_commit_ms,
               (long)record->commit_to_cr_send_ms,
               (long)record->cr_send_to_observation_ms,
               (long)record->ready_to_observation_ms,
               (long)record->frame_complete_to_observation_ms,
               (unsigned int)((record->stage_flags &
                   GATEWAY_TIMING_DIAG_TX_STAGE_VALID) != 0U),
               (unsigned int)((record->stage_flags &
                   GATEWAY_TIMING_DIAG_TX_COMMIT_VALID) != 0U),
               (unsigned int)((record->stage_flags &
                   GATEWAY_TIMING_DIAG_CR_SEND_VALID) != 0U));
        break;
    }
}

static void timing_log_task(void *argument)
{
    gateway_timing_diagnostic_t record;
    (void)argument;

    for (;;) {
        (void)ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        for (;;) {
            bool available;
            const bool trace_available =
                mks_motion_coordinator_trace_logger_step();
            taskENTER_CRITICAL();
            available = gateway_timing_diagnostic_queue_pop(
                &timing_diagnostic_queue, &record);
            taskEXIT_CRITICAL();
            if (available) timing_log_record(&record);
            else if (!trace_available) break;
        }
    }
}

static void i2c_event_from_isr(void *context)
{
    BaseType_t higher_priority_task_woken = pdFALSE;
    TaskHandle_t task = (TaskHandle_t)context;

    if (task != NULL) {
        vTaskNotifyGiveFromISR(task, &higher_priority_task_woken);
        portYIELD_FROM_ISR(higher_priority_task_woken);
    }
}

static void spi_event_from_isr(void *context)
{
    BaseType_t higher_priority_task_woken = pdFALSE;
    TaskHandle_t task = (TaskHandle_t)context;

    if (task != NULL) {
        vTaskNotifyGiveFromISR(task, &higher_priority_task_woken);
        portYIELD_FROM_ISR(higher_priority_task_woken);
    }
}

static void supervisor_task(void *argument)
{
    TickType_t next_wake = xTaskGetTickCount();
    TickType_t last_health_check = next_wake;
    bool workers_healthy = false;
    (void)argument;

    for (;;) {
        vTaskDelayUntil(&next_wake, pdMS_TO_TICKS(1U));
        /* A delayed supervisor handles elapsed time once. Do not replay old
         * 1 ms passes at highest priority and starve workers after a stall. */
        next_wake = xTaskGetTickCount();
        gateway_app_run_at((uint32_t)next_wake);

        if ((xTaskGetTickCount() - last_health_check) >=
            pdMS_TO_TICKS(HEALTH_WINDOW_MS)) {
            const EventBits_t observed =
                xEventGroupClearBits(health_events, HEALTH_REQUIRED_BITS);
            workers_healthy =
                (observed & HEALTH_REQUIRED_BITS) == HEALTH_REQUIRED_BITS;
            last_health_check = xTaskGetTickCount();
        }

        /* A live supervisor alone is insufficient.  If either bus owner
         * stalls, stop feeding the hardware watchdog and allow recovery by
         * reset instead of hiding the failed task. */
        if (workers_healthy) board_watchdog_kick_from_scheduler();
    }
}

static void field_io_task(void *argument)
{
    uint32_t last_progress_ms = UINT32_MAX;
    (void)argument;

    for (;;) {
        /* A completion call commonly changes state without launching the
         * next transaction.  Run a small bounded burst so back-to-back I2C
         * work is not rounded up to the 1 ms RTOS tick. */
        for (uint32_t pass = 0U; pass < FIELD_PROGRESS_PASSES; ++pass) {
            const bool progressed = gateway_app_poll_field_i2c(now_ms());
            if (gateway_i2c_bus_busy() || !progressed) break;
        }
        gateway_app_poll_field_housekeeping(now_ms());
        report_progress(HEALTH_FIELD_BIT, &last_progress_ms);

        if (gateway_i2c_bus_busy()) {
            /* The SCB ISR notification is latched, so an interrupt occurring
             * immediately before this call cannot be lost. */
            (void)ulTaskNotifyTake(pdTRUE,
                                   pdMS_TO_TICKS(I2C_EVENT_WAIT_MS));
        } else {
            /* ADS1015 conversion and scan-period waits use millisecond
             * deadlines.  Sleep instead of spinning while no transfer runs. */
            vTaskDelay(pdMS_TO_TICKS(1U));
        }
    }
}

static void communication_task(void *argument)
{
    uint32_t last_progress_ms = UINT32_MAX;
    gateway_comm_fairness_state_t fairness = {0U};
    (void)argument;

    for (;;) {
        /* A completed W5500 SPI transfer wakes this task immediately.  The
         * bounded burst then consumes state-only transitions without adding
         * an artificial 1 ms delay between every W5500 register operation. */
        for (uint32_t pass = 0U;
             pass < COMMUNICATION_PROGRESS_PASSES; ++pass) {
            gateway_app_poll_communication(now_ms());
            if (gateway_spi_bus_busy()) break;
        }
        report_progress(HEALTH_COMM_BIT, &last_progress_ms);

        if (gateway_spi_bus_busy()) {
            /* Notifications are counting/latched, so completion immediately
             * before this call is not lost.  The timeout still advances PHY,
             * TCP and RTU deadlines if an interrupt is absent. */
            const BaseType_t notified = ulTaskNotifyTake(
                pdTRUE, pdMS_TO_TICKS(1U));
            if (gateway_comm_fairness_record_wait_result(
                    &fairness, notified != pdFALSE)) {
                /* A pending completion can make the notification wait return
                 * without blocking. Force one bounded scheduler opportunity
                 * after a streak; never delay each SPI transfer. */
                vTaskDelay(pdMS_TO_TICKS(1U));
            }
        } else {
            /* This path already blocks, so any immediate-completion streak is
             * over and does not need an additional fairness delay. */
            gateway_comm_fairness_reset(&fairness);
            vTaskDelay(pdMS_TO_TICKS(1U));
        }
    }
}

static void datalog_task(void *argument)
{
    TickType_t next_wake = xTaskGetTickCount();
    (void)argument;

    for (;;) {
        datalog_loop_count++;
        /* This low-priority task copies an already-coherent RAM image. It does
         * not touch I2C/SPI/UART hardware and is intentionally excluded from
         * the safety watchdog quorum. A full CM55 mailbox drops one record
         * instead of delaying the gateway. */
        (void)cm55_datalog_producer_publish(now_ms());
        /* Skip missed records; replaying snapshots would duplicate current
         * data with no historical measurement to justify the catch-up work. */
        if ((xTaskGetTickCount() - next_wake) >=
            pdMS_TO_TICKS(GATEWAY_CM55_DATALOG_PERIOD_MS))
            next_wake = xTaskGetTickCount();
        vTaskDelayUntil(&next_wake,
                        pdMS_TO_TICKS(GATEWAY_CM55_DATALOG_PERIOD_MS));
    }
}

void gateway_rtos_datalog_task_report(void)
{
    const TaskHandle_t task = datalog_task_handle;
    if (task == NULL) {
        printf("[RTOS-DATALOG] task_handle=none loops=%lu\r\n",
               (unsigned long)datalog_loop_count);
        return;
    }
    printf("[RTOS-DATALOG] loops=%lu state=%u stack_free_words=%lu\r\n",
           (unsigned long)datalog_loop_count,
           (unsigned int)eTaskGetState(task),
           (unsigned long)uxTaskGetStackHighWaterMark(task));
}

bool gateway_rtos_start(void)
{
    TaskHandle_t supervisor_handle;
    TaskHandle_t communication_handle;
    TaskHandle_t timing_logger_handle;

    health_events = xEventGroupCreateStatic(&health_event_storage);
    if (health_events == NULL) return false;

    /* Initialize the shared ABI before CM33 tasks can publish. CM55 waits for
     * the magic/version pair and therefore tolerates either core boot order. */
    cm55_datalog_producer_init();

    supervisor_handle = xTaskCreateStatic(
        supervisor_task, "supervisor", SUPERVISOR_STACK_WORDS, NULL,
        SUPERVISOR_PRIORITY, supervisor_stack, &supervisor_tcb);
    field_io_handle = xTaskCreateStatic(
        field_io_task, "field_io", FIELD_IO_STACK_WORDS, NULL,
        FIELD_IO_PRIORITY, field_io_stack, &field_io_tcb);
    communication_handle = xTaskCreateStatic(
        communication_task, "communication", COMMUNICATION_STACK_WORDS, NULL,
        COMMUNICATION_PRIORITY, communication_stack, &communication_tcb);
    datalog_task_handle = xTaskCreateStatic(
        datalog_task, "cm55_log_tx", DATALOG_STACK_WORDS, NULL,
        DATALOG_PRIORITY, datalog_stack, &datalog_tcb);
    timing_logger_handle = xTaskCreateStatic(
        timing_log_task, "timing_log", TIMING_LOG_STACK_WORDS, NULL,
        TIMING_LOG_PRIORITY, timing_log_stack, &timing_log_tcb);
    timing_log_task_handle = timing_logger_handle;

    if (supervisor_handle == NULL || field_io_handle == NULL ||
        communication_handle == NULL || datalog_task_handle == NULL ||
        timing_logger_handle == NULL)
        return false;

    gateway_i2c_bus_set_event_hook(i2c_event_from_isr, field_io_handle);
    gateway_spi_bus_set_event_hook(spi_event_from_isr,
                                   communication_handle);
    vTaskStartScheduler();
    return false;
}

/* Required by configSUPPORT_STATIC_ALLOCATION. */
void vApplicationGetIdleTaskMemory(StaticTask_t **tcb,
                                   StackType_t **stack,
                                   uint32_t *stack_size)
{
    static StaticTask_t idle_tcb;
    static StackType_t idle_stack[configMINIMAL_STACK_SIZE];

    *tcb = &idle_tcb;
    *stack = idle_stack;
    *stack_size = configMINIMAL_STACK_SIZE;
}

void vApplicationStackOverflowHook(TaskHandle_t task, char *task_name)
{
    (void)task;
    (void)task_name;
    taskDISABLE_INTERRUPTS();
    for (;;) { }
}

void vApplicationMallocFailedHook(void)
{
    taskDISABLE_INTERRUPTS();
    for (;;) { }
}
