/* Static FreeRTOS task topology for the CM33 gateway. */
#ifndef GATEWAY_RTOS_H
#define GATEWAY_RTOS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Timing diagnostics cross from the communication task to a lower-priority
 * logger. Motion RTU failures may include bounded raw TX/RX previews for frame
 * diagnosis; other events carry scalar details only. Durations
 * use the 1 ms RTOS tick; -1 means the stage was unavailable. */
#define GATEWAY_MOTION_RTU_PREVIEW_LENGTH (12U)
#define GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH (20U)
typedef enum {
    GATEWAY_DIAG_EVENT_SEND_OK = 1,
    GATEWAY_DIAG_EVENT_SEND_TIMEOUT,
    GATEWAY_DIAG_EVENT_SEND_COMMAND_TIMEOUT,
    GATEWAY_DIAG_EVENT_PEER_CLOSE,
    GATEWAY_DIAG_EVENT_QUEUE_FAIL,
    GATEWAY_DIAG_EVENT_MODBUS_ADMIT,
    GATEWAY_DIAG_EVENT_MODBUS_SUMMARY,
    GATEWAY_DIAG_EVENT_MODBUS_RX_GAP,
    GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE,
    GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT,
    GATEWAY_DIAG_EVENT_PLC_WD_EXPIRED,
    GATEWAY_DIAG_EVENT_PLC_WD_SAFE_APPLIED,
    GATEWAY_DIAG_EVENT_W5500_CLOSE,
    GATEWAY_DIAG_EVENT_W5500_RESTART,
    GATEWAY_DIAG_EVENT_W5500_SPI_STATS,
    GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT,
    GATEWAY_DIAG_EVENT_MOTION_RTU_FAILURE,
    GATEWAY_DIAG_EVENT_MOTION_RTU_RESYNC,
    GATEWAY_DIAG_EVENT_MOTION_RTU_INVALID
} gateway_diag_event_t;

typedef enum {
    GATEWAY_W5500_CLOSE_SEND_DEADLINE = 1,
    GATEWAY_W5500_CLOSE_SEND_TIMEOUT,
    GATEWAY_W5500_CLOSE_PEER,
    GATEWAY_W5500_CLOSE_MALFORMED_STREAM,
    GATEWAY_W5500_CLOSE_MODBUS_IDLE_TIMEOUT,
    GATEWAY_W5500_CLOSE_OTHER,
    GATEWAY_W5500_CLOSE_ABNORMAL_STATUS
} gateway_w5500_close_reason_t;

typedef struct {
    uint32_t observed_ms;
    uint16_t transaction_id;
    uint8_t event;
    uint8_t socket_index;
    uint8_t unit_id;
    uint8_t function_code;
    uint8_t stage_flags;
    int32_t frame_complete_to_dispatch_ms;
    int32_t dispatch_to_ready_ms;
    int32_t ready_to_stage_ms;
    int32_t stage_to_commit_ms;
    int32_t commit_to_cr_send_ms;
    int32_t cr_send_to_observation_ms;
    int32_t ready_to_observation_ms;
    int32_t frame_complete_to_observation_ms;
    /* Event-specific scalar fields for deferred periodic/gap/watchdog logs. */
    uint32_t detail_a;
    uint32_t detail_b;
    uint32_t detail_c;
    uint32_t detail_d;
    uint32_t detail_e;
    uint32_t detail_f;
    uint32_t detail_g;
    uint32_t detail_h;
    uint32_t detail_i;
    uint32_t detail_j;
    uint32_t detail_k;
    uint32_t detail_l;
    uint32_t detail_m;
    uint32_t detail_n;
    uint32_t detail_o;
    uint32_t detail_p;
    uint32_t detail_q;
    uint32_t detail_r;
    uint16_t detail_tid;
    uint16_t detail_local_tid;
    uint8_t detail_socket;
    uint8_t detail_unit;
    uint8_t detail_function;
    uint8_t detail_previous_function;
    uint8_t detail_local_tx_valid;
    uint8_t detail_local_socket;
    uint8_t detail_local_function;
    uint8_t detail_clients;
    uint8_t detail_spi_byte0;
    uint8_t detail_spi_byte1;
    uint8_t detail_spi_byte2;
    uint8_t detail_manager_state;
    uint8_t detail_socket_state;
    uint8_t detail_action;
    uint16_t motion_rtu_tx_length;
    uint8_t motion_rtu_tx_preview_length;
    uint8_t motion_rtu_tx_preview[GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH];
    uint8_t motion_rtu_rx_preview_length;
    uint8_t motion_rtu_rx_preview[GATEWAY_MOTION_RTU_PREVIEW_LENGTH];
    /* Bounded snapshot of the relay send associated with a failure. */
    uint8_t relay_valid_flags;
    uint8_t relay_preflight_ir;
    uint8_t relay_post_ir;
    uint8_t relay_tx_preview_length;
    uint8_t relay_tx_preview[12];
    uint32_t relay_tx_length;
    uint32_t relay_preflight_ms;
    uint32_t relay_cr_send_ms;
    uint32_t relay_post_ir_ms;
} gateway_timing_diagnostic_t;

#define RELAY_DIAG_PRE_IR_VALID (1U << 0)
#define RELAY_DIAG_CR_SEND_VALID (1U << 1)
#define RELAY_DIAG_POST_IR_VALID (1U << 2)
#define RELAY_DIAG_TX_PREVIEW_VALID (1U << 3)

#define GATEWAY_TIMING_DIAG_QUEUE_CAPACITY (8U)
#define GATEWAY_TIMING_DIAG_TX_STAGE_VALID (1U << 0)
#define GATEWAY_TIMING_DIAG_TX_COMMIT_VALID (1U << 1)
#define GATEWAY_TIMING_DIAG_CR_SEND_VALID (1U << 2)
static inline uint8_t gateway_timing_diagnostic_priority(uint8_t event)
{
    switch ((gateway_diag_event_t)event) {
    case GATEWAY_DIAG_EVENT_MOTION_RTU_FAILURE:
    case GATEWAY_DIAG_EVENT_MOTION_RTU_RESYNC:
    case GATEWAY_DIAG_EVENT_MOTION_RTU_INVALID:
    case GATEWAY_DIAG_EVENT_SEND_TIMEOUT:
    case GATEWAY_DIAG_EVENT_SEND_COMMAND_TIMEOUT:
    case GATEWAY_DIAG_EVENT_QUEUE_FAIL:
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE:
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT:
    case GATEWAY_DIAG_EVENT_PLC_WD_EXPIRED:
    case GATEWAY_DIAG_EVENT_PLC_WD_SAFE_APPLIED:
    case GATEWAY_DIAG_EVENT_W5500_RESTART:
    case GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT:
        return 2U;
    case GATEWAY_DIAG_EVENT_SEND_OK:
    case GATEWAY_DIAG_EVENT_MODBUS_SUMMARY:
    case GATEWAY_DIAG_EVENT_MODBUS_RX_GAP:
        return 0U;
    default:
        return 1U;
    }
}

typedef struct {
    gateway_timing_diagnostic_t records[GATEWAY_TIMING_DIAG_QUEUE_CAPACITY];
    uint8_t head;
    uint8_t tail;
    uint8_t count;
    uint32_t dropped;
} gateway_timing_diagnostic_queue_t;

/* These bounded operations do no waiting or allocation. Production callers
 * serialize each operation with a short FreeRTOS critical section; the native
 * tests exercise the same queue logic without an RTOS. */
static inline bool gateway_timing_diagnostic_queue_push(
    gateway_timing_diagnostic_queue_t *queue,
    const gateway_timing_diagnostic_t *record)
{
    if (queue == NULL || record == NULL) return false;
    if (queue->count >= GATEWAY_TIMING_DIAG_QUEUE_CAPACITY) {
        uint8_t discard_offset = queue->count;
        const uint8_t incoming_priority =
            gateway_timing_diagnostic_priority(record->event);
        uint8_t lowest_priority = incoming_priority;

        /* Prefer retaining RTU faults/recovery traces over routine timing
         * samples, summaries, and other lower-priority records. */
        for (uint8_t offset = 0U; offset < queue->count; ++offset) {
            const uint8_t index = (uint8_t)(
                (queue->head + offset) % GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
            const uint8_t queued_priority =
                gateway_timing_diagnostic_priority(queue->records[index].event);
            if (queued_priority < incoming_priority &&
                (discard_offset == queue->count ||
                 queued_priority < lowest_priority)) {
                discard_offset = offset;
                lowest_priority = queued_priority;
            }
        }

        if (discard_offset == queue->count) {
            queue->dropped++;
            return false;
        }

        for (uint8_t offset = discard_offset;
             offset + 1U < queue->count; ++offset) {
            const uint8_t index = (uint8_t)(
                (queue->head + offset) %
                GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
            const uint8_t next = (uint8_t)(
                (queue->head + offset + 1U) %
                GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
            queue->records[index] = queue->records[next];
        }
        queue->tail = (uint8_t)((queue->tail +
            GATEWAY_TIMING_DIAG_QUEUE_CAPACITY - 1U) %
            GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
        queue->count--;
        queue->dropped++;
    }
    queue->records[queue->tail] = *record;
    queue->tail = (uint8_t)((queue->tail + 1U) %
                            GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    queue->count++;
    return true;
}

static inline bool gateway_timing_diagnostic_queue_pop(
    gateway_timing_diagnostic_queue_t *queue,
    gateway_timing_diagnostic_t *record)
{
    if (queue == NULL || record == NULL || queue->count == 0U) return false;
    *record = queue->records[queue->head];
    queue->head = (uint8_t)((queue->head + 1U) %
                            GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    queue->count--;
    return true;
}

/* Creates all statically allocated tasks and starts the scheduler.  A return
 * value is only possible if task creation or scheduler startup fails. */
bool gateway_rtos_start(void);

/* Commissioning-only periodic diagnostic, called from the communication
 * task so it remains visible if the low-priority datalog task stalls. */
void gateway_rtos_datalog_task_report(void);

/* Queue a diagnostic from a task context without waiting. False means the
 * bounded queue was full and the record was dropped. */
bool gateway_rtos_timing_diagnostic_enqueue(
    const gateway_timing_diagnostic_t *record);
uint32_t gateway_rtos_timing_diagnostic_dropped(void);
void gateway_rtos_timing_logger_notify(void);
uint32_t gateway_rtos_now_ms(void);

#endif
