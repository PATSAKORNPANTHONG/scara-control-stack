/* Deterministic three-axis MKS MoveJ coordinator.
 * CODESYS writes one coherent Unit-100 mailbox. This task owns the shared
 * half-duplex RTU bus and polls status, position and speed without blocking. */
#include "mks_motion_coordinator.h"

#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "gateway_config.h"
#include "gateway_io_map.h"
#include "gateway_rs485_uart.h"
#if defined(GATEWAY_USE_FREERTOS)
#include "FreeRTOS.h"
#include "gateway_rtos.h"
#include "task.h"
#endif
#include "modbus_protocol.h"
#include "modbus_rtu_bridge.h"
#include "modbus_tcp_bridge.h"

#define MKS_REG_CUMULATIVE_POSITION (0x0031U)
#define MKS_REG_IO_STATUS           (0x0034U)
#define MKS_REG_REALTIME_SPEED      (0x0032U)
#define MKS_REG_GO_HOME             (0x0091U)
#define MKS_REG_SET_CURRENT_ZERO    (0x0092U)
#define MKS_REG_STATUS              (0x00F1U)
#define MKS_REG_ENABLE              (0x00F3U)
#define MKS_REG_ABSOLUTE_COORDINATE (0x00F5U)
#define MKS_REG_READ_CONFIG         (0x1147U)
#define MKS_CONFIG_READ_REGISTERS   (19U)
/* FC04/0x1147 response offsets (including the 3-byte Modbus header).
 * These are the read-response offsets, not the write-parameter byte numbers. */
#define MKS_CONFIG_HMTRIG_OFFSET    (21U)
#define MKS_CONFIG_HMDIR_OFFSET     (22U)
#define MKS_CONFIG_HMSPEED_OFFSET   (23U)
#define MKS_CONFIG_ENDLIMIT_OFFSET  (26U)
#define MKS_CONFIG_HM_MODE_OFFSET   (32U)
#define MKS_CONFIG_REMAP_OFFSET     (36U)
#define MKS_STATUS_STOPPED          (1U)
#define MKS_BACKGROUND_POLL_MS      (2U)
#define MKS_MOTION_POLL_MS          (10U)
#define MKS_MOVE_SPEED_POLL_MS      (250U)
/* A missed RTU reply must not stop a moving arm immediately.  Require a
 * bounded loss of *selected-axis* feedback before issuing the safety stop. */
#define MKS_FEEDBACK_MAX_AGE_MS     GATEWAY_MOTION_FEEDBACK_MAX_AGE_MS
#define MKS_TARGET_TOLERANCE_COUNTS (64)
#define MKS_MOVE_RETRY_DELAY_MS     (20U)
#define MKS_MOVE_RETRY_LIMIT        (1U)
#define MKS_HOME_OFFSET_START_RETRY_MS (750U)
#define MKS_HOME_OFFSET_START_RETRY_LIMIT (1U)
#define MKS_STOP_VERIFY_TIMEOUT_MS  (5000U)
#define MKS_POLL_RETRY_DELAY_MS     (20U)
#define MKS_POLL_RETRY_LIMIT        (1U)
#define MKS_BUS_OFFLINE_RECOVERY_MS (1000U)
#define MKS_BUS_RECOVERY_COOLDOWN_MS (5000U)
#define MKS_BUS_RECOVERY_MAX_ATTEMPTS (3U)
#define MKS_BUS_RECOVERY_SKIP_NOT_TERMINAL (1U)
#define MKS_BUS_RECOVERY_SKIP_RTU_BUSY (2U)
#define MKS_BUS_RECOVERY_SKIP_COOLDOWN (3U)
#define MKS_BUS_RECOVERY_SKIP_ATTEMPT_LIMIT (4U)
#define MKS_HOME_CONFIG_MAX_AGE_MS  (10000U)
#define MKS_HOME_STOP_CONFIRM_POLLS (2U)
#define MKS_HOME_BACKOFF_STALL_MS   (750U)
#define MKS_HOME_BACKOFF_RELEASE_MS (1500U)
#define MKS_HOME_BACKOFF_MIN_COUNTS (8)
#define MKS_MOTION_TRACE_CAPACITY   (176U)
#define MKS_MOTION_TRACE_SAMPLE_MS  (400U)
#define MKS_MOTION_TRACE_DRAIN_MS   (500U)
#define MKS_MOTION_TRACE_PDU_MAX    (14U)
#define MKS_MOTION_TRACE_RX_MAX     (12U)
#define MKS_BAUD_SCAN_COUNT         (5U)

static const uint32_t baud_scan_rates[MKS_BAUD_SCAN_COUNT] = {
    25000U, 38400U, 57600U, 115200U, 256000U
};

enum {
    MKS_MOTION_COMMAND_NONE = 0U,
    MKS_MOTION_COMMAND_MOVE_J = 1U,
    MKS_MOTION_COMMAND_ENABLE = 2U,
    MKS_MOTION_COMMAND_DISABLE = 3U,
    MKS_MOTION_COMMAND_STOP = 4U,
    MKS_MOTION_COMMAND_SET_CURRENT_ZERO = 5U,
    MKS_MOTION_COMMAND_GO_HOME = 6U,
    MKS_MOTION_COMMAND_RESET_FAULT = 7U,
    MKS_MOTION_COMMAND_READ_HOME_CONFIG = 8U,
    MKS_MOTION_COMMAND_SCAN_BAUD = 9U,
    MKS_MOTION_COMMAND_HOME_OFFSET = 10U,
    MKS_MOTION_COMMAND_SET_HOME_SPEED = 11U
};

enum {
    HOME_OFFSET_NONE = 0U,
    HOME_OFFSET_SEEKING = 1U,
    HOME_OFFSET_ENABLING = 2U,
    HOME_OFFSET_PRIMING = 3U,
    HOME_OFFSET_MOVING = 4U
};

enum {
    MKS_MOTION_STATE_IDLE = 0U,
    MKS_MOTION_STATE_DISPATCHING = 1U,
    MKS_MOTION_STATE_EXECUTING = 2U,
    MKS_MOTION_STATE_DONE = 3U,
    MKS_MOTION_STATE_FAULT = 4U,
    MKS_MOTION_STATE_STOPPING = 5U
};

enum {
    MKS_MOTION_FAULT_NONE = 0U,
    MKS_MOTION_FAULT_INVALID_COMMAND = 1U,
    MKS_MOTION_FAULT_RTU = 2U,
    MKS_MOTION_FAULT_TIMEOUT = 4U
};

typedef enum {
    TRANSACTION_NONE = 0,
    TRANSACTION_COMMAND,
    TRANSACTION_HOME_PRIME,
    TRANSACTION_STATUS,
    TRANSACTION_POSITION,
    TRANSACTION_SPEED,
    TRANSACTION_IO_STATUS,
    TRANSACTION_HOME_CONFIG,
    TRANSACTION_BAUD_SCAN,
    TRANSACTION_BACKOFF_RETRY,
    TRANSACTION_HOME_OFFSET_RETRY
} transaction_kind_t;

typedef struct {
    gateway_motion_command_t command;
    uint16_t accepted_sequence;
    uint16_t state;
    uint16_t fault;
    uint16_t online_mask;
    uint16_t ever_online_mask;
    int32_t actual_counts[3];
    uint16_t axis_status[3];
    uint16_t axis_io_status[3];
    int16_t axis_speed_rpm[3];
    uint8_t command_axis;
    uint8_t command_retry_count;
    uint8_t home_offset_phase;
    bool home_move_enable_pending;
    bool move_enable_phase;
    uint32_t command_retry_after_ms;
    uint8_t poll_axis;
    uint8_t poll_field;
    uint8_t poll_retry_count;
    uint32_t poll_retry_after_ms;
    uint8_t poll_valid_mask[3];
    uint8_t fresh_status_mask;
    uint8_t fresh_position_mask;
    uint8_t fresh_speed_mask;
    uint8_t speed_poll_attempted_mask;
    uint8_t fresh_io_mask;
    uint32_t last_status_ms[3];
    uint32_t last_position_ms[3];
    uint32_t last_speed_ms[3];
    uint32_t last_speed_poll_ms[3];
    uint32_t last_io_ms[3];
    uint32_t home_config_ms[3];
    uint16_t home_direction_mask;
    uint16_t home_trigger_high_mask;
    uint16_t home_limit_released_mask;
    uint16_t home_limit_seen_mask;
    uint16_t home_post_limit_position_mask;
    uint16_t home_prime_position_mask;
    uint16_t home_prime_issued_mask;
    uint16_t home_prime_active_mask;
    uint8_t home_prime_axis;
    uint8_t home_offset_retry_axis;
    uint16_t home_config_valid_mask;
    uint16_t home_speed_rpm[3];
    uint16_t home_end_limit_mask;
    uint16_t home_no_limit_mask;
    uint16_t home_input_remapped_mask;
    /* Joint 1 has a known safe retract polarity from the user's physical
     * test: decreasing absolute counts backs away from its active-low home
     * switch. Keep that switch interlock until a fresh IN_1 read releases. */
    uint16_t home_backoff_required_mask;
    uint16_t home_backoff_monitor_mask;
    uint16_t home_backoff_retry_pending_mask;
    uint16_t home_backoff_progress_mask;
    uint16_t home_offset_retry_monitor_mask;
    uint16_t home_offset_retry_pending_mask;
    uint8_t home_offset_retry_count[3];
    int32_t home_offset_retry_start_counts[3];
    uint32_t home_offset_retry_ack_ms[3];
    uint8_t home_backoff_retry_axis;
    uint8_t home_backoff_retry_count[3];
    int32_t home_backoff_start_counts[3];
    uint32_t home_backoff_ack_ms[3];
    uint8_t home_stopped_samples[3];
    uint8_t stop_confirmed_mask;
    bool stop_feedback_verification_pending;
    bool stop_feedback_verification_started;
    uint32_t stop_feedback_verification_started_ms;
    uint32_t started_ms;          /* Full command age reported to the host. */
    uint32_t timeout_started_ms;  /* Start of the current motion phase. */
    uint32_t last_poll_ms;
    uint32_t bus_offline_since_ms;
    uint32_t last_bus_recovery_ms;
    uint32_t last_bus_recovery_skip_ms;
    uint32_t bus_recovery_diag_dropped;
    uint8_t bus_recovery_attempt_count;
    uint8_t bus_recovery_skip_reason;
    bool bus_offline_timing;
    bool bus_recovery_skip_logged;
    bool baud_scan_active;
    bool baud_scan_cancel_requested;
    uint8_t baud_scan_index;
    uint8_t baud_scan_axis;
    uint8_t baud_scan_current_mask;
    uint32_t baud_scan_result_bits;
    bool rtu_pending;
    transaction_kind_t transaction;
    uint32_t rtu_started_ms;
    uint32_t last_rtu_elapsed_ms;
    uint16_t last_rtu_register;
    uint16_t last_rtu_quantity;
    uint8_t last_rtu_unit;
    uint8_t last_rtu_function;
    uint8_t last_rtu_result;
    uint8_t last_rtu_pdu_length;
    uint8_t last_rtu_response_length;
    uint8_t last_rtu_response_stored_length;
    uint8_t last_rtu_pdu[MKS_MOTION_TRACE_PDU_MAX];
    uint8_t last_rtu_response[MKS_MOTION_TRACE_RX_MAX];
} motion_context_t;

/* Motion trace is buffered in RAM while the half-duplex RTU owner is active.
 * After terminal completion, records are copied to a bounded queue for the
 * lower-priority logger task; the communication task never waits on UART. */
typedef enum {
    TRACE_HOME_REQUEST = 1,
    TRACE_HOME_TX,
    TRACE_HOME_ACK,
    TRACE_HOME_INPUT,
    TRACE_HOME_PRIME_TX,
    TRACE_HOME_PRIME_ACK,
    TRACE_HOME_DONE,
    TRACE_HOME_FAULT,
    TRACE_MOVE_REQUEST,
    TRACE_MOVE_TX,
    TRACE_MOVE_ACK,
    TRACE_HOME_SAMPLE,
    TRACE_MOVE_SAMPLE,
    TRACE_MOVE_DONE,
    TRACE_MOVE_TIMEOUT,
    TRACE_MOVE_FAULT,
    TRACE_HOME_OFFSET_ENABLE_TX,
    TRACE_HOME_OFFSET_ENABLE_ACK,
    TRACE_HOME_OFFSET_DONE,
    TRACE_MOVE_ENABLE_TX,
    TRACE_MOVE_ENABLE_ACK,
    TRACE_HOME_BACKOFF_RETRY_TX,
    TRACE_HOME_BACKOFF_RETRY_ACK,
    TRACE_HOME_BACKOFF_RELEASE,
    TRACE_HOME_BACKOFF_FAULT,
    TRACE_HOME_OFFSET_RETRY_TX,
    TRACE_HOME_OFFSET_RETRY_ACK,
    TRACE_HOME_OFFSET_RETRY_FAULT,
    TRACE_RTU_ERROR,
    TRACE_RTU_MALFORMED,
    TRACE_FEEDBACK_STALE,
    TRACE_HOME_INTERRUPTED,
    TRACE_BUS_RECOVERY_ATTEMPT,
    TRACE_BUS_RECOVERY_SKIPPED
} motion_trace_event_t;

typedef struct {
    uint32_t time_ms;
    uint32_t elapsed_ms;
    uint32_t delta_ms;
    uint32_t rtu_elapsed_ms;
    uint32_t rtu_trace_id;
    uint32_t rtu_tx_ms;
    uint32_t rtu_first_rx_after_tx_ms;
    uint32_t rtu_rx_span_ms;
    uint32_t rtu_max_service_gap_ms;
    uint32_t rtu_baud_rate;
    uint32_t timeout_ms;
    int32_t actual;
    int32_t target;
    int32_t targets[3];
    int32_t error;
    uint16_t sequence;
    uint16_t status_age_ms;
    uint16_t position_age_ms;
    uint16_t status;
    uint16_t io_status;
    uint16_t auxiliary;
    uint16_t acceleration;
    uint16_t speed_rpm;
    uint16_t io_age_ms;
    uint16_t home_speed_rpm;
    uint16_t home_config_age_ms;
    uint16_t rtu_register;
    uint16_t rtu_quantity;
    uint16_t rtu_response_length;
    uint16_t rtu_expected_response_length;
    uint8_t feedback_valid_mask; /* status/position sample has ever succeeded */
    uint8_t feedback_fresh_mask; /* corresponding sample age is below 700 ms */
    uint8_t home_config_flags;
    uint8_t home_phase;
    uint8_t event;
    uint8_t axis;
    uint8_t flags;
    uint8_t command;
    uint8_t axis_mask;
    uint8_t rtu_unit;
    uint8_t rtu_function;
    uint8_t rtu_result;
    uint8_t rtu_pending;
    uint8_t rtu_tx_completed;
    uint8_t rtu_first_rx_seen;
    uint8_t rtu_owner;
    uint8_t rtu_trace_reason;
    uint8_t rtu_pdu_length;
    uint8_t rtu_response_stored_length;
    uint8_t home_config_valid;
    uint8_t motion_state;
    uint8_t rtu_pdu[MKS_MOTION_TRACE_PDU_MAX];
    uint8_t rtu_response[MKS_MOTION_TRACE_RX_MAX];
} motion_trace_record_t;

#define MKS_MOTION_TRACE_OUTPUT_QUEUE_CAPACITY (8U)
typedef struct {
    motion_trace_record_t record;
    uint32_t dropped;
    bool print_header;
    bool print_end;
} motion_trace_output_t;

static motion_trace_output_t motion_trace_output_queue[
    MKS_MOTION_TRACE_OUTPUT_QUEUE_CAPACITY];
static uint8_t motion_trace_output_head;
static uint8_t motion_trace_output_tail;
static uint8_t motion_trace_output_count;

static motion_context_t context;
static motion_trace_record_t motion_trace[MKS_MOTION_TRACE_CAPACITY];
static uint8_t motion_trace_head;
static uint8_t motion_trace_tail;
static uint8_t motion_trace_count;
static bool motion_trace_capture;
static bool motion_trace_home_armed;
static bool motion_trace_report_pending;
static uint32_t motion_trace_last_sample_ms;
static uint32_t motion_trace_last_drain_ms;
static uint32_t motion_trace_start_ms;
static uint32_t motion_trace_last_record_ms;
static uint32_t motion_trace_dropped;
static uint8_t motion_trace_axis;
static bool motion_trace_header_printed;

static bool motion_trace_output_push(const motion_trace_output_t *output)
{
    bool queued = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    if (motion_trace_output_count < MKS_MOTION_TRACE_OUTPUT_QUEUE_CAPACITY) {
        motion_trace_output_queue[motion_trace_output_tail] = *output;
        motion_trace_output_tail = (uint8_t)(
            (motion_trace_output_tail + 1U) %
            MKS_MOTION_TRACE_OUTPUT_QUEUE_CAPACITY);
        motion_trace_output_count++;
        queued = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return queued;
}

static void queue_bus_recovery_diagnostic(uint32_t now_ms, uint8_t event,
                                          uint8_t reason, bool success)
{
    motion_trace_output_t output;

    memset(&output, 0, sizeof(output));
    output.record.time_ms = now_ms;
    output.record.sequence = context.accepted_sequence;
    output.record.motion_state = (uint8_t)context.state;
    output.record.event = event;
    output.record.feedback_valid_mask = (uint8_t)(context.online_mask & 0x07U);
    output.record.feedback_fresh_mask =
        (uint8_t)(context.ever_online_mask & 0x07U);
    output.record.flags = context.bus_recovery_attempt_count;
    output.record.auxiliary = event == TRACE_BUS_RECOVERY_ATTEMPT ?
                              (success ? 1U : 0U) : reason;
    output.dropped = context.bus_recovery_diag_dropped;
    if (!motion_trace_output_push(&output)) {
        context.bus_recovery_diag_dropped++;
        return;
    }
    context.bus_recovery_diag_dropped = 0U;
#if defined(GATEWAY_USE_FREERTOS)
    gateway_rtos_timing_logger_notify();
#endif
}

static bool motion_trace_output_pop(motion_trace_output_t *output)
{
    bool available = false;
#if defined(GATEWAY_USE_FREERTOS)
    taskENTER_CRITICAL();
#endif
    if (motion_trace_output_count != 0U) {
        *output = motion_trace_output_queue[motion_trace_output_head];
        motion_trace_output_head = (uint8_t)(
            (motion_trace_output_head + 1U) %
            MKS_MOTION_TRACE_OUTPUT_QUEUE_CAPACITY);
        motion_trace_output_count--;
        available = true;
    }
#if defined(GATEWAY_USE_FREERTOS)
    taskEXIT_CRITICAL();
#endif
    return available;
}

static bool elapsed(uint32_t now_ms, uint32_t then_ms, uint32_t interval_ms);
static bool rtu_idle(void);
static bool home_offset_move_active(void);
static bool start_home_offset_retry(uint8_t axis, uint32_t now_ms);

static const char *motion_trace_event_name(uint8_t event)
{
    switch ((motion_trace_event_t)event) {
    case TRACE_HOME_REQUEST: return "HOME_REQ";
    case TRACE_HOME_TX: return "HOME_TX";
    case TRACE_HOME_ACK: return "HOME_ACK";
    case TRACE_HOME_INPUT: return "HOME_IN1";
    case TRACE_HOME_PRIME_TX: return "HOME_PRIME_TX";
    case TRACE_HOME_PRIME_ACK: return "HOME_PRIME_ACK";
    case TRACE_HOME_DONE: return "HOME_DONE";
    case TRACE_HOME_FAULT: return "HOME_FAULT";
    case TRACE_MOVE_REQUEST: return "MOVE_REQ";
    case TRACE_MOVE_TX: return "MOVE_FC10_TX";
    case TRACE_MOVE_ACK: return "MOVE_FC10_ACK";
    case TRACE_HOME_SAMPLE: return "HOME_SAMPLE";
    case TRACE_MOVE_SAMPLE: return "MOVE_SAMPLE";
    case TRACE_MOVE_DONE: return "MOVE_DONE";
    case TRACE_MOVE_TIMEOUT: return "MOVE_TIMEOUT";
    case TRACE_MOVE_FAULT: return "MOVE_FAULT";
    case TRACE_HOME_OFFSET_ENABLE_TX: return "HOME_OFFSET_ENABLE_TX";
    case TRACE_HOME_OFFSET_ENABLE_ACK: return "HOME_OFFSET_ENABLE_ACK";
    case TRACE_HOME_OFFSET_DONE: return "HOME_OFFSET_DONE";
    case TRACE_MOVE_ENABLE_TX: return "MOVE_ENABLE_TX";
    case TRACE_MOVE_ENABLE_ACK: return "MOVE_ENABLE_ACK";
    case TRACE_HOME_BACKOFF_RETRY_TX: return "HOME_BACKOFF_RETRY_TX";
    case TRACE_HOME_BACKOFF_RETRY_ACK: return "HOME_BACKOFF_RETRY_ACK";
    case TRACE_HOME_BACKOFF_RELEASE: return "HOME_BACKOFF_RELEASE";
    case TRACE_HOME_BACKOFF_FAULT: return "HOME_BACKOFF_FAULT";
    case TRACE_HOME_OFFSET_RETRY_TX: return "HOME_OFFSET_RETRY_TX";
    case TRACE_HOME_OFFSET_RETRY_ACK: return "HOME_OFFSET_RETRY_ACK";
    case TRACE_HOME_OFFSET_RETRY_FAULT: return "HOME_OFFSET_RETRY_FAULT";
    case TRACE_RTU_ERROR: return "RTU_ERROR";
    case TRACE_RTU_MALFORMED: return "RTU_MALFORMED";
    case TRACE_FEEDBACK_STALE: return "FEEDBACK_STALE";
    case TRACE_HOME_INTERRUPTED: return "HOME_INTERRUPTED";
    case TRACE_BUS_RECOVERY_ATTEMPT: return "BUS_RECOVERY_ATTEMPT";
    case TRACE_BUS_RECOVERY_SKIPPED: return "BUS_RECOVERY_SKIPPED";
    default: return "UNKNOWN";
    }
}

static const char *bus_recovery_skip_reason_name(uint8_t reason)
{
    switch (reason) {
    case MKS_BUS_RECOVERY_SKIP_NOT_TERMINAL: return "NOT_TERMINAL";
    case MKS_BUS_RECOVERY_SKIP_RTU_BUSY: return "RTU_BUSY";
    case MKS_BUS_RECOVERY_SKIP_COOLDOWN: return "COOLDOWN";
    case MKS_BUS_RECOVERY_SKIP_ATTEMPT_LIMIT: return "ATTEMPT_LIMIT";
    default: return "NONE";
    }
}

static const char *motion_trace_home_phase_name(uint8_t phase)
{
    switch (phase) {
    case HOME_OFFSET_SEEKING: return "SEEK";
    case HOME_OFFSET_ENABLING: return "ENABLE";
    case HOME_OFFSET_PRIMING: return "PRIME";
    case HOME_OFFSET_MOVING: return "OFFSET";
    default: return "NONE";
    }
}

static const char *motion_trace_state_name(uint8_t state)
{
    switch (state) {
    case MKS_MOTION_STATE_IDLE: return "IDLE";
    case MKS_MOTION_STATE_DISPATCHING: return "DISPATCH";
    case MKS_MOTION_STATE_EXECUTING: return "EXEC";
    case MKS_MOTION_STATE_DONE: return "DONE";
    case MKS_MOTION_STATE_FAULT: return "FAULT";
    case MKS_MOTION_STATE_STOPPING: return "STOPPING";
    default: return "?";
    }
}

static const char *motion_trace_fault_reason(uint8_t event, uint16_t auxiliary)
{
    if (event == TRACE_FEEDBACK_STALE) {
        switch (auxiliary) {
        case 0x01U: return "status-unavailable";
        case 0x02U: return "status-stale";
        case 0x04U: return "position-unavailable";
        case 0x08U: return "position-stale";
        case 0x05U: return "status+position-unavailable";
        case 0x06U: return "status-unavailable+position-stale";
        case 0x09U: return "status-stale+position-unavailable";
        case 0x0AU: return "status+position-stale";
        default: return "feedback-stale";
        }
    }
    if (event == TRACE_HOME_BACKOFF_FAULT) {
        switch (auxiliary) {
        case 1U: return "unsafe-direction-while-limit-active";
        case 2U: return "offset-target-not-away-from-limit";
        case 3U: return "encoder-moved-toward-limit";
        case 4U: return "acknowledged-retract-did-not-start";
        case 5U: return "offset-finished-before-limit-release";
        case 6U: return "limit-did-not-release";
        default: return "home-backoff-fault";
        }
    }
    if (event == TRACE_HOME_OFFSET_RETRY_FAULT)
        return "absolute-offset-start-retry-exhausted";
    if (event == TRACE_HOME_INTERRUPTED)
        return "stop-requested";
    if (event == TRACE_RTU_ERROR)
        return "rtu-transaction-failed";
    if (event == TRACE_RTU_MALFORMED)
        return "rtu-response-invalid";
    return "-";
}

static bool motion_trace_event_has_packet(uint8_t event)
{
    switch ((motion_trace_event_t)event) {
    case TRACE_HOME_TX:
    case TRACE_HOME_ACK:
    case TRACE_HOME_INPUT:
    case TRACE_HOME_PRIME_TX:
    case TRACE_HOME_PRIME_ACK:
    case TRACE_MOVE_TX:
    case TRACE_MOVE_ACK:
    case TRACE_HOME_OFFSET_ENABLE_TX:
    case TRACE_HOME_OFFSET_ENABLE_ACK:
    case TRACE_MOVE_ENABLE_TX:
    case TRACE_MOVE_ENABLE_ACK:
    case TRACE_HOME_BACKOFF_RETRY_TX:
    case TRACE_HOME_BACKOFF_RETRY_ACK:
    case TRACE_HOME_BACKOFF_RELEASE:
    case TRACE_HOME_OFFSET_RETRY_TX:
    case TRACE_HOME_OFFSET_RETRY_ACK:
    case TRACE_RTU_ERROR:
    case TRACE_RTU_MALFORMED:
        return true;
    default:
        return false;
    }
}

static const char *motion_trace_rtu_result_name(uint8_t result)
{
    switch ((modbus_rtu_result_t)result) {
    case MODBUS_RTU_IDLE: return "idle";
    case MODBUS_RTU_PENDING: return "pending";
    case MODBUS_RTU_SUCCESS: return "success";
    case MODBUS_RTU_BROADCAST_SENT: return "broadcast-sent";
    case MODBUS_RTU_FAILURE: return "failure";
    default: return "unknown";
    }
}

static const char *motion_trace_rtu_reason_name(uint8_t reason)
{
    switch ((modbus_rtu_trace_reason_t)reason) {
    case MODBUS_RTU_TRACE_SUCCESS: return "success";
    case MODBUS_RTU_TRACE_EMPTY_TIMEOUT: return "empty-timeout";
    case MODBUS_RTU_TRACE_INVALID_FRAME: return "invalid-frame";
    case MODBUS_RTU_TRACE_TX_TIMEOUT: return "tx-timeout";
    case MODBUS_RTU_TRACE_CANCELLED: return "cancelled";
    case MODBUS_RTU_TRACE_BROADCAST_SENT: return "broadcast-sent";
    default: return "none";
    }
}

static const char *motion_trace_rtu_owner_name(uint8_t owner)
{
    switch (owner) {
    case 1U: return "tcp";
    case 2U: return "safety";
    default: return "none";
    }
}

static void motion_trace_clear(void)
{
    motion_trace_head = 0U;
    motion_trace_tail = 0U;
    motion_trace_count = 0U;
    motion_trace_report_pending = false;
    motion_trace_last_sample_ms = 0U;
    motion_trace_last_drain_ms = 0U;
    motion_trace_start_ms = 0U;
    motion_trace_last_record_ms = 0U;
    motion_trace_dropped = 0U;
    motion_trace_axis = 0U;
    motion_trace_header_printed = false;
}

static void motion_trace_add(uint8_t event, uint8_t axis, uint32_t now_ms,
                             uint16_t auxiliary)
{
    motion_trace_record_t *record;
    int64_t error = 0;
    uint16_t status_age = UINT16_MAX;
    uint16_t position_age = UINT16_MAX;
    uint8_t flags = 0U;

    if (!motion_trace_capture) return;
    if (motion_trace_count >= MKS_MOTION_TRACE_CAPACITY) {
        motion_trace_tail = (uint8_t)((motion_trace_tail + 1U) %
                                      MKS_MOTION_TRACE_CAPACITY);
        motion_trace_count--;
        motion_trace_dropped++;
    }
    record = &motion_trace[motion_trace_head];
    memset(record, 0, sizeof(*record));
    record->time_ms = now_ms;
    record->elapsed_ms = now_ms - motion_trace_start_ms;
    record->delta_ms = now_ms - motion_trace_last_record_ms;
    motion_trace_last_record_ms = now_ms;
    record->sequence = context.command.sequence;
    record->event = event;
    record->axis = axis;
    record->auxiliary = auxiliary;
    record->command = context.command.command;
    record->axis_mask = (uint8_t)context.command.axis_mask;
    record->home_phase = context.home_offset_phase;
    record->motion_state = context.state;
    record->timeout_ms = context.command.timeout_ms;
    memcpy(record->targets, context.command.target_counts,
           sizeof(record->targets));
    record->rtu_elapsed_ms = context.last_rtu_elapsed_ms;
    record->rtu_register = context.last_rtu_register;
    record->rtu_quantity = context.last_rtu_quantity;
    record->rtu_response_length = context.last_rtu_response_length;
    record->rtu_unit = context.last_rtu_unit;
    record->rtu_function = context.last_rtu_function;
    record->rtu_result = context.last_rtu_result;
    record->rtu_pending = context.rtu_pending ? 1U : 0U;
    record->rtu_pdu_length = context.last_rtu_pdu_length;
    record->rtu_response_stored_length =
        context.last_rtu_response_stored_length;
    memcpy(record->rtu_pdu, context.last_rtu_pdu,
           sizeof(record->rtu_pdu));
    memcpy(record->rtu_response, context.last_rtu_response,
           sizeof(record->rtu_response));
    if (event == TRACE_RTU_ERROR || event == TRACE_RTU_MALFORMED) {
        modbus_rtu_trace_t rtu_trace;
        if (modbus_rtu_bridge_get_last_trace(&rtu_trace)) {
            record->rtu_trace_id = rtu_trace.transaction_id;
            record->rtu_tx_ms = rtu_trace.tx_completed ?
                rtu_trace.tx_completed_ms - rtu_trace.tx_started_ms : 0U;
            record->rtu_first_rx_after_tx_ms =
                rtu_trace.first_rx_seen && rtu_trace.tx_completed ?
                rtu_trace.first_rx_ms - rtu_trace.tx_completed_ms : 0U;
            record->rtu_rx_span_ms = rtu_trace.first_rx_seen ?
                rtu_trace.last_rx_ms - rtu_trace.first_rx_ms : 0U;
            record->rtu_max_service_gap_ms =
                rtu_trace.max_service_gap_ms;
            record->rtu_baud_rate = rtu_trace.baud_rate;
            record->rtu_expected_response_length =
                rtu_trace.expected_response_length;
            record->rtu_tx_completed = rtu_trace.tx_completed ? 1U : 0U;
            record->rtu_first_rx_seen = rtu_trace.first_rx_seen ? 1U : 0U;
            record->rtu_owner = rtu_trace.owner;
            record->rtu_trace_reason = rtu_trace.reason;
            /* Failed RTU frames are not returned by take_response(). Keep a
             * bounded raw preview so CRC/Unit/FC/echo mismatches are visible. */
            if (record->rtu_response_length == 0U &&
                rtu_trace.response_length != 0U) {
                const uint16_t preview_length = rtu_trace.response_length <
                    MKS_MOTION_TRACE_RX_MAX ? rtu_trace.response_length :
                    MKS_MOTION_TRACE_RX_MAX;
                record->rtu_response_length = rtu_trace.response_length;
                record->rtu_response_stored_length = (uint8_t)preview_length;
                memcpy(record->rtu_response, rtu_trace.response_preview,
                       preview_length);
            }
        }
    }
    record->acceleration = context.command.acceleration;
    record->home_config_flags = 0U;
    record->io_age_ms = UINT16_MAX;
    if (axis < 3U) {
        const uint8_t bit = (uint8_t)(1U << axis);
        const uint8_t valid_feedback = context.poll_valid_mask[axis];
        record->actual = context.actual_counts[axis];
        record->target = context.command.target_counts[axis];
        if (event == TRACE_HOME_PRIME_TX || event == TRACE_HOME_PRIME_ACK)
            record->target = record->actual;
        record->status = context.axis_status[axis];
        record->io_status = context.axis_io_status[axis];
        record->speed_rpm = (uint16_t)context.command.axis_speed_rpm[axis];
        if ((context.fresh_io_mask & bit) != 0U) {
            const uint32_t age = now_ms - context.last_io_ms[axis];
            record->io_age_ms = age > UINT16_MAX ? UINT16_MAX : (uint16_t)age;
        }
        if ((context.home_config_valid_mask & bit) != 0U) {
            const uint32_t config_age = now_ms - context.home_config_ms[axis];
            record->home_config_valid = 1U;
            record->home_speed_rpm = context.home_speed_rpm[axis];
            record->home_config_age_ms =
                config_age > UINT16_MAX ? UINT16_MAX : (uint16_t)config_age;
            if ((context.home_trigger_high_mask & bit) != 0U)
                record->home_config_flags |= 0x01U;
            if ((context.home_end_limit_mask & bit) != 0U)
                record->home_config_flags |= 0x02U;
            if ((context.home_no_limit_mask & bit) != 0U)
                record->home_config_flags |= 0x04U;
            if ((context.home_input_remapped_mask & bit) != 0U)
                record->home_config_flags |= 0x08U;
        }
        if ((valid_feedback & 0x01U) != 0U) {
            const uint32_t age = now_ms - context.last_status_ms[axis];
            status_age = age > UINT16_MAX ? UINT16_MAX : (uint16_t)age;
            record->feedback_valid_mask |= 0x01U;
            if (age < MKS_FEEDBACK_MAX_AGE_MS)
                record->feedback_fresh_mask |= 0x01U;
        }
        if ((valid_feedback & 0x02U) != 0U) {
            const uint32_t age = now_ms - context.last_position_ms[axis];
            position_age = age > UINT16_MAX ? UINT16_MAX : (uint16_t)age;
            record->feedback_valid_mask |= 0x02U;
            if (age < MKS_FEEDBACK_MAX_AGE_MS)
                record->feedback_fresh_mask |= 0x02U;
        }
        if ((context.fresh_status_mask & bit) != 0U)
            flags |= 0x04U;
        if ((context.fresh_position_mask & bit) != 0U)
            flags |= 0x08U;
        if (record->status == MKS_STATUS_STOPPED) flags |= 0x01U;
        error = (int64_t)record->target - record->actual;
        if ((context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
             home_offset_move_active() ||
             event == TRACE_HOME_PRIME_TX ||
             event == TRACE_HOME_PRIME_ACK) &&
            error <= MKS_TARGET_TOLERANCE_COUNTS &&
            error >= -MKS_TARGET_TOLERANCE_COUNTS)
            flags |= 0x02U;
        if ((context.home_limit_released_mask & (uint16_t)bit) != 0U)
            flags |= 0x10U;
        if ((context.home_limit_seen_mask & (uint16_t)bit) != 0U)
            flags |= 0x20U;
        if ((context.home_prime_active_mask & (uint16_t)bit) != 0U)
            flags |= 0x40U;
        if ((context.home_direction_mask & (uint16_t)bit) != 0U)
            flags |= 0x80U;
    }
    if (error > INT32_MAX) record->error = INT32_MAX;
    else if (error < INT32_MIN) record->error = INT32_MIN;
    else record->error = (int32_t)error;
    record->status_age_ms = status_age;
    record->position_age_ms = position_age;
    record->flags = flags;
    motion_trace_head = (uint8_t)((motion_trace_head + 1U) %
                                  MKS_MOTION_TRACE_CAPACITY);
    motion_trace_count++;
}

static void motion_trace_finish(void)
{
    motion_trace_capture = false;
    motion_trace_home_armed = false;
    motion_trace_report_pending = motion_trace_count != 0U;
}

static void motion_trace_queue_rtu_failure(transaction_kind_t kind,
                                           uint8_t axis,
                                           modbus_rtu_result_t result,
                                           bool response_taken,
                                           uint32_t response_length,
                                           uint32_t now_ms)
{
    (void)axis;
    if (kind != TRANSACTION_COMMAND && kind != TRANSACTION_HOME_PRIME &&
        kind != TRANSACTION_HOME_CONFIG &&
        kind != TRANSACTION_BACKOFF_RETRY &&
        kind != TRANSACTION_HOME_OFFSET_RETRY)
        return;

#if defined(GATEWAY_USE_FREERTOS)
    {
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.event = GATEWAY_DIAG_EVENT_MOTION_RTU_FAILURE;
        record.observed_ms = now_ms;
        record.transaction_id = context.command.sequence;
        record.detail_a = context.command.command;
        record.detail_b = (uint32_t)kind;
        record.detail_c = (uint32_t)axis + 1U;
        record.detail_d = (uint32_t)result;
        record.detail_e = context.last_rtu_elapsed_ms;
        record.detail_f = response_length;
        record.detail_g = context.home_offset_phase;
        record.detail_h = response_taken ? 1U : 0U;
        {
            modbus_rtu_trace_t rtu_trace;
            if (modbus_rtu_bridge_get_last_trace(&rtu_trace)) {
                record.detail_i = rtu_trace.transaction_id;
                record.detail_j = rtu_trace.reason;
                record.detail_k = (uint32_t)rtu_trace.unit_id |
                    ((uint32_t)rtu_trace.function << 8U) |
                    ((uint32_t)rtu_trace.owner << 16U);
                record.detail_l = rtu_trace.expected_response_length;
                record.detail_m = rtu_trace.response_length;
                record.detail_n = (rtu_trace.tx_completed ? 1U : 0U) |
                    (rtu_trace.first_rx_seen ? 2U : 0U);
                record.detail_o = rtu_trace.tx_completed ?
                    rtu_trace.tx_completed_ms - rtu_trace.tx_started_ms : 0U;
                record.detail_p = rtu_trace.first_rx_seen &&
                    rtu_trace.tx_completed ?
                    rtu_trace.first_rx_ms - rtu_trace.tx_completed_ms : 0U;
                record.detail_q = rtu_trace.first_rx_seen ?
                    rtu_trace.last_rx_ms - rtu_trace.first_rx_ms : 0U;
                record.detail_r = rtu_trace.max_service_gap_ms;
                record.motion_rtu_tx_length = rtu_trace.request_length;
                record.motion_rtu_tx_preview_length =
                    rtu_trace.request_preview_length <
                        GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH ?
                    rtu_trace.request_preview_length :
                    GATEWAY_MOTION_RTU_TX_PREVIEW_LENGTH;
                if (record.motion_rtu_tx_preview_length != 0U)
                    memcpy(record.motion_rtu_tx_preview,
                           rtu_trace.request_preview,
                           record.motion_rtu_tx_preview_length);
                {
                    const uint16_t preview_length =
                        rtu_trace.response_length <
                            GATEWAY_MOTION_RTU_PREVIEW_LENGTH ?
                        rtu_trace.response_length :
                        GATEWAY_MOTION_RTU_PREVIEW_LENGTH;
                    record.motion_rtu_rx_preview_length =
                        (uint8_t)preview_length;
                    if (preview_length != 0U)
                        memcpy(record.motion_rtu_rx_preview,
                               rtu_trace.response_preview, preview_length);
                }
            }
        }
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    }
#else
    (void)result;
    (void)response_taken;
    (void)response_length;
    (void)now_ms;
#endif
}

static void motion_trace_begin_feedback_fault(uint32_t now_ms)
{
    if (motion_trace_capture) return;

    /* Standalone MOVE_J traces are normally disabled. Preserve the bounded
     * post-terminal drain policy, but start a fresh short trace when feedback
     * itself rejects or aborts a motion so the failure is diagnosable. */
    motion_trace_clear();
    motion_trace_capture = true;
    motion_trace_home_armed = false;
    motion_trace_start_ms = now_ms;
    motion_trace_last_record_ms = now_ms;
    motion_trace_last_sample_ms = now_ms;
}

static void motion_trace_print_record(const motion_trace_output_t *output)
{
    const motion_trace_record_t record = output->record;
    if (record.event == TRACE_BUS_RECOVERY_ATTEMPT) {
        printf("[MOTION-BUS-RECOVERY] ms=%lu seq=%u event=%s state=%s "
               "online=0x%02X ever=0x%02X attempts=%u/%u result=%s dropped=%lu\r\n",
               (unsigned long)record.time_ms,
               (unsigned int)record.sequence,
               motion_trace_event_name(record.event),
               motion_trace_state_name(record.motion_state),
               (unsigned int)record.feedback_valid_mask,
               (unsigned int)record.feedback_fresh_mask,
               (unsigned int)record.flags,
               (unsigned int)MKS_BUS_RECOVERY_MAX_ATTEMPTS,
               record.auxiliary != 0U ? "OK" : "FAILED",
               (unsigned long)output->dropped);
        return;
    }
    if (record.event == TRACE_BUS_RECOVERY_SKIPPED) {
        printf("[MOTION-BUS-RECOVERY] ms=%lu seq=%u event=%s state=%s "
               "online=0x%02X ever=0x%02X attempts=%u/%u skipped=%s dropped=%lu\r\n",
               (unsigned long)record.time_ms,
               (unsigned int)record.sequence,
               motion_trace_event_name(record.event),
               motion_trace_state_name(record.motion_state),
               (unsigned int)record.feedback_valid_mask,
               (unsigned int)record.feedback_fresh_mask,
               (unsigned int)record.flags,
               (unsigned int)MKS_BUS_RECOVERY_MAX_ATTEMPTS,
               bus_recovery_skip_reason_name((uint8_t)record.auxiliary),
               (unsigned long)output->dropped);
        return;
    }
    if (output->print_header) {
        printf("[MOTION-TRACE-BEGIN] seq=%u cmd=%u mask=0x%02X target=(%ld,%ld,%ld) "
               "moveRPM=%u accel=%u timeout=%lu capacity=%u dropped=%lu\r\n",
               (unsigned int)record.sequence, (unsigned int)record.command,
               (unsigned int)record.axis_mask,
               (long)record.targets[0], (long)record.targets[1],
               (long)record.targets[2],
               (unsigned int)record.speed_rpm,
               (unsigned int)record.acceleration,
               (unsigned long)record.timeout_ms,
               (unsigned int)MKS_MOTION_TRACE_CAPACITY,
               (unsigned long)output->dropped);
    }
    printf("[MOTION-TRACE] ms=%lu age=%lu dt=%lu seq=%u cmd=%u ps=%s phase=%s "
           "ev=%s axis=%u st=%u actual=%ld target=%ld err=%ld "
           "validS=%u validP=%u freshS=%u freshP=%u ageS=%u ageP=%u "
           "io=0x%04X ageI=%u limit=%s "
           "cfgAge=%u HmTrig=%s HmDir=%s HmSpeed=%u EndLimit=%u noLimit=%u remap=%u "
           "acc=%u moveRPM=%u flags=0x%02X aux=0x%04X why=%s "
           "lastRTU(pending=%u unit=%u fc=%02X reg=%04X q/v=%u result=%u/%s ms=%lu rxlen=%u) "
           "rtuDiag(id=%lu owner=%s reason=%s baud=%lu txDoneObserved=%u txMs=%lu firstRx=%u firstRxAfterTxObservedMs=%lu rxSpanObservedMs=%lu rx=%u/%u maxTaskGapMs=%lu) "
           "dropped=%lu\r\n",
           (unsigned long)record.time_ms,
           (unsigned long)record.elapsed_ms, (unsigned long)record.delta_ms,
           (unsigned int)record.sequence, (unsigned int)record.command,
           motion_trace_state_name(record.motion_state),
           motion_trace_home_phase_name(record.home_phase),
           motion_trace_event_name(record.event),
           record.axis < 3U ? (unsigned int)(record.axis + 1U) : 0U,
           (unsigned int)record.status, (long)record.actual,
           (long)record.target, (long)record.error,
           (unsigned int)((record.feedback_valid_mask & 0x01U) != 0U),
           (unsigned int)((record.feedback_valid_mask & 0x02U) != 0U),
           (unsigned int)((record.feedback_fresh_mask & 0x01U) != 0U),
           (unsigned int)((record.feedback_fresh_mask & 0x02U) != 0U),
           (unsigned int)record.status_age_ms,
           (unsigned int)record.position_age_ms,
           (unsigned int)record.io_status, (unsigned int)record.io_age_ms,
           record.home_config_valid == 0U || record.io_age_ms > 1000U ?
               "UNKNOWN" :
               (((record.io_status & 1U) != 0U) ==
                ((record.home_config_flags & 1U) != 0U) ? "ACTIVE" : "RELEASED"),
           (unsigned int)record.home_config_age_ms,
           (record.home_config_flags & 1U) != 0U ? "HIGH" : "LOW",
           (record.flags & 0x80U) != 0U ? "CCW" : "CW",
           (unsigned int)record.home_speed_rpm,
           (record.home_config_flags & 0x02U) != 0U ? 1U : 0U,
           (record.home_config_flags & 0x04U) != 0U ? 1U : 0U,
           (record.home_config_flags & 0x08U) != 0U ? 1U : 0U,
           (unsigned int)record.acceleration,
           (unsigned int)record.speed_rpm,
           (unsigned int)record.flags, (unsigned int)record.auxiliary,
           motion_trace_fault_reason(record.event, record.auxiliary),
           (unsigned int)record.rtu_pending,
           (unsigned int)record.rtu_unit,
           (unsigned int)record.rtu_function,
           (unsigned int)record.rtu_register,
           (unsigned int)record.rtu_quantity,
           (unsigned int)record.rtu_result,
           motion_trace_rtu_result_name(record.rtu_result),
           (unsigned long)record.rtu_elapsed_ms,
           (unsigned int)record.rtu_response_length,
           (unsigned long)record.rtu_trace_id,
           motion_trace_rtu_owner_name(record.rtu_owner),
           motion_trace_rtu_reason_name(record.rtu_trace_reason),
           (unsigned long)record.rtu_baud_rate,
           (unsigned int)record.rtu_tx_completed,
           (unsigned long)record.rtu_tx_ms,
           (unsigned int)record.rtu_first_rx_seen,
           (unsigned long)record.rtu_first_rx_after_tx_ms,
           (unsigned long)record.rtu_rx_span_ms,
           (unsigned int)record.rtu_response_length,
           (unsigned int)record.rtu_expected_response_length,
           (unsigned long)record.rtu_max_service_gap_ms,
           (unsigned long)output->dropped);
    if (motion_trace_event_has_packet(record.event) &&
        record.rtu_unit != 0U) {
        printf("[MOTION-RTU] seq=%u age=%lu unit=%u TX=",
               (unsigned int)record.sequence,
               (unsigned long)record.elapsed_ms,
               (unsigned int)record.rtu_unit);
        for (uint8_t i = 0U; i < record.rtu_pdu_length; ++i)
            printf("%02X%s", record.rtu_pdu[i],
                   i + 1U < record.rtu_pdu_length ? " " : "");
        printf(" RX(len=%u)=", (unsigned int)record.rtu_response_length);
        for (uint8_t i = 0U; i < record.rtu_response_stored_length; ++i)
            printf("%02X%s", record.rtu_response[i],
                   i + 1U < record.rtu_response_stored_length ? " " : "");
        if (record.rtu_response_length > record.rtu_response_stored_length)
            printf(" ...");
        printf(" result=%u dt=%lu ms\r\n",
               (unsigned int)record.rtu_result,
               (unsigned long)record.rtu_elapsed_ms);
    }
    if (output->print_end) {
        printf("[MOTION-TRACE-END] seq=%u dropped=%lu\r\n",
               (unsigned int)record.sequence,
               (unsigned long)output->dropped);
    }
}

bool mks_motion_coordinator_trace_logger_step(void)
{
    motion_trace_output_t output;
    if (!motion_trace_output_pop(&output)) return false;
    motion_trace_print_record(&output);
    return true;
}

static void motion_trace_drain(uint32_t now_ms)
{
    motion_trace_output_t output;
    if (!motion_trace_report_pending || motion_trace_count == 0U ||
        (context.state != MKS_MOTION_STATE_IDLE &&
         context.state != MKS_MOTION_STATE_DONE &&
         context.state != MKS_MOTION_STATE_FAULT) ||
        context.rtu_pending || modbus_rtu_bridge_safety_active() ||
        !rtu_idle() ||
        !elapsed(now_ms, motion_trace_last_drain_ms,
                 MKS_MOTION_TRACE_DRAIN_MS))
        return;

    memset(&output, 0, sizeof(output));
    output.record = motion_trace[motion_trace_tail];
    output.dropped = motion_trace_dropped;
    output.print_header = !motion_trace_header_printed;
    output.print_end = motion_trace_count == 1U;
    if (!motion_trace_output_push(&output)) return;

    motion_trace_tail = (uint8_t)((motion_trace_tail + 1U) %
                                  MKS_MOTION_TRACE_CAPACITY);
    motion_trace_count--;
    motion_trace_last_drain_ms = now_ms;
    motion_trace_header_printed = true;
    if (output.print_end) {
        motion_trace_report_pending = false;
        motion_trace_header_printed = false;
    }
#if defined(GATEWAY_USE_FREERTOS)
    gateway_rtos_timing_logger_notify();
#endif
}

static bool elapsed(uint32_t now_ms, uint32_t then_ms, uint32_t interval_ms)
{
    return (uint32_t)(now_ms - then_ms) >= interval_ms;
}

static uint16_t command_age_ms(uint32_t now_ms)
{
    const uint32_t age = now_ms - context.started_ms;
    return age > UINT16_MAX ? UINT16_MAX : (uint16_t)age;
}

static void refresh_online_mask(uint32_t now_ms)
{
    uint16_t missing_mask;
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t bit = (uint16_t)(1U << axis);
        if ((context.poll_valid_mask[axis] & 0x03U) == 0x03U &&
            !elapsed(now_ms, context.last_status_ms[axis],
                     MKS_FEEDBACK_MAX_AGE_MS) &&
            !elapsed(now_ms, context.last_position_ms[axis],
                     MKS_FEEDBACK_MAX_AGE_MS))
            context.online_mask |= bit;
        else
            context.online_mask &= (uint16_t)~bit;
    }
    context.ever_online_mask |= context.online_mask;

    missing_mask = (uint16_t)(context.ever_online_mask &
                              (uint16_t)~context.online_mask);
    if (missing_mask != 0U) {
        if (!context.bus_offline_timing) {
            context.bus_offline_since_ms = now_ms;
            context.bus_offline_timing = true;
        }
    } else {
        context.bus_offline_timing = false;
        context.bus_recovery_attempt_count = 0U;
        context.bus_recovery_skip_reason = 0U;
        context.bus_recovery_skip_logged = false;
    }
}

static void publish(uint32_t now_ms)
{
    uint16_t position_age_ms[3];
    uint16_t speed_age_ms[3];
    uint16_t status_age_ms[3];
    uint16_t speed_valid_mask = 0U;
    const uint16_t stop_success_mask =
        (uint16_t)(modbus_rtu_bridge_safety_success_mask() & 0x07U);
    const uint16_t stop_failure_mask =
        (uint16_t)(modbus_rtu_bridge_safety_failure_mask() & 0x07U);

    refresh_online_mask(now_ms);
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint8_t bit = (uint8_t)(1U << axis);
        const uint32_t position_age = now_ms - context.last_position_ms[axis];
        const uint32_t speed_age = now_ms - context.last_speed_ms[axis];
        const uint32_t status_age = now_ms - context.last_status_ms[axis];

        /* Telemetry reports the age of the latest successful sample. The
         * fresh position/status masks are cleared at command boundaries so move
         * completion requires post-dispatch feedback; do not let that
         * completion gate temporarily erase an otherwise recent measurement. */
        position_age_ms[axis] =
            ((context.poll_valid_mask[axis] & 0x02U) != 0U &&
             position_age < MKS_FEEDBACK_MAX_AGE_MS) ?
                (uint16_t)position_age : UINT16_MAX;
        speed_age_ms[axis] =
            ((context.fresh_speed_mask & bit) != 0U &&
             speed_age < MKS_FEEDBACK_MAX_AGE_MS) ?
                (uint16_t)speed_age : UINT16_MAX;
        status_age_ms[axis] =
            ((context.poll_valid_mask[axis] & 0x01U) != 0U &&
             status_age < MKS_FEEDBACK_MAX_AGE_MS) ?
                (uint16_t)status_age : UINT16_MAX;
        if (speed_age_ms[axis] != UINT16_MAX)
            speed_valid_mask |= (uint16_t)bit;
    }
    /* Publish the CMD8 configuration image before the terminal motion image.
     * FC04 clients may read between these map updates; this ordering ensures
     * any snapshot that observes the matching DONE sequence also sees its
     * matching Home Config masks. A snapshot between the calls still sees the
     * previous motion sequence and is rejected by the client's correlation
     * checks. */
    gateway_io_map_publish_home_config(context.home_direction_mask,
                                       context.home_config_valid_mask,
                                       context.home_end_limit_mask,
                                       context.home_no_limit_mask);
    gateway_io_map_publish_motion(context.accepted_sequence, now_ms,
                                   context.state,
                                   context.fault, context.online_mask,
                                   context.actual_counts,
                                   context.axis_status,
                                   context.axis_speed_rpm,
                                   position_age_ms, speed_age_ms,
                                   status_age_ms,
                                   speed_valid_mask,
                                   stop_success_mask, stop_failure_mask,
                                   command_age_ms(now_ms),
                                   context.command.command);
}

static bool axis_selected_for(const gateway_motion_command_t *command,
                              uint8_t axis)
{
    return (command->axis_mask & (uint16_t)(1U << axis)) != 0U;
}

static bool axis_selected(uint8_t axis)
{
    return axis_selected_for(&context.command, axis);
}

static bool home_seek_active(void)
{
    return context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
           (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
            (context.home_offset_phase == HOME_OFFSET_SEEKING ||
             context.home_offset_phase == HOME_OFFSET_PRIMING));
}

static bool home_offset_move_active(void)
{
    return context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
           context.home_offset_phase == HOME_OFFSET_MOVING;
}

static uint32_t background_poll_interval_ms(void)
{
    /* Slow only the non-safety feedback scans while absolute motion is
     * executing. The single RTU owner still serializes all requests; this
     * leaves more quiet time between scan traffic and command acknowledgments.
     * STOP verification, homing seek, idle monitoring, and fault recovery keep
     * the original cadence. The 700 ms freshness gate remains unchanged. */
    if (context.state == MKS_MOTION_STATE_EXECUTING &&
        (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
         home_offset_move_active()))
        return MKS_MOTION_POLL_MS;
    return MKS_BACKGROUND_POLL_MS;
}

static bool command_is_valid(const gateway_motion_command_t *command)
{
    if (command == NULL || command->axis_mask == 0U ||
        (command->axis_mask & (uint16_t)~0x0007U) != 0U)
        return false;
    if (command->command < MKS_MOTION_COMMAND_MOVE_J ||
        command->command > MKS_MOTION_COMMAND_SET_HOME_SPEED)
        return false;
    if ((command->command == MKS_MOTION_COMMAND_GO_HOME ||
         command->command == MKS_MOTION_COMMAND_READ_HOME_CONFIG) &&
        (command->axis_mask & (uint16_t)(command->axis_mask - 1U)) != 0U)
        return false;
    if (command->acceleration > 255U) return false;
    if (command->command == MKS_MOTION_COMMAND_MOVE_J) {
        if (command->speed_rpm == 0U || command->speed_rpm > 3000U ||
            command->timeout_ms == 0U)
            return false;
        for (uint8_t axis = 0U; axis < 3U; ++axis)
            if (axis_selected_for(command, axis) &&
                (command->axis_speed_rpm[axis] == 0U ||
                 command->axis_speed_rpm[axis] > 3000U))
                return false;
    }
    if (command->command == MKS_MOTION_COMMAND_GO_HOME &&
        command->timeout_ms == 0U)
        return false;
    if (command->command == MKS_MOTION_COMMAND_HOME_OFFSET &&
        (command->timeout_ms == 0U || command->speed_rpm == 0U ||
         command->speed_rpm > 3000U))
        return false;
    if (command->command == MKS_MOTION_COMMAND_HOME_OFFSET) {
        for (uint8_t axis = 0U; axis < 3U; ++axis)
            if (axis_selected_for(command, axis) &&
                (command->axis_speed_rpm[axis] == 0U ||
                 command->axis_speed_rpm[axis] > 3000U))
                return false;
    }
    if (command->command == MKS_MOTION_COMMAND_SET_HOME_SPEED) {
        for (uint8_t axis = 0U; axis < 3U; ++axis)
            if (axis_selected_for(command, axis) &&
                (command->axis_speed_rpm[axis] <= 0 ||
                 command->axis_speed_rpm[axis] > 3000U))
                return false;
    }
    if (command->command == MKS_MOTION_COMMAND_SCAN_BAUD &&
        command->axis_mask != 0x0007U)
        return false;
    return true;
}

static bool rtu_idle(void)
{
    return !context.rtu_pending && !modbus_tcp_bridge_busy() &&
           !modbus_rtu_bridge_safety_active() &&
           modbus_rtu_bridge_result() == MODBUS_RTU_IDLE;
}

static void recover_uart_if_feedback_outage(uint32_t now_ms)
{
    const bool terminal_state = context.state == MKS_MOTION_STATE_IDLE ||
                                context.state == MKS_MOTION_STATE_DONE ||
                                context.state == MKS_MOTION_STATE_FAULT;
    uint8_t skip_reason = 0U;

    if (!context.bus_offline_timing || context.ever_online_mask == 0U)
        return;

    if (!terminal_state)
        skip_reason = MKS_BUS_RECOVERY_SKIP_NOT_TERMINAL;
    else if (!rtu_idle())
        skip_reason = MKS_BUS_RECOVERY_SKIP_RTU_BUSY;
    else if (!elapsed(now_ms, context.bus_offline_since_ms,
                      MKS_BUS_OFFLINE_RECOVERY_MS))
        return;
    else if (context.bus_recovery_attempt_count >=
             MKS_BUS_RECOVERY_MAX_ATTEMPTS)
        skip_reason = MKS_BUS_RECOVERY_SKIP_ATTEMPT_LIMIT;
    else if (context.bus_recovery_attempt_count != 0U &&
             !elapsed(now_ms, context.last_bus_recovery_ms,
                      MKS_BUS_RECOVERY_COOLDOWN_MS))
        skip_reason = MKS_BUS_RECOVERY_SKIP_COOLDOWN;

    if (skip_reason != 0U) {
        context.bus_recovery_skip_reason = skip_reason;
        if (!context.bus_recovery_skip_logged ||
            elapsed(now_ms, context.last_bus_recovery_skip_ms,
                    MKS_BUS_RECOVERY_COOLDOWN_MS)) {
            queue_bus_recovery_diagnostic(now_ms,
                TRACE_BUS_RECOVERY_SKIPPED, skip_reason, false);
            context.bus_recovery_skip_logged = true;
            context.last_bus_recovery_skip_ms = now_ms;
        }
        return;
    }

    /* Recover the PSoC UART/SCB connected to ISO1450 only. Never reboot the
     * MCU or issue a broadcast to the MKS drives for a telemetry outage. */
    context.last_bus_recovery_ms = now_ms;
    context.poll_retry_count = 0U;
    context.last_poll_ms = now_ms;
    context.bus_recovery_attempt_count++;
    {
        const bool recovered = gateway_rs485_uart_recover();
        queue_bus_recovery_diagnostic(now_ms, TRACE_BUS_RECOVERY_ATTEMPT,
                                      0U, recovered);
    }
}

static bool start_pdu(uint8_t unit, const uint8_t *pdu, size_t length,
                      uint32_t now_ms, transaction_kind_t kind)
{
    if (!rtu_idle() || !modbus_rtu_bridge_start(unit, pdu, length, now_ms))
        return false;
    context.rtu_pending = true;
    context.transaction = kind;
    context.rtu_started_ms = now_ms;
    context.last_rtu_unit = unit;
    context.last_rtu_function = length > 0U ? pdu[0] : 0U;
    context.last_rtu_register = length >= 3U ? modbus_get_be16(&pdu[1]) : 0U;
    context.last_rtu_quantity = length >= 5U ? modbus_get_be16(&pdu[3]) : 0U;
    context.last_rtu_result = MODBUS_RTU_PENDING;
    context.last_rtu_elapsed_ms = 0U;
    context.last_rtu_response_length = 0U;
    context.last_rtu_response_stored_length = 0U;
    memset(context.last_rtu_response, 0, sizeof(context.last_rtu_response));
    context.last_rtu_pdu_length =
        (uint8_t)(length > sizeof(context.last_rtu_pdu) ?
                  sizeof(context.last_rtu_pdu) : length);
    memset(context.last_rtu_pdu, 0, sizeof(context.last_rtu_pdu));
    memcpy(context.last_rtu_pdu, pdu, context.last_rtu_pdu_length);
    return true;
}

static bool response_ok_for_write(const uint8_t *response, size_t length,
                                  uint16_t address, uint16_t quantity)
{
    return response != NULL && length == 8U &&
           response[1] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS &&
           modbus_get_be16(&response[2]) == address &&
           modbus_get_be16(&response[4]) == quantity;
}

static bool response_ok_for_single(const uint8_t *response, size_t length,
                                   uint16_t address, uint16_t value)
{
    return response != NULL && length == 8U &&
           response[1] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&response[2]) == address &&
           modbus_get_be16(&response[4]) == value;
}

static int32_t clamp_signed48_to_i32(const uint8_t *data)
{
    int64_t value = ((int64_t)data[0] << 40U) |
                    ((int64_t)data[1] << 32U) |
                    ((int64_t)data[2] << 24U) |
                    ((int64_t)data[3] << 16U) |
                    ((int64_t)data[4] << 8U) | data[5];
    if ((value & ((int64_t)1 << 47U)) != 0)
        value -= ((int64_t)1 << 48U);
    if (value > INT32_MAX) return INT32_MAX;
    if (value < INT32_MIN) return INT32_MIN;
    return (int32_t)value;
}

static bool start_axis_command(uint8_t axis, uint32_t now_ms)
{
    uint8_t pdu[14];
    uint16_t address;
    uint16_t value;
    const uint8_t unit = (uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis);

    if (context.command.command == MKS_MOTION_COMMAND_SET_HOME_SPEED) {
        const uint16_t bit = (uint16_t)(1U << axis);
        const uint16_t home_speed =
            (uint16_t)context.command.axis_speed_rpm[axis];
        /* MKS documents FC16 0x0090 as three registers with a five-byte
         * payload: HmTrig, HmDir, HmSpeed (16-bit), and EndLimit. Preserve
         * every currently-read setting except the requested HmSpeed. */
        pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
        modbus_put_be16(&pdu[1], 0x0090U);
        modbus_put_be16(&pdu[3], 3U);
        pdu[5] = 5U;
        pdu[6] = (context.home_trigger_high_mask & bit) != 0U ? 1U : 0U;
        pdu[7] = (context.home_direction_mask & bit) != 0U ? 1U : 0U;
        pdu[8] = (uint8_t)(home_speed >> 8U);
        pdu[9] = (uint8_t)home_speed;
        pdu[10] = (context.home_end_limit_mask & bit) != 0U ? 1U : 0U;
        return start_pdu(unit, pdu, 11U, now_ms, TRANSACTION_COMMAND);
    }

    /* A completed standalone HOME can leave the MKS driver in its post-limit
     * disabled state. Re-enable once before the first subsequent MOVE_J.
     * HOME+OFFSET already performs this step in its own phase. */
    if (context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
        context.move_enable_phase) {
        pdu[0] = MODBUS_FC_WRITE_SINGLE_REGISTER;
        modbus_put_be16(&pdu[1], MKS_REG_ENABLE);
        modbus_put_be16(&pdu[3], 1U);
        const bool started = start_pdu(unit, pdu, 5U, now_ms,
                                       TRANSACTION_COMMAND);
        if (started)
            motion_trace_add(TRACE_MOVE_ENABLE_TX, axis, now_ms,
                             MKS_REG_ENABLE);
        return started;
    }

    if (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
        home_offset_move_active()) {
        pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
        modbus_put_be16(&pdu[1], MKS_REG_ABSOLUTE_COORDINATE);
        modbus_put_be16(&pdu[3], 4U);
        pdu[5] = 8U;
        modbus_put_be16(&pdu[6], context.command.acceleration);
        modbus_put_be16(&pdu[8], context.command.axis_speed_rpm[axis]);
        pdu[10] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 24U);
        pdu[11] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 16U);
        pdu[12] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 8U);
        pdu[13] = (uint8_t)context.command.target_counts[axis];
        const bool started = start_pdu(unit, pdu, sizeof(pdu), now_ms,
                                       TRANSACTION_COMMAND);
        if (started && (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
                        home_offset_move_active()))
            motion_trace_add(TRACE_MOVE_TX, axis, now_ms,
                             context.command.axis_speed_rpm[axis]);
        return started;
    }

    if (context.command.command == MKS_MOTION_COMMAND_READ_HOME_CONFIG) {
        pdu[0] = MODBUS_FC_READ_INPUT_REGISTERS;
        modbus_put_be16(&pdu[1], MKS_REG_READ_CONFIG);
        modbus_put_be16(&pdu[3], MKS_CONFIG_READ_REGISTERS);
        return start_pdu(unit, pdu, 5U, now_ms, TRANSACTION_HOME_CONFIG);
    }

    pdu[0] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    if (context.command.command == MKS_MOTION_COMMAND_ENABLE ||
        (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
         context.home_offset_phase == HOME_OFFSET_ENABLING)) {
        address = MKS_REG_ENABLE; value = 1U;
    } else if (context.command.command == MKS_MOTION_COMMAND_DISABLE) {
        address = MKS_REG_ENABLE; value = 0U;
    } else if (context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
               (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                context.home_offset_phase == HOME_OFFSET_SEEKING)) {
        address = MKS_REG_GO_HOME; value = 1U;
    } else {
        address = MKS_REG_SET_CURRENT_ZERO; value = 1U;
    }
    modbus_put_be16(&pdu[1], address);
    modbus_put_be16(&pdu[3], value);
    {
        const bool started = start_pdu(unit, pdu, 5U, now_ms,
                                       TRANSACTION_COMMAND);
        if (started && context.command.command == MKS_MOTION_COMMAND_GO_HOME)
            motion_trace_add(TRACE_HOME_TX, axis, now_ms,
                             MKS_REG_GO_HOME);
        else if (started &&
                 context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                 context.home_offset_phase == HOME_OFFSET_ENABLING)
            motion_trace_add(TRACE_HOME_OFFSET_ENABLE_TX, axis, now_ms,
                             MKS_REG_ENABLE);
        return started;
    }
}

/* Prime MKS absolute-position mode immediately after HOME by commanding the
 * exact encoder coordinate just read from the drive. This is an intentional
 * no-op target: it exercises the first post-home FC10 path without adding a
 * new displacement. HOME is not reported complete until this is confirmed. */
static bool home_prime_feedback_fresh(uint8_t axis, uint32_t now_ms)
{
    const uint8_t bit = (uint8_t)(1U << axis);
    return axis < 3U &&
           (context.fresh_status_mask & bit) != 0U &&
           (context.fresh_position_mask & bit) != 0U &&
           !elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) &&
           !elapsed(now_ms, context.last_position_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS);
}

static bool start_home_prime(uint32_t now_ms)
{
    uint8_t pdu[14];
    uint8_t axis = 0U;
    while (axis < 3U && (!axis_selected(axis) ||
           (context.home_prime_issued_mask & (uint16_t)(1U << axis)) != 0U ||
           !home_prime_feedback_fresh(axis, now_ms)))
        axis++;
    if (axis >= 3U) return false;

    pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&pdu[1], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&pdu[3], 4U);
    pdu[5] = 8U;
    modbus_put_be16(&pdu[6], context.command.acceleration);
    modbus_put_be16(&pdu[8], context.command.speed_rpm != 0U ?
                              context.command.speed_rpm : 60U);
    pdu[10] = (uint8_t)((uint32_t)context.actual_counts[axis] >> 24U);
    pdu[11] = (uint8_t)((uint32_t)context.actual_counts[axis] >> 16U);
    pdu[12] = (uint8_t)((uint32_t)context.actual_counts[axis] >> 8U);
    pdu[13] = (uint8_t)context.actual_counts[axis];
    if (!start_pdu((uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis), pdu,
                   sizeof(pdu), now_ms, TRANSACTION_HOME_PRIME))
        return false;
    context.home_prime_axis = axis;
    context.home_prime_issued_mask |= (uint16_t)(1U << axis);
    context.fresh_status_mask &= (uint8_t)~(1U << axis);
    context.fresh_position_mask &= (uint8_t)~(1U << axis);
    motion_trace_add(TRACE_HOME_PRIME_TX, axis, now_ms,
                     (uint16_t)context.actual_counts[axis]);
    return true;
}

static bool home_input_asserted(uint8_t axis)
{
    const uint16_t bit = (uint16_t)(1U << axis);
    const bool input_high = (context.axis_io_status[axis] & 0x01U) != 0U;
    const bool trigger_high = (context.home_trigger_high_mask & bit) != 0U;
    return input_high == trigger_high;
}

/* Retry only the same absolute target: it cannot accumulate extra travel.
 * This path is intentionally limited to the already-verified Joint 1 retract
 * direction and only while its limit input still reads asserted. */
static bool start_home_backoff_retry(uint8_t axis, uint32_t now_ms)
{
    uint8_t pdu[14];
    const uint8_t unit = (uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis);

    pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&pdu[1], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&pdu[3], 4U);
    pdu[5] = 8U;
    modbus_put_be16(&pdu[6], context.command.acceleration);
    modbus_put_be16(&pdu[8], context.command.axis_speed_rpm[axis]);
    pdu[10] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 24U);
    pdu[11] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 16U);
    pdu[12] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 8U);
    pdu[13] = (uint8_t)context.command.target_counts[axis];
    if (!start_pdu(unit, pdu, sizeof(pdu), now_ms,
                   TRANSACTION_BACKOFF_RETRY))
        return false;

    context.home_backoff_retry_axis = axis;
    context.home_backoff_retry_pending_mask |= (uint16_t)(1U << axis);
    context.home_backoff_retry_count[axis]++;
    motion_trace_add(TRACE_HOME_BACKOFF_RETRY_TX, axis, now_ms,
                     context.command.axis_speed_rpm[axis]);
    return true;
}

static bool command_response_ok(const uint8_t *response, size_t length)
{
    switch (context.command.command) {
    case MKS_MOTION_COMMAND_MOVE_J:
        if (context.move_enable_phase)
            return response_ok_for_single(response, length,
                                          MKS_REG_ENABLE, 1U);
        return response_ok_for_write(response, length,
                                     MKS_REG_ABSOLUTE_COORDINATE, 4U);
    case MKS_MOTION_COMMAND_ENABLE:
        return response_ok_for_single(response, length, MKS_REG_ENABLE, 1U);
    case MKS_MOTION_COMMAND_DISABLE:
        return response_ok_for_single(response, length, MKS_REG_ENABLE, 0U);
    case MKS_MOTION_COMMAND_GO_HOME:
        return response_ok_for_single(response, length, MKS_REG_GO_HOME, 1U);
    case MKS_MOTION_COMMAND_HOME_OFFSET:
        if (context.home_offset_phase == HOME_OFFSET_SEEKING)
            return response_ok_for_single(response, length,
                                          MKS_REG_GO_HOME, 1U);
        if (context.home_offset_phase == HOME_OFFSET_ENABLING)
            return response_ok_for_single(response, length,
                                          MKS_REG_ENABLE, 1U);
        if (context.home_offset_phase == HOME_OFFSET_MOVING)
            return response_ok_for_write(response, length,
                                         MKS_REG_ABSOLUTE_COORDINATE, 4U);
        return false;
    case MKS_MOTION_COMMAND_SET_HOME_SPEED:
        return response_ok_for_write(response, length, 0x0090U, 3U);
    default:
        return response_ok_for_single(response, length,
                                      MKS_REG_SET_CURRENT_ZERO, 1U);
    }
}

static bool start_poll(uint32_t now_ms)
{
    uint8_t pdu[5];
    uint16_t address;
    uint16_t quantity;
    transaction_kind_t kind;

    /* STOP verification is deliberately status-only. Poll each axis until
     * it has returned a fresh STOPPED sample; position/speed telemetry cannot
     * stand in for physical stop confirmation. */
    if (context.state == MKS_MOTION_STATE_STOPPING &&
        context.stop_feedback_verification_pending) {
        uint8_t offset;
        uint8_t axis;
        for (offset = 0U; offset < 3U; ++offset) {
            axis = (uint8_t)((context.poll_axis + offset) % 3U);
            if ((context.stop_confirmed_mask & (uint8_t)(1U << axis)) == 0U)
                break;
        }
        if (offset >= 3U) return false;
        pdu[0] = MODBUS_FC_READ_INPUT_REGISTERS;
        modbus_put_be16(&pdu[1], MKS_REG_STATUS);
        modbus_put_be16(&pdu[3], 1U);
        if (!start_pdu((uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis), pdu,
                       sizeof(pdu), now_ms, TRANSACTION_STATUS))
            return false;
        context.poll_axis = axis;
        context.poll_field = 0U;
        return true;
    }

    /* Speed is display-only. Limit its FC04 reads to one per axis every
     * 250 ms in every coordinator state. A skipped speed slot still advances
     * the scan and restarts the existing 2/10 ms inter-slot delay. HOME IO
     * and STOP status polling stay on their dedicated safety paths. */
    if (context.poll_field == 2U && !home_seek_active() &&
        (context.home_backoff_required_mask &
         (uint16_t)(1U << context.poll_axis)) == 0U) {
        const uint8_t bit = (uint8_t)(1U << context.poll_axis);
        const bool speed_due =
            (context.speed_poll_attempted_mask & bit) == 0U ||
            elapsed(now_ms, context.last_speed_poll_ms[context.poll_axis],
                    MKS_MOVE_SPEED_POLL_MS);

        if (!speed_due) {
            context.poll_field = 0U;
            context.poll_axis = (uint8_t)((context.poll_axis + 1U) % 3U);
            /* Reserve the same global poll interval as an actual slot. */
            context.last_poll_ms = now_ms;
            return false;
        }
    }

    if (context.poll_field == 0U) {
        address = MKS_REG_STATUS; quantity = 1U; kind = TRANSACTION_STATUS;
    } else if (context.poll_field == 1U) {
        address = MKS_REG_CUMULATIVE_POSITION; quantity = 3U;
        kind = TRANSACTION_POSITION;
    } else if (context.poll_field == 2U &&
               (home_seek_active() ||
                (context.home_backoff_required_mask &
                 (uint16_t)(1U << context.poll_axis)) != 0U)) {
        address = MKS_REG_IO_STATUS; quantity = 1U;
        kind = TRANSACTION_IO_STATUS;
    } else {
        address = MKS_REG_REALTIME_SPEED; quantity = 1U;
        kind = TRANSACTION_SPEED;
    }
    pdu[0] = MODBUS_FC_READ_INPUT_REGISTERS;
    modbus_put_be16(&pdu[1], address);
    modbus_put_be16(&pdu[3], quantity);
    if (!start_pdu((uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + context.poll_axis),
                   pdu, sizeof(pdu), now_ms, kind))
        return false;
    if (kind == TRANSACTION_SPEED) {
        context.speed_poll_attempted_mask |=
            (uint8_t)(1U << context.poll_axis);
        context.last_speed_poll_ms[context.poll_axis] = now_ms;
    }
    return true;
}

static void advance_poll(void)
{
    if (context.state == MKS_MOTION_STATE_STOPPING &&
        context.stop_feedback_verification_pending) {
        context.poll_field = 0U;
        context.poll_axis = (uint8_t)((context.poll_axis + 1U) % 3U);
        return;
    }
    context.poll_field++;
    if (context.poll_field >= 3U) {
        context.poll_field = 0U;
        context.poll_axis = (uint8_t)((context.poll_axis + 1U) % 3U);
    }
}

static bool selected_feedback_fresh(uint32_t now_ms)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        if (!axis_selected(axis)) continue;
        if ((context.poll_valid_mask[axis] & 0x03U) != 0x03U ||
            elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            elapsed(now_ms, context.last_position_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS))
            return false;
    }
    return true;
}

static bool command_feedback_fresh(const gateway_motion_command_t *command,
                                   uint32_t now_ms)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        if (!axis_selected_for(command, axis)) continue;
        if ((context.poll_valid_mask[axis] & 0x03U) != 0x03U ||
            elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            elapsed(now_ms, context.last_position_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS))
            return false;
    }
    return true;
}

enum {
    FEEDBACK_STALE_STATUS_UNAVAILABLE = 0x01U,
    FEEDBACK_STALE_STATUS_AGE = 0x02U,
    FEEDBACK_STALE_POSITION_UNAVAILABLE = 0x04U,
    FEEDBACK_STALE_POSITION_AGE = 0x08U
};

static uint16_t feedback_stale_reason_for_axis(uint8_t axis, uint32_t now_ms)
{
    const uint8_t valid_mask = context.poll_valid_mask[axis];
    uint16_t reason = 0U;

    if ((valid_mask & 0x01U) == 0U)
        reason |= FEEDBACK_STALE_STATUS_UNAVAILABLE;
    else if (elapsed(now_ms, context.last_status_ms[axis],
                     MKS_FEEDBACK_MAX_AGE_MS))
        reason |= FEEDBACK_STALE_STATUS_AGE;

    if ((valid_mask & 0x02U) == 0U)
        reason |= FEEDBACK_STALE_POSITION_UNAVAILABLE;
    else if (elapsed(now_ms, context.last_position_ms[axis],
                     MKS_FEEDBACK_MAX_AGE_MS))
        reason |= FEEDBACK_STALE_POSITION_AGE;

    return reason;
}

static void motion_trace_add_feedback_stale_axes(uint32_t now_ms)
{
    motion_trace_begin_feedback_fault(now_ms);
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t reason = feedback_stale_reason_for_axis(axis, now_ms);
        if (axis_selected(axis) && reason != 0U)
            motion_trace_add(TRACE_FEEDBACK_STALE, axis, now_ms, reason);
    }
}

static bool all_selected_stopped(uint32_t now_ms)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        if (!axis_selected(axis)) continue;
        if ((context.fresh_status_mask & (uint8_t)(1U << axis)) == 0U ||
            elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            context.axis_status[axis] != MKS_STATUS_STOPPED)
            return false;
        if (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
            home_offset_move_active()) {
            const int64_t error =
                (int64_t)context.command.target_counts[axis] -
                context.actual_counts[axis];
            if ((context.fresh_position_mask & (uint8_t)(1U << axis)) == 0U ||
                elapsed(now_ms, context.last_position_ms[axis],
                        MKS_FEEDBACK_MAX_AGE_MS) ||
                error > MKS_TARGET_TOLERANCE_COUNTS ||
                error < -MKS_TARGET_TOLERANCE_COUNTS)
                return false;
        }
    }
    return true;
}

static bool all_selected_home_limits_confirmed(void)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t bit = (uint16_t)(1U << axis);
        if (!axis_selected(axis)) continue;
        if ((context.home_limit_seen_mask & bit) == 0U ||
            (context.home_post_limit_position_mask & bit) == 0U ||
            context.home_stopped_samples[axis] <
                MKS_HOME_STOP_CONFIRM_POLLS)
            return false;
    }
    return true;
}

static bool all_selected_home_prime_complete(uint32_t now_ms)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t bit = (uint16_t)(1U << axis);
        if (!axis_selected(axis)) continue;
        if ((context.home_prime_active_mask & bit) == 0U ||
            (context.home_prime_position_mask & bit) == 0U ||
            context.home_stopped_samples[axis] <
                MKS_HOME_STOP_CONFIRM_POLLS ||
            (context.fresh_status_mask & (uint8_t)bit) == 0U ||
            (context.fresh_position_mask & (uint8_t)bit) == 0U ||
            elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            elapsed(now_ms, context.last_position_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            context.axis_status[axis] != MKS_STATUS_STOPPED)
            return false;
    }
    return true;
}

static void fault_home_backoff(uint8_t axis, uint32_t now_ms,
                               uint16_t reason)
{
    if (motion_trace_capture) {
        motion_trace_add(TRACE_HOME_BACKOFF_FAULT, axis, now_ms, reason);
        motion_trace_finish();
    }
    context.fault |= MKS_MOTION_FAULT_TIMEOUT;
    context.state = MKS_MOTION_STATE_FAULT;
    context.home_backoff_monitor_mask &= (uint16_t)~(1U << axis);
    context.home_backoff_retry_pending_mask &= (uint16_t)~(1U << axis);
    modbus_rtu_bridge_request_mks_emergency_stop();
}

static void monitor_home_backoff(uint32_t now_ms)
{
    const uint16_t bit = 0x01U; /* Joint 1 only: safe retract is verified as -counts. */
    const uint8_t axis = 0U;
    int64_t delta;

    /* A HOME+OFFSET operation deliberately sends a no-op absolute-position
     * prime after homing and before its real retract. Do not consume the
     * J1 post-limit retry while enabling/priming: the monitor is armed from
     * the homing result, but its encoder baseline and retry window are only
     * valid once the actual offset target has been acknowledged. */
    if (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
        context.home_offset_phase != HOME_OFFSET_MOVING)
        return;
    if (context.command.command != MKS_MOTION_COMMAND_HOME_OFFSET &&
        context.command.command != MKS_MOTION_COMMAND_MOVE_J)
        return;
    if (context.state != MKS_MOTION_STATE_EXECUTING ||
        (context.home_backoff_monitor_mask & bit) == 0U ||
        (context.home_backoff_retry_pending_mask & bit) != 0U)
        return;
    if ((context.home_backoff_required_mask & bit) == 0U) {
        context.home_backoff_monitor_mask &= (uint16_t)~bit;
        return;
    }
    if ((context.fresh_status_mask & bit) == 0U ||
        (context.fresh_position_mask & bit) == 0U ||
        (context.fresh_io_mask & bit) == 0U ||
        elapsed(now_ms, context.last_status_ms[axis], MKS_FEEDBACK_MAX_AGE_MS) ||
        elapsed(now_ms, context.last_position_ms[axis], MKS_FEEDBACK_MAX_AGE_MS) ||
        elapsed(now_ms, context.last_io_ms[axis], MKS_FEEDBACK_MAX_AGE_MS))
        return;

    if (!home_input_asserted(axis)) {
        context.home_backoff_required_mask &= (uint16_t)~bit;
        context.home_backoff_monitor_mask &= (uint16_t)~bit;
        context.home_backoff_progress_mask &= (uint16_t)~bit;
        motion_trace_add(TRACE_HOME_BACKOFF_RELEASE, axis, now_ms,
                         context.axis_io_status[axis]);
        return;
    }

    delta = (int64_t)context.actual_counts[axis] -
            context.home_backoff_start_counts[axis];
    /* A small encoder change while the drive reports STOPPED can be noise or
     * settling, not proof that the retract is underway. Keep the bounded
     * same-target startup retry available until status reports motion. */
    if (context.axis_status[axis] != MKS_STATUS_STOPPED &&
        delta <= -(int64_t)MKS_HOME_BACKOFF_MIN_COUNTS) {
        context.home_backoff_progress_mask |= bit;
        if (elapsed(now_ms, context.home_backoff_ack_ms[axis],
                    MKS_HOME_BACKOFF_STALL_MS +
                    MKS_HOME_BACKOFF_RELEASE_MS))
            fault_home_backoff(axis, now_ms, 6U); /* Switch failed to release. */
        return; /* Motion began safely; keep waiting for IN_1 to release. */
    }
    if (delta >= (int64_t)MKS_HOME_BACKOFF_MIN_COUNTS) {
        fault_home_backoff(axis, now_ms, 3U); /* Encoder moved toward the limit. */
        return;
    }
    if (context.axis_status[axis] != MKS_STATUS_STOPPED ||
        !elapsed(now_ms, context.home_backoff_ack_ms[axis],
                 MKS_HOME_BACKOFF_STALL_MS) ||
        context.rtu_pending || !rtu_idle())
        return;

    if (context.home_backoff_retry_count[axis] == 0U) {
        if (start_home_backoff_retry(axis, now_ms))
            return;
    }
    fault_home_backoff(axis, now_ms, 4U); /* ACKed move did not start after retry. */
}

/* HOME+OFFSET sometimes receives a valid FC10 echo from the MKS while the
 * drive remains stopped at the post-home count. After a bounded start window,
 * repeat only the identical absolute target once. This cannot accumulate
 * relative travel; if it still does not start, raise a visible fault instead
 * of leaving the host in EXECUTING until its long timeout. */
static void monitor_home_offset_start(uint32_t now_ms)
{
    if (context.state != MKS_MOTION_STATE_EXECUTING ||
        !home_offset_move_active() || context.rtu_pending || !rtu_idle())
        return;

    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t bit = (uint16_t)(1U << axis);
        int64_t delta;
        int64_t error;
        if ((context.home_offset_retry_monitor_mask & bit) == 0U ||
            (context.home_offset_retry_pending_mask & bit) != 0U)
            continue;

        error = (int64_t)context.command.target_counts[axis] -
                context.actual_counts[axis];
        if (error <= MKS_TARGET_TOLERANCE_COUNTS &&
            error >= -MKS_TARGET_TOLERANCE_COUNTS) {
            context.home_offset_retry_monitor_mask &= (uint16_t)~bit;
            continue;
        }
        if ((context.fresh_status_mask & (uint8_t)bit) == 0U ||
            (context.fresh_position_mask & (uint8_t)bit) == 0U ||
            elapsed(now_ms, context.last_status_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            elapsed(now_ms, context.last_position_ms[axis],
                    MKS_FEEDBACK_MAX_AGE_MS) ||
            context.axis_status[axis] != MKS_STATUS_STOPPED)
            continue;

        delta = (int64_t)context.actual_counts[axis] -
                context.home_offset_retry_start_counts[axis];
        if (delta >= MKS_HOME_BACKOFF_MIN_COUNTS ||
            delta <= -MKS_HOME_BACKOFF_MIN_COUNTS) {
            context.home_offset_retry_monitor_mask &= (uint16_t)~bit;
            continue;
        }
        if (!elapsed(now_ms, context.home_offset_retry_ack_ms[axis],
                     MKS_HOME_OFFSET_START_RETRY_MS))
            continue;

        /* J1 has a direction-aware active-limit monitor with its own retry. */
        if (axis == 0U &&
            (context.home_backoff_monitor_mask & bit) != 0U)
            continue;

        if (context.home_offset_retry_count[axis] <
            MKS_HOME_OFFSET_START_RETRY_LIMIT) {
            if (start_home_offset_retry(axis, now_ms)) return;
            continue;
        }

        motion_trace_add(TRACE_HOME_OFFSET_RETRY_FAULT, axis, now_ms, 2U);
        motion_trace_finish();
        context.home_offset_retry_monitor_mask &= (uint16_t)~bit;
        context.fault |= MKS_MOTION_FAULT_TIMEOUT;
        context.state = MKS_MOTION_STATE_FAULT;
        modbus_rtu_bridge_request_mks_emergency_stop();
        return;
    }
}

static const char *selected_home_config_reject(uint32_t now_ms,
                                               uint8_t *rejected_axis)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t bit = (uint16_t)(1U << axis);
        if (!axis_selected(axis)) continue;
        if ((context.home_config_valid_mask & bit) == 0U) {
            *rejected_axis = axis;
            return "home-config-not-read";
        }
        if (elapsed(now_ms, context.home_config_ms[axis],
                    MKS_HOME_CONFIG_MAX_AGE_MS)) {
            *rejected_axis = axis;
            return "home-config-stale";
        }
        if ((context.home_no_limit_mask & bit) != 0U) {
            *rejected_axis = axis;
            return "home-mode-no-limit";
        }
        if ((context.home_input_remapped_mask & bit) != 0U) {
            *rejected_axis = axis;
            return "home-input-remapped";
        }
    }
    return NULL;
}

static void log_motion_reject(const gateway_motion_command_t *command,
                              const char *reason, uint8_t axis,
                              uint32_t now_ms)
{
    const uint32_t age = axis < 3U ? now_ms - context.home_config_ms[axis] :
                                    UINT32_MAX;
    printf("[MOTION-REJECT] ms=%lu seq=%u cmd=%u mask=0x%02X reason=%s axis=%u "
           "homeValid=0x%02X noLimit=0x%02X remap=0x%02X endLimit=0x%02X "
           "homeAgeMs=%lu online=0x%02X\r\n",
           (unsigned long)now_ms, (unsigned int)command->sequence,
           (unsigned int)command->command,
           (unsigned int)(command->axis_mask & 0x07U), reason,
           axis < 3U ? (unsigned int)(axis + 1U) : 0U,
           (unsigned int)context.home_config_valid_mask,
           (unsigned int)context.home_no_limit_mask,
           (unsigned int)context.home_input_remapped_mask,
           (unsigned int)context.home_end_limit_mask,
           (unsigned long)age, (unsigned int)context.online_mask);
}

static bool start_home_offset_retry(uint8_t axis, uint32_t now_ms)
{
    uint8_t pdu[14];
    const uint16_t bit = (uint16_t)(1U << axis);
    const uint8_t unit = (uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis);

    pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&pdu[1], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&pdu[3], 4U);
    pdu[5] = 8U;
    modbus_put_be16(&pdu[6], context.command.acceleration);
    modbus_put_be16(&pdu[8], context.command.axis_speed_rpm[axis]);
    pdu[10] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 24U);
    pdu[11] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 16U);
    pdu[12] = (uint8_t)((uint32_t)context.command.target_counts[axis] >> 8U);
    pdu[13] = (uint8_t)context.command.target_counts[axis];
    if (!start_pdu(unit, pdu, sizeof(pdu), now_ms,
                   TRANSACTION_HOME_OFFSET_RETRY))
        return false;

    context.home_offset_retry_count[axis]++;
    context.home_offset_retry_pending_mask |= bit;
    context.home_offset_retry_axis = axis;
    motion_trace_add(TRACE_HOME_OFFSET_RETRY_TX, axis, now_ms,
                     context.home_offset_retry_count[axis]);
    return true;
}

static void accept_new_command(const gateway_motion_command_t *command,
                               uint32_t now_ms)
{
    if (command->command == MKS_MOTION_COMMAND_STOP &&
        (context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
         context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET) &&
        motion_trace_capture) {
        motion_trace_add(TRACE_HOME_INTERRUPTED, motion_trace_axis, now_ms,
                         command->sequence);
        motion_trace_finish();
    }
    context.command = *command;
    context.started_ms = now_ms;
    context.timeout_started_ms = now_ms;

    if (command->command == MKS_MOTION_COMMAND_GO_HOME ||
        command->command == MKS_MOTION_COMMAND_HOME_OFFSET) {
        /* Each HOME transaction needs a self-contained trace. A previous
         * timed-out attempt can leave an undrained trace ring; retaining it
         * here mixes sequence numbers and makes a new failure look stale. */
        motion_trace_clear();
        motion_trace_capture = true;
        motion_trace_start_ms = now_ms;
        motion_trace_last_record_ms = now_ms;
        motion_trace_home_armed =
            command->command == MKS_MOTION_COMMAND_GO_HOME;
        if (command->command == MKS_MOTION_COMMAND_HOME_OFFSET)
            context.home_offset_phase = HOME_OFFSET_SEEKING;
        motion_trace_axis = 0U;
        while (motion_trace_axis < 3U && !axis_selected(motion_trace_axis))
            motion_trace_axis++;
        motion_trace_last_sample_ms = now_ms;
        motion_trace_add(TRACE_HOME_REQUEST, motion_trace_axis, now_ms,
                         command->axis_mask);
    } else if (command->command == MKS_MOTION_COMMAND_MOVE_J &&
               motion_trace_home_armed) {
        motion_trace_capture = true;
        if (motion_trace_count == 0U) {
            motion_trace_start_ms = now_ms;
            motion_trace_last_record_ms = now_ms;
        }
        motion_trace_home_armed = false;
        motion_trace_axis = 0U;
        while (motion_trace_axis < 3U && !axis_selected(motion_trace_axis))
            motion_trace_axis++;
        motion_trace_last_sample_ms = now_ms;
        motion_trace_add(TRACE_MOVE_REQUEST, motion_trace_axis, now_ms,
                         command->axis_mask);
    }

    if (command->command == MKS_MOTION_COMMAND_STOP) {
        context.accepted_sequence = command->sequence;
        context.stop_feedback_verification_pending = true;
        context.stop_feedback_verification_started = false;
        context.stop_confirmed_mask = 0U;
        if (context.baud_scan_active) {
            if (context.rtu_pending) modbus_rtu_bridge_cancel();
            context.rtu_pending = false;
            context.transaction = TRANSACTION_NONE;
            context.baud_scan_cancel_requested = true;
            return;
        }
        context.state = MKS_MOTION_STATE_STOPPING;
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
        modbus_rtu_bridge_request_mks_emergency_stop();
        return;
    }
    context.stop_feedback_verification_pending = false;
    context.stop_feedback_verification_started = false;
    context.stop_confirmed_mask = 0U;
    if (command->command == MKS_MOTION_COMMAND_RESET_FAULT) {
        if (context.rtu_pending) modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
        context.fault = MKS_MOTION_FAULT_NONE;
        context.state = MKS_MOTION_STATE_IDLE;
        /* A fault may have ended with an emergency-stop request that left
         * the selected MKS drives disabled. Re-enable each requested axis
         * before its next manual/absolute MOVE_J; this does not bypass the
         * J1 active-limit direction interlock in accept_new_command(). */
        context.home_move_enable_pending = true;
        context.accepted_sequence = command->sequence;
        return;
    }

    if (command->command == MKS_MOTION_COMMAND_SCAN_BAUD) {
        uint8_t axis;
        /* Scan is read-only, but refuse it if any recently observed drive is
         * still moving. Offline drives must remain eligible for discovery. */
        for (axis = 0U; axis < 3U; ++axis) {
            const uint8_t bit = (uint8_t)(1U << axis);
            if ((context.fresh_status_mask & bit) != 0U &&
                !elapsed(now_ms, context.last_status_ms[axis], 2000U) &&
                context.axis_status[axis] != MKS_STATUS_STOPPED)
                break;
        }
        if (axis != 3U || !rtu_idle()) {
            context.accepted_sequence = command->sequence;
            context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
            context.state = MKS_MOTION_STATE_FAULT;
            gateway_io_map_publish_baud_scan(3U, 0U, 0U);
            return;
        }
        context.accepted_sequence = command->sequence;
        context.fault = MKS_MOTION_FAULT_NONE;
        context.baud_scan_active = true;
        context.baud_scan_cancel_requested = false;
        context.baud_scan_index = 0U;
        context.baud_scan_axis = 0U;
        context.baud_scan_current_mask = 0U;
        context.baud_scan_result_bits = 0U;
        context.state = MKS_MOTION_STATE_DISPATCHING;
        if (!gateway_rs485_uart_set_baud_rate(baud_scan_rates[0])) {
            context.baud_scan_active = false;
            context.state = MKS_MOTION_STATE_FAULT;
            context.fault = MKS_MOTION_FAULT_RTU;
            gateway_io_map_publish_baud_scan(3U, 0U, 0U);
            return;
        }
        gateway_io_map_publish_baud_scan(1U, 0U, 0U);
        return;
    }

    if ((command->command == MKS_MOTION_COMMAND_MOVE_J ||
         command->command == MKS_MOTION_COMMAND_GO_HOME ||
         command->command == MKS_MOTION_COMMAND_HOME_OFFSET) &&
        !command_feedback_fresh(command, now_ms)) {
        context.accepted_sequence = command->sequence;
        context.fault = MKS_MOTION_FAULT_RTU;
        context.state = MKS_MOTION_STATE_FAULT;
        motion_trace_add_feedback_stale_axes(now_ms);
        motion_trace_finish();
        return;
    }
    /* This command rewrites the complete MKS home-parameter tuple. Require a
     * fresh verified read first so the trigger polarity, direction and
     * EndLimit fields can be preserved instead of guessed by the host. */
    if (command->command == MKS_MOTION_COMMAND_SET_HOME_SPEED) {
        uint8_t rejected_axis = 0xFFU;
        const char *reject_reason =
            selected_home_config_reject(now_ms, &rejected_axis);
        if (reject_reason != NULL) {
            log_motion_reject(command, reject_reason, rejected_axis, now_ms);
            context.accepted_sequence = command->sequence;
            context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
            context.state = MKS_MOTION_STATE_FAULT;
            return;
        }
    }
    /* Never issue MKS 0x0091 blindly: require a recently read home direction
     * and limit-switch homing mode. noLimit homes against an obstruction. */
    if (command->command == MKS_MOTION_COMMAND_GO_HOME ||
        command->command == MKS_MOTION_COMMAND_HOME_OFFSET) {
        uint8_t rejected_axis = 0xFFU;
        const char *reject_reason =
            selected_home_config_reject(now_ms, &rejected_axis);
        if (reject_reason != NULL) {
            log_motion_reject(command, reject_reason, rejected_axis, now_ms);
            if (motion_trace_capture) {
                motion_trace_add(TRACE_HOME_FAULT, motion_trace_axis, now_ms,
                                 MKS_MOTION_FAULT_INVALID_COMMAND);
                motion_trace_finish();
            }
            context.accepted_sequence = command->sequence;
            context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
            context.state = MKS_MOTION_STATE_FAULT;
            return;
        }
    }

    /* Joint 1 was physically verified by the user: negative absolute-count
     * travel backs away from the active home limit; positive travel heads
     * into it. Refuse an unsafe first move while IN_1 is still asserted. */
    if (command->command == MKS_MOTION_COMMAND_MOVE_J &&
        (context.home_backoff_required_mask & 0x01U) != 0U &&
        (command->axis_mask & 0x01U) != 0U &&
        home_input_asserted(0U) &&
        command->target_counts[0] >= context.actual_counts[0]) {
        context.accepted_sequence = command->sequence;
        context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
        context.state = MKS_MOTION_STATE_FAULT;
        motion_trace_add(TRACE_HOME_BACKOFF_FAULT, 0U, now_ms, 1U);
        motion_trace_finish();
        return;
    }

    context.fault = MKS_MOTION_FAULT_NONE;
    context.command_axis = 0U;
    context.move_enable_phase =
        command->command == MKS_MOTION_COMMAND_MOVE_J &&
        context.home_move_enable_pending;
    if (command->command == MKS_MOTION_COMMAND_GO_HOME)
        context.home_move_enable_pending = false;
    if (command->command == MKS_MOTION_COMMAND_DISABLE)
        context.home_move_enable_pending = false;
    context.command_retry_count = 0U;
    context.command_retry_after_ms = now_ms;
    context.fresh_status_mask = 0U;
    context.fresh_position_mask = 0U;
    context.fresh_io_mask = 0U;
    context.home_limit_released_mask = 0U;
    context.home_limit_seen_mask = 0U;
    context.home_post_limit_position_mask = 0U;
    context.home_prime_position_mask = 0U;
    context.home_prime_issued_mask = 0U;
    context.home_prime_active_mask = 0U;
    context.home_prime_axis = 0U;
    context.home_offset_retry_monitor_mask = 0U;
    context.home_offset_retry_pending_mask = 0U;
    memset(context.home_offset_retry_count, 0,
           sizeof(context.home_offset_retry_count));
    memset(context.home_offset_retry_start_counts, 0,
           sizeof(context.home_offset_retry_start_counts));
    memset(context.home_offset_retry_ack_ms, 0,
           sizeof(context.home_offset_retry_ack_ms));
    if (command->command == MKS_MOTION_COMMAND_GO_HOME ||
        command->command == MKS_MOTION_COMMAND_HOME_OFFSET) {
        context.home_backoff_required_mask &=
            (uint16_t)~command->axis_mask;
        context.home_backoff_monitor_mask &=
            (uint16_t)~command->axis_mask;
        context.home_backoff_retry_pending_mask &=
            (uint16_t)~command->axis_mask;
        context.home_backoff_progress_mask &=
            (uint16_t)~command->axis_mask;
    } else if (command->command == MKS_MOTION_COMMAND_MOVE_J) {
        for (uint8_t axis = 0U; axis < 3U; ++axis) {
            const uint16_t bit = (uint16_t)(1U << axis);
            if ((command->axis_mask & bit) == 0U) continue;
            context.home_backoff_retry_count[axis] = 0U;
            context.home_backoff_retry_pending_mask &= (uint16_t)~bit;
            context.home_backoff_progress_mask &= (uint16_t)~bit;
            if (axis == 0U &&
                (context.home_backoff_required_mask & bit) != 0U &&
                home_input_asserted(axis))
                context.home_backoff_monitor_mask |= bit;
            else
                context.home_backoff_monitor_mask &= (uint16_t)~bit;
        }
    }
    memset(context.home_stopped_samples, 0,
           sizeof(context.home_stopped_samples));
    context.state = MKS_MOTION_STATE_DISPATCHING;
}

void mks_motion_coordinator_init(void)
{
    memset(&context, 0, sizeof(context));
    memset(motion_trace, 0, sizeof(motion_trace));
    memset(motion_trace_output_queue, 0, sizeof(motion_trace_output_queue));
    motion_trace_output_head = 0U;
    motion_trace_output_tail = 0U;
    motion_trace_output_count = 0U;
    motion_trace_header_printed = false;
    motion_trace_clear();
    motion_trace_capture = false;
    motion_trace_home_armed = false;
    context.state = MKS_MOTION_STATE_IDLE;
}

void mks_motion_coordinator_apply_safe(void)
{
    if (context.baud_scan_active) {
        if (context.rtu_pending) modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
        context.baud_scan_cancel_requested = true;
    }
    context.rtu_pending = false;
    context.transaction = TRANSACTION_NONE;
    context.state = MKS_MOTION_STATE_STOPPING;
    context.fault = MKS_MOTION_FAULT_NONE;
    context.stop_feedback_verification_pending = true;
    context.stop_feedback_verification_started = false;
    context.stop_confirmed_mask = 0U;
}

void mks_motion_coordinator_tick(uint32_t now_ms)
{
    uint8_t response[MODBUS_RTU_ADU_MAX_LENGTH];
    size_t response_length = 0U;
    gateway_motion_command_t command;

    if (modbus_rtu_bridge_safety_active()) {
        if (context.baud_scan_active) {
            context.baud_scan_cancel_requested = true;
            context.rtu_pending = false;
            context.transaction = TRANSACTION_NONE;
        }
        context.state = MKS_MOTION_STATE_STOPPING;
        publish(now_ms);
        return;
    }
    if (context.state == MKS_MOTION_STATE_STOPPING) {
        if (context.baud_scan_cancel_requested) {
            const bool restored = gateway_rs485_uart_set_baud_rate(
                GATEWAY_RS485_BAUD_RATE);
            context.baud_scan_cancel_requested = false;
            context.baud_scan_active = false;
            gateway_io_map_publish_baud_scan(restored ? 4U : 3U,
                context.baud_scan_index, context.baud_scan_result_bits);
            if (context.stop_feedback_verification_pending) {
                if (!restored) context.fault |= MKS_MOTION_FAULT_RTU;
                modbus_rtu_bridge_request_mks_emergency_stop();
                publish(now_ms);
                return;
            }
        }
        /* A STOP issued while baud scanning is deferred until the scan has
         * restored the production rate and requested the safety sequence. */
        if (!context.stop_feedback_verification_pending) {
            context.state = context.fault == MKS_MOTION_FAULT_NONE ?
                            MKS_MOTION_STATE_DONE : MKS_MOTION_STATE_FAULT;
            publish(now_ms);
            return;
        }
        if (!context.baud_scan_active &&
            !context.baud_scan_cancel_requested &&
            !context.stop_feedback_verification_started) {
            const uint8_t success_mask =
                modbus_rtu_bridge_safety_success_mask();
            const uint8_t failure_mask =
                modbus_rtu_bridge_safety_failure_mask();
            if (success_mask != 0x07U || failure_mask != 0U) {
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.stop_feedback_verification_pending = false;
                context.state = MKS_MOTION_STATE_FAULT;
                publish(now_ms);
                return;
            }
            context.stop_feedback_verification_started = true;
            context.stop_feedback_verification_started_ms = now_ms;
            context.stop_confirmed_mask = 0U;
            context.fresh_status_mask &= (uint8_t)~0x07U;
            context.poll_axis = 0U;
            context.poll_field = 0U;
            context.poll_retry_count = 0U;
            context.last_poll_ms = now_ms - MKS_BACKGROUND_POLL_MS;
        }
    }

    /* Stop and reset are legal from every state; normal commands require a
     * terminal state. This makes a communication fault recoverable. */
    if (gateway_io_map_get_motion_command(&command) &&
        command.sequence != 0U && command.sequence != context.accepted_sequence &&
        (!context.rtu_pending || command.command == MKS_MOTION_COMMAND_STOP ||
         command.command == MKS_MOTION_COMMAND_RESET_FAULT) &&
        (command.command != MKS_MOTION_COMMAND_SCAN_BAUD || rtu_idle())) {
        if (!command_is_valid(&command)) {
            context.command = command;
            context.accepted_sequence = command.sequence;
            context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
            context.state = MKS_MOTION_STATE_FAULT;
            log_motion_reject(&command, "command-fields", 0xFFU, now_ms);
        } else if (command.command == MKS_MOTION_COMMAND_STOP ||
                   command.command == MKS_MOTION_COMMAND_RESET_FAULT ||
                   context.state == MKS_MOTION_STATE_IDLE ||
                   context.state == MKS_MOTION_STATE_DONE) {
            accept_new_command(&command, now_ms);
        }
    }

    if (context.rtu_pending &&
        modbus_rtu_bridge_result() != MODBUS_RTU_PENDING) {
        const modbus_rtu_result_t result = modbus_rtu_bridge_result();
        const transaction_kind_t kind = context.transaction;
        bool response_taken = false;
        const uint8_t axis = (kind == TRANSACTION_HOME_PRIME) ?
                             context.home_prime_axis :
                             kind == TRANSACTION_BACKOFF_RETRY ?
                             context.home_backoff_retry_axis :
                             kind == TRANSACTION_HOME_OFFSET_RETRY ?
                             context.home_offset_retry_axis :
                             (kind == TRANSACTION_COMMAND ||
                              kind == TRANSACTION_HOME_CONFIG) ?
                             context.command_axis : context.poll_axis;
        if (result == MODBUS_RTU_SUCCESS)
            response_taken = modbus_rtu_bridge_take_response(
                response, sizeof(response), &response_length);
        context.last_rtu_result = (uint8_t)result;
        context.last_rtu_elapsed_ms = now_ms - context.rtu_started_ms;
        context.last_rtu_response_length =
            response_length > UINT16_MAX ? UINT16_MAX :
            (uint16_t)response_length;
        context.last_rtu_response_stored_length = 0U;
        if (response_taken) {
            const size_t copy_length =
                response_length > sizeof(context.last_rtu_response) ?
                sizeof(context.last_rtu_response) : response_length;
            context.last_rtu_response_stored_length = (uint8_t)copy_length;
            memcpy(context.last_rtu_response, response, copy_length);
        }
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;

        if (motion_trace_capture && axis_selected(axis) &&
            (result != MODBUS_RTU_SUCCESS || !response_taken))
            motion_trace_add(result == MODBUS_RTU_SUCCESS ?
                                 TRACE_RTU_MALFORMED : TRACE_RTU_ERROR,
                             axis, now_ms, (uint16_t)result);

        if (result != MODBUS_RTU_SUCCESS ||
            !response_taken) {
            motion_trace_queue_rtu_failure(kind, axis, result,
                                           response_taken,
                                           (uint32_t)response_length,
                                           now_ms);
            modbus_rtu_bridge_cancel();
            /* SERVO42D firmware can omit the real-time-speed reply while
             * stopped. Status + cumulative encoder position remain the
             * safety evidence for absolute moves, so a speed-only timeout
             * must not make an otherwise healthy axis offline. */
            if (kind == TRANSACTION_BAUD_SCAN) {
                context.baud_scan_axis++;
            } else if (kind == TRANSACTION_SPEED) {
                context.axis_speed_rpm[axis] = 0;
                context.fresh_speed_mask &= (uint8_t)~(1U << axis);
                context.last_poll_ms = now_ms;
                advance_poll();
            }
            if (kind == TRANSACTION_COMMAND ||
                kind == TRANSACTION_HOME_PRIME) {
                /* A lost FC10 acknowledgement is ambiguous: the drive may
                 * already be moving. One repeat of the same absolute target
                 * is safe to identify the outcome; never retry HOME/zero. */
                if (kind == TRANSACTION_COMMAND &&
                    (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
                     home_offset_move_active()) &&
                    context.command_retry_count < MKS_MOVE_RETRY_LIMIT &&
                    command_feedback_fresh(&context.command, now_ms)) {
                    context.command_retry_count++;
                    context.command_retry_after_ms = now_ms +
                                                     MKS_MOVE_RETRY_DELAY_MS;
                } else {
                    if (motion_trace_capture) {
                        const uint8_t event =
                            (context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
                             (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                              !home_offset_move_active())) ?
                                TRACE_HOME_FAULT : TRACE_MOVE_FAULT;
                        motion_trace_add(event, axis, now_ms,
                                         (uint16_t)result);
                        motion_trace_finish();
                    }
                    context.fault |= MKS_MOTION_FAULT_RTU;
                    context.state = MKS_MOTION_STATE_FAULT;
                    modbus_rtu_bridge_request_mks_emergency_stop();
                }
            } else if (kind == TRANSACTION_BACKOFF_RETRY) {
                motion_trace_add(TRACE_HOME_BACKOFF_FAULT, axis, now_ms,
                                 (uint16_t)result);
                motion_trace_finish();
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                context.home_backoff_monitor_mask &=
                    (uint16_t)~(1U << axis);
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else if (kind == TRANSACTION_HOME_OFFSET_RETRY) {
                motion_trace_add(TRACE_HOME_OFFSET_RETRY_FAULT, axis, now_ms,
                                 (uint16_t)result);
                motion_trace_finish();
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                context.home_offset_retry_monitor_mask &=
                    (uint16_t)~(1U << axis);
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else if (kind == TRANSACTION_HOME_CONFIG) {
                context.home_config_valid_mask &= (uint16_t)~(1U << axis);
                context.fault = MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
            } else if (kind == TRANSACTION_STATUS ||
                       kind == TRANSACTION_POSITION ||
                       kind == TRANSACTION_IO_STATUS) {
                /* A single missed feedback read can be a transient RTU
                 * collision/timeout. Retry the same Unit/register once
                 * before advancing, so OnlineMask does not age out because
                 * of one bad frame. The retry stays bounded and does not
                 * reset either feedback timestamp unless a valid reply lands. */
                context.last_poll_ms = now_ms;
                if (context.poll_retry_count < MKS_POLL_RETRY_LIMIT) {
                    context.poll_retry_count++;
                    context.poll_retry_after_ms = now_ms +
                                                  MKS_POLL_RETRY_DELAY_MS;
                } else {
                    context.poll_retry_count = 0U;
                    advance_poll();
                }
            } else {
                context.poll_retry_count = 0U;
                context.last_poll_ms = now_ms;
                advance_poll();
            }
        } else if (kind == TRANSACTION_BAUD_SCAN) {
            const uint8_t axis = context.baud_scan_axis;
            if (response_length == 7U &&
                response[1] == MODBUS_FC_READ_INPUT_REGISTERS &&
                response[2] == 2U)
                context.baud_scan_current_mask |= (uint8_t)(1U << axis);
            context.baud_scan_axis++;
        } else if (kind == TRANSACTION_HOME_CONFIG) {
            const uint16_t bit = (uint16_t)(1U << axis);
            /* MKS 1.0.6 FC04/0x1147 returns 19 configuration registers.
             * Use the read-response offsets from the manual's right-hand
             * response map (not the left-hand write-frame byte positions). */
            if (response_length != 43U ||
                response[1] != MODBUS_FC_READ_INPUT_REGISTERS ||
                response[2] != 38U ||
                response[MKS_CONFIG_HMTRIG_OFFSET] > 1U ||
                response[MKS_CONFIG_HMDIR_OFFSET] > 1U ||
                response[MKS_CONFIG_ENDLIMIT_OFFSET] > 1U ||
                response[MKS_CONFIG_HM_MODE_OFFSET] > 1U ||
                response[MKS_CONFIG_REMAP_OFFSET] > 1U) {
                motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                 (uint16_t)response_length);
                context.home_config_valid_mask &= (uint16_t)~bit;
                context.home_trigger_high_mask &= (uint16_t)~bit;
                context.home_input_remapped_mask &= (uint16_t)~bit;
                context.fault = MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
            } else {
                context.home_speed_rpm[axis] =
                    modbus_get_be16(&response[MKS_CONFIG_HMSPEED_OFFSET]);
                if (response[MKS_CONFIG_HMDIR_OFFSET] != 0U)
                    context.home_direction_mask |= bit;
                else
                    context.home_direction_mask &= (uint16_t)~bit;
                if (response[MKS_CONFIG_HMTRIG_OFFSET] != 0U)
                    context.home_trigger_high_mask |= bit;
                else
                    context.home_trigger_high_mask &= (uint16_t)~bit;
                if (response[MKS_CONFIG_ENDLIMIT_OFFSET] != 0U)
                    context.home_end_limit_mask |= bit;
                else
                    context.home_end_limit_mask &= (uint16_t)~bit;
                if (response[MKS_CONFIG_HM_MODE_OFFSET] != 0U)
                    context.home_no_limit_mask |= bit;
                else
                    context.home_no_limit_mask &= (uint16_t)~bit;
                if (response[MKS_CONFIG_REMAP_OFFSET] != 0U)
                    context.home_input_remapped_mask |= bit;
                else
                    context.home_input_remapped_mask &= (uint16_t)~bit;
                context.home_config_valid_mask |= bit;
                context.home_config_ms[axis] = now_ms;
                context.command_axis++;
                context.command_retry_after_ms = now_ms;
            }
        } else if (kind == TRANSACTION_HOME_PRIME) {
            if (!response_ok_for_write(response, response_length,
                                       MKS_REG_ABSOLUTE_COORDINATE, 4U)) {
                motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_add(TRACE_MOVE_FAULT, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_finish();
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else {
                const uint16_t bit = (uint16_t)(1U << axis);
                motion_trace_add(TRACE_HOME_PRIME_ACK, axis, now_ms,
                                 (uint16_t)context.actual_counts[axis]);
                context.home_prime_active_mask |= bit;
                context.home_prime_position_mask &= (uint16_t)~bit;
                context.home_stopped_samples[axis] = 0U;
                context.timeout_started_ms = now_ms;
            }
        } else if (kind == TRANSACTION_BACKOFF_RETRY) {
            if (!response_ok_for_write(response, response_length,
                                       MKS_REG_ABSOLUTE_COORDINATE, 4U)) {
                motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_add(TRACE_HOME_BACKOFF_FAULT, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_finish();
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                context.home_backoff_monitor_mask &=
                    (uint16_t)~(1U << axis);
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else {
                const uint16_t bit = (uint16_t)(1U << axis);
                context.home_backoff_retry_pending_mask &=
                    (uint16_t)~bit;
                context.home_backoff_start_counts[axis] =
                    context.actual_counts[axis];
                context.home_backoff_ack_ms[axis] = now_ms;
                context.home_backoff_progress_mask &= (uint16_t)~bit;
                motion_trace_add(TRACE_HOME_BACKOFF_RETRY_ACK, axis, now_ms,
                                 (uint16_t)context.command.target_counts[axis]);
            }
        } else if (kind == TRANSACTION_HOME_OFFSET_RETRY) {
            if (!response_ok_for_write(response, response_length,
                                       MKS_REG_ABSOLUTE_COORDINATE, 4U)) {
                motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_add(TRACE_HOME_OFFSET_RETRY_FAULT, axis, now_ms,
                                 (uint16_t)response_length);
                motion_trace_finish();
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                context.home_offset_retry_monitor_mask &=
                    (uint16_t)~(1U << axis);
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else {
                const uint16_t bit = (uint16_t)(1U << axis);
                context.home_offset_retry_pending_mask &=
                    (uint16_t)~bit;
                context.home_offset_retry_start_counts[axis] =
                    context.actual_counts[axis];
                context.home_offset_retry_ack_ms[axis] = now_ms;
                motion_trace_add(TRACE_HOME_OFFSET_RETRY_ACK, axis, now_ms,
                                 (uint16_t)context.home_offset_retry_count[axis]);
            }
        } else if (kind == TRANSACTION_COMMAND) {
            if (!command_response_ok(response, response_length)) {
                if (motion_trace_capture)
                    motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                     (uint16_t)response_length);
                if (motion_trace_capture &&
                    (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
                     context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
                     context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET)) {
                    const uint8_t fault_event =
                        context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
                        (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                         !home_offset_move_active()) ?
                            TRACE_HOME_FAULT : TRACE_MOVE_FAULT;
                    motion_trace_add(fault_event, axis, now_ms,
                                     (uint16_t)response_length);
                    motion_trace_finish();
                }
                context.fault |= MKS_MOTION_FAULT_RTU;
                context.state = MKS_MOTION_STATE_FAULT;
                modbus_rtu_bridge_request_mks_emergency_stop();
            } else {
                if (context.command.command == MKS_MOTION_COMMAND_GO_HOME)
                    motion_trace_add(TRACE_HOME_ACK, axis, now_ms,
                                     (uint16_t)response_length);
                else if (context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
                         context.move_enable_phase)
                    motion_trace_add(TRACE_MOVE_ENABLE_ACK, axis, now_ms,
                                     (uint16_t)response_length);
                else if (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                         context.home_offset_phase == HOME_OFFSET_ENABLING)
                    motion_trace_add(TRACE_HOME_OFFSET_ENABLE_ACK, axis, now_ms,
                                     (uint16_t)response_length);
                else if ((context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
                          !context.move_enable_phase) ||
                         home_offset_move_active())
                    motion_trace_add(TRACE_MOVE_ACK, axis, now_ms,
                                     (uint16_t)response_length);
                if (((context.home_backoff_monitor_mask &
                      (uint16_t)(1U << axis)) != 0U) &&
                    !context.move_enable_phase &&
                    (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
                     home_offset_move_active())) {
                    context.home_backoff_start_counts[axis] =
                        context.actual_counts[axis];
                    context.home_backoff_ack_ms[axis] = now_ms;
                    context.home_backoff_progress_mask &=
                        (uint16_t)~(1U << axis);
                }
                if (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                    context.home_offset_phase == HOME_OFFSET_MOVING) {
                    const uint16_t bit = (uint16_t)(1U << axis);
                    context.home_offset_retry_monitor_mask |= bit;
                    context.home_offset_retry_pending_mask &=
                        (uint16_t)~bit;
                    context.home_offset_retry_start_counts[axis] =
                        context.actual_counts[axis];
                    context.home_offset_retry_ack_ms[axis] = now_ms;
                }
                context.command_axis++;
                context.command_retry_count = 0U;
                context.command_retry_after_ms = now_ms;
                if (context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
                    context.move_enable_phase) {
                    uint8_t next_axis = context.command_axis;
                    while (next_axis < 3U && !axis_selected(next_axis))
                        next_axis++;
                    if (next_axis >= 3U) {
                        /* All requested axes accepted F3=1. Allow a fresh
                         * full timeout for the actual absolute move. */
                        context.move_enable_phase = false;
                        context.home_move_enable_pending = false;
                        context.timeout_started_ms = now_ms;
                        context.command_axis = 0U;
                        context.fresh_status_mask &=
                            (uint8_t)~context.command.axis_mask;
                        context.fresh_position_mask &=
                            (uint8_t)~context.command.axis_mask;
                        context.state = MKS_MOTION_STATE_DISPATCHING;
                    }
                }
                if (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                    context.home_offset_phase == HOME_OFFSET_ENABLING) {
                    uint8_t next_axis = context.command_axis;
                    while (next_axis < 3U && !axis_selected(next_axis))
                        next_axis++;
                    if (next_axis >= 3U) {
                        /* For a multi-axis HOME+OFFSET, every selected drive
                         * must acknowledge enable before any offset target is
                         * dispatched. Starting FC10 after only the first F3
                         * ACK could leave later axes disabled. */
                        context.home_offset_phase = HOME_OFFSET_PRIMING;
                        context.home_move_enable_pending = false;
                        context.home_prime_issued_mask = 0U;
                        context.home_prime_active_mask = 0U;
                        context.home_prime_position_mask = 0U;
                        /* Give the driver an acknowledged no-op absolute target
                         * at its just-homed encoder count before sending the
                         * actual offset; then require fresh stopped feedback. */
                        context.timeout_started_ms = now_ms;
                        context.home_offset_retry_monitor_mask = 0U;
                        context.home_offset_retry_pending_mask = 0U;
                        context.fresh_status_mask &=
                            (uint8_t)~context.command.axis_mask;
                        context.fresh_position_mask &=
                            (uint8_t)~context.command.axis_mask;
                        context.state = MKS_MOTION_STATE_EXECUTING;
                    } else {
                        context.state = MKS_MOTION_STATE_DISPATCHING;
                    }
                }
            }
        } else {
            bool valid = false;
            if (kind == TRANSACTION_STATUS && response_length == 7U &&
                response[1] == MODBUS_FC_READ_INPUT_REGISTERS && response[2] == 2U) {
                context.axis_status[axis] = response[4];
                context.fresh_status_mask |= (uint8_t)(1U << axis);
                context.last_status_ms[axis] = now_ms;
                if (context.state == MKS_MOTION_STATE_STOPPING &&
                    context.stop_feedback_verification_pending) {
                    const uint8_t bit = (uint8_t)(1U << axis);
                    if (context.axis_status[axis] == MKS_STATUS_STOPPED)
                        context.stop_confirmed_mask |= bit;
                    else
                        context.stop_confirmed_mask &= (uint8_t)~bit;
                }
                if (home_seek_active() &&
                    axis_selected(axis)) {
                    if (context.axis_status[axis] == MKS_STATUS_STOPPED) {
                        if (((context.home_limit_seen_mask &
                              (uint16_t)(1U << axis)) != 0U ||
                             (context.home_prime_active_mask &
                              (uint16_t)(1U << axis)) != 0U) &&
                            context.home_stopped_samples[axis] < UINT8_MAX)
                            context.home_stopped_samples[axis]++;
                    } else {
                        context.home_stopped_samples[axis] = 0U;
                    }
                }
                valid = true;
            } else if (kind == TRANSACTION_POSITION && response_length == 11U &&
                       response[1] == MODBUS_FC_READ_INPUT_REGISTERS && response[2] == 6U) {
                context.actual_counts[axis] = clamp_signed48_to_i32(&response[3]);
                context.fresh_position_mask |= (uint8_t)(1U << axis);
                context.last_position_ms[axis] = now_ms;
                if (home_seek_active() &&
                    axis_selected(axis)) {
                    if ((context.home_limit_seen_mask &
                         (uint16_t)(1U << axis)) != 0U)
                        context.home_post_limit_position_mask |=
                            (uint16_t)(1U << axis);
                    if ((context.home_prime_active_mask &
                         (uint16_t)(1U << axis)) != 0U)
                        context.home_prime_position_mask |=
                            (uint16_t)(1U << axis);
                }
                valid = true;
            } else if (kind == TRANSACTION_IO_STATUS && response_length == 7U &&
                       response[1] == MODBUS_FC_READ_INPUT_REGISTERS && response[2] == 2U) {
                const uint16_t bit = (uint16_t)(1U << axis);
                const bool input_high = (response[4] & 0x01U) != 0U;
                const bool trigger_high = (context.home_trigger_high_mask & bit) != 0U;
                context.axis_io_status[axis] = modbus_get_be16(&response[3]);
                context.fresh_io_mask |= (uint8_t)bit;
                context.last_io_ms[axis] = now_ms;
                const uint16_t old_limit_flags = context.home_limit_released_mask |
                                                 context.home_limit_seen_mask;
                if (home_seek_active() &&
                    axis_selected(axis)) {
                    if (input_high != trigger_high) {
                        /* If HOME starts with the switch already asserted,
                         * MKS first backs away from it. Do not mistake that
                         * initial level for completion; require a release
                         * followed by a fresh assertion. */
                        context.home_limit_released_mask |= bit;
                    } else if ((context.home_limit_released_mask & bit) != 0U) {
                        context.home_limit_seen_mask |= bit;
                    }
                    if (old_limit_flags != (context.home_limit_released_mask |
                                            context.home_limit_seen_mask))
                        motion_trace_add(TRACE_HOME_INPUT, axis, now_ms,
                            (uint16_t)(((response[4] & 0x01U) != 0U ? 1U : 0U) |
                                       (trigger_high ? 2U : 0U)));
                } else if ((context.home_backoff_required_mask & bit) != 0U &&
                           input_high != trigger_high) {
                    context.home_backoff_required_mask &= (uint16_t)~bit;
                    context.home_backoff_monitor_mask &= (uint16_t)~bit;
                    context.home_backoff_progress_mask &= (uint16_t)~bit;
                    motion_trace_add(TRACE_HOME_BACKOFF_RELEASE, axis, now_ms,
                                     context.axis_io_status[axis]);
                }
                valid = true;
            } else if (kind == TRANSACTION_SPEED && response_length == 7U &&
                       response[1] == MODBUS_FC_READ_INPUT_REGISTERS && response[2] == 2U) {
                context.axis_speed_rpm[axis] =
                    (int16_t)modbus_get_be16(&response[3]);
                context.fresh_speed_mask |= (uint8_t)(1U << axis);
                context.last_speed_ms[axis] = now_ms;
                valid = true;
            }
            if (valid) {
                if (kind != TRANSACTION_IO_STATUS)
                    context.poll_valid_mask[axis] |=
                        (uint8_t)(1U << (uint8_t)(kind - TRANSACTION_STATUS));
                context.poll_retry_count = 0U;

                /* Online state is derived from the ages of both samples.
                 * Speed is display-only and cannot remove an axis. */
                context.last_poll_ms = now_ms;
                advance_poll();
            } else if (kind == TRANSACTION_SPEED) {
                /* Preserve the status/position health decision; only mark
                 * speed telemetry unavailable for this sample. */
                context.axis_speed_rpm[axis] = 0;
                context.fresh_speed_mask &= (uint8_t)~(1U << axis);
                context.poll_retry_count = 0U;
                context.last_poll_ms = now_ms;
                advance_poll();
            } else {
                /* A CRC-valid but malformed/wrong-length reply is still a
                 * failed feedback sample: retry this same poll once. */
                if (motion_trace_capture && axis_selected(axis))
                    motion_trace_add(TRACE_RTU_MALFORMED, axis, now_ms,
                                     (uint16_t)response_length);
                context.last_poll_ms = now_ms;
                if (context.poll_retry_count < MKS_POLL_RETRY_LIMIT) {
                    context.poll_retry_count++;
                    context.poll_retry_after_ms = now_ms +
                                                  MKS_POLL_RETRY_DELAY_MS;
                } else {
                    context.poll_retry_count = 0U;
                    advance_poll();
                }
            }
        }
    }

    if (context.baud_scan_active && !context.rtu_pending && rtu_idle()) {
        if (context.baud_scan_cancel_requested) {
            const bool restored = gateway_rs485_uart_set_baud_rate(
                GATEWAY_RS485_BAUD_RATE);
            context.baud_scan_active = false;
            context.baud_scan_cancel_requested = false;
            gateway_io_map_publish_baud_scan(restored ? 4U : 3U,
                context.baud_scan_index, context.baud_scan_result_bits);
            context.state = MKS_MOTION_STATE_STOPPING;
            modbus_rtu_bridge_request_mks_emergency_stop();
        } else if (context.baud_scan_axis >= 3U) {
            const uint32_t shift = (uint32_t)context.baud_scan_index * 3U;
            context.baud_scan_result_bits |=
                ((uint32_t)context.baud_scan_current_mask & 0x07U) << shift;
            context.baud_scan_index++;
            context.baud_scan_axis = 0U;
            context.baud_scan_current_mask = 0U;
            if (context.baud_scan_index >= MKS_BAUD_SCAN_COUNT) {
                const bool restored = gateway_rs485_uart_set_baud_rate(
                    GATEWAY_RS485_BAUD_RATE);
                context.baud_scan_active = false;
                context.state = restored ? MKS_MOTION_STATE_DONE :
                                          MKS_MOTION_STATE_FAULT;
                if (!restored) context.fault = MKS_MOTION_FAULT_RTU;
                context.last_poll_ms = now_ms;
                gateway_io_map_publish_baud_scan(restored ? 2U : 3U,
                                                 MKS_BAUD_SCAN_COUNT - 1U,
                                                 context.baud_scan_result_bits);
            } else {
                if (gateway_rs485_uart_set_baud_rate(
                        baud_scan_rates[context.baud_scan_index])) {
                    gateway_io_map_publish_baud_scan(1U,
                        context.baud_scan_index, context.baud_scan_result_bits);
                } else {
                    const bool restored = gateway_rs485_uart_set_baud_rate(
                        GATEWAY_RS485_BAUD_RATE);
                    context.baud_scan_active = false;
                    context.state = MKS_MOTION_STATE_FAULT;
                    context.fault = MKS_MOTION_FAULT_RTU;
                    gateway_io_map_publish_baud_scan(restored ? 3U : 3U,
                        context.baud_scan_index, context.baud_scan_result_bits);
                }
            }
        } else {
            uint8_t pdu[5] = { MODBUS_FC_READ_INPUT_REGISTERS, 0U, 0U, 0U, 1U };
            modbus_put_be16(&pdu[1], MKS_REG_STATUS);
            (void)start_pdu((uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST +
                                     context.baud_scan_axis),
                            pdu, sizeof(pdu), now_ms, TRANSACTION_BAUD_SCAN);
        }
    }

    if (!context.baud_scan_active && context.state == MKS_MOTION_STATE_DISPATCHING && !context.rtu_pending) {
        while (context.command_axis < 3U && !axis_selected(context.command_axis))
            context.command_axis++;
        if (context.command_axis >= 3U) {
            context.accepted_sequence = context.command.sequence;
            context.state = (context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
                             context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
                             context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET) ?
                            MKS_MOTION_STATE_EXECUTING : MKS_MOTION_STATE_DONE;
            context.poll_axis = 0U;
            context.poll_field = 0U;
            context.last_poll_ms = now_ms;
        } else if ((int32_t)(now_ms - context.command_retry_after_ms) >= 0) {
            (void)start_axis_command(context.command_axis, now_ms);
        }
    }

    monitor_home_backoff(now_ms);
    monitor_home_offset_start(now_ms);

    /* PRIME is a per-axis no-op transaction. Keep it out of the all-axes
     * stopped gate below: demanding all selected status samples to be fresh
     * together can prevent the first/next prime from ever being dispatched
     * when the RTU poller updates the drives sequentially. Each candidate
     * axis is checked for fresh status+position in start_home_prime(), and
     * the transition to actual offset motion still requires all axes to have
     * post-prime position feedback plus repeated stopped samples. */
    if (context.state == MKS_MOTION_STATE_EXECUTING &&
        context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
        context.home_offset_phase == HOME_OFFSET_PRIMING &&
        elapsed(now_ms, context.timeout_started_ms, 100U)) {
        const uint8_t selected_mask =
            (uint8_t)(context.command.axis_mask & 0x07U);
        if (context.home_prime_issued_mask != selected_mask) {
            if (!context.rtu_pending && rtu_idle())
                (void)start_home_prime(now_ms);
        } else if (context.home_prime_active_mask == selected_mask &&
                   all_selected_home_prime_complete(now_ms)) {
            context.home_offset_phase = HOME_OFFSET_MOVING;
            context.timeout_started_ms = now_ms;
            context.command_axis = 0U;
            context.command_retry_count = 0U;
            context.command_retry_after_ms = now_ms;
            context.home_offset_retry_monitor_mask = 0U;
            context.home_offset_retry_pending_mask = 0U;
            context.fresh_status_mask &=
                (uint8_t)~context.command.axis_mask;
            context.fresh_position_mask &=
                (uint8_t)~context.command.axis_mask;
            motion_trace_add(TRACE_MOVE_REQUEST, motion_trace_axis,
                             now_ms, context.command.axis_mask);
            context.state = MKS_MOTION_STATE_DISPATCHING;
        }
    }

    if (context.state == MKS_MOTION_STATE_EXECUTING &&
        !selected_feedback_fresh(now_ms) &&
        !(context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
          context.home_offset_phase == HOME_OFFSET_PRIMING)) {
        /* PRIME dispatches a no-op coordinate separately for each axis. Its
         * freshness interlock is therefore per-axis, not a requirement that
         * every axis remain fresh in the same instant. Missing samples here
         * are allowed to recover via polling; the phase timeout still faults
         * and stops the bus if feedback never returns. Actual offset motion
         * continues to require fresh feedback for all selected axes. */
        context.fault |= MKS_MOTION_FAULT_RTU;
        context.state = MKS_MOTION_STATE_FAULT;
        motion_trace_add_feedback_stale_axes(now_ms);
        motion_trace_finish();
        modbus_rtu_bridge_request_mks_emergency_stop();
    }

    if (context.state == MKS_MOTION_STATE_EXECUTING &&
        elapsed(now_ms, context.timeout_started_ms,
                context.command.timeout_ms)) {
        if (motion_trace_capture) {
            const uint8_t event =
                (context.command.command == MKS_MOTION_COMMAND_GO_HOME ||
                 (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET &&
                  !home_offset_move_active())) ?
                    TRACE_HOME_FAULT : TRACE_MOVE_TIMEOUT;
            for (uint8_t axis = 0U; axis < 3U; ++axis)
                if (axis_selected(axis))
                    motion_trace_add(event, axis, now_ms,
                        (uint16_t)(context.command.timeout_ms > UINT16_MAX ?
                                   UINT16_MAX : context.command.timeout_ms));
            motion_trace_finish();
        }
        context.fault |= MKS_MOTION_FAULT_TIMEOUT;
        context.state = MKS_MOTION_STATE_FAULT;
        modbus_rtu_bridge_request_mks_emergency_stop();
    }

    refresh_online_mask(now_ms);
    recover_uart_if_feedback_outage(now_ms);

    motion_trace_drain(now_ms);

    if (!context.rtu_pending &&
        (context.state == MKS_MOTION_STATE_IDLE ||
         context.state == MKS_MOTION_STATE_DONE ||
         context.state == MKS_MOTION_STATE_EXECUTING ||
         context.state == MKS_MOTION_STATE_FAULT ||
         (context.state == MKS_MOTION_STATE_STOPPING &&
          context.stop_feedback_verification_pending &&
          context.stop_feedback_verification_started)) &&
        !context.baud_scan_active &&
        elapsed(now_ms, context.last_poll_ms,
                background_poll_interval_ms()) &&
        (context.poll_retry_count == 0U ||
         (int32_t)(now_ms - context.poll_retry_after_ms) >= 0))
        (void)start_poll(now_ms);

    if (context.state == MKS_MOTION_STATE_EXECUTING &&
        elapsed(now_ms, context.timeout_started_ms, 100U) &&
        all_selected_stopped(now_ms)) {
        if (context.command.command == MKS_MOTION_COMMAND_HOME_OFFSET) {
            if (context.home_offset_phase == HOME_OFFSET_SEEKING &&
                all_selected_home_limits_confirmed()) {
                const uint16_t j1_bit = 0x01U;
                if ((context.command.axis_mask & j1_bit) != 0U &&
                    (context.fresh_io_mask & j1_bit) != 0U &&
                    home_input_asserted(0U)) {
                    context.home_backoff_required_mask |= j1_bit;
                    if (context.command.target_counts[0] >=
                        context.actual_counts[0]) {
                        motion_trace_add(TRACE_HOME_BACKOFF_FAULT, 0U,
                                         now_ms, 2U);
                        motion_trace_finish();
                        context.fault = MKS_MOTION_FAULT_INVALID_COMMAND;
                        context.state = MKS_MOTION_STATE_FAULT;
                    } else {
                        context.home_backoff_monitor_mask |= j1_bit;
                        context.home_backoff_retry_count[0] = 0U;
                    }
                }
                if (context.state != MKS_MOTION_STATE_FAULT) {
                    context.home_offset_phase = HOME_OFFSET_ENABLING;
                    context.command_axis = 0U;
                    context.command_retry_count = 0U;
                    context.command_retry_after_ms = now_ms;
                    context.state = MKS_MOTION_STATE_DISPATCHING;
                }
            } else if (home_offset_move_active()) {
                if ((context.home_backoff_required_mask &
                     context.command.axis_mask & 0x01U) != 0U) {
                    fault_home_backoff(0U, now_ms, 5U);
                } else {
                    motion_trace_add(TRACE_HOME_OFFSET_DONE, motion_trace_axis,
                                     now_ms, 0U);
                    motion_trace_finish();
                    context.state = MKS_MOTION_STATE_DONE;
                }
            }
        } else if (context.command.command != MKS_MOTION_COMMAND_GO_HOME) {
            if (context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
                (context.home_backoff_required_mask &
                 context.command.axis_mask & 0x01U) != 0U) {
                fault_home_backoff(0U, now_ms, 5U);
            } else if (context.command.command == MKS_MOTION_COMMAND_MOVE_J &&
                motion_trace_capture) {
                for (uint8_t axis = 0U; axis < 3U; ++axis)
                    if (axis_selected(axis))
                        motion_trace_add(TRACE_MOVE_DONE, axis, now_ms, 0U);
                motion_trace_finish();
            }
            context.state = MKS_MOTION_STATE_DONE;
        } else if (all_selected_home_limits_confirmed()) {
            const uint16_t selected_mask = (uint16_t)(context.command.axis_mask & 0x07U);
            if (context.home_prime_issued_mask != selected_mask) {
                if (!context.rtu_pending && rtu_idle())
                    (void)start_home_prime(now_ms);
            } else if (context.home_prime_active_mask == selected_mask &&
                       all_selected_home_prime_complete(now_ms)) {
                motion_trace_add(TRACE_HOME_DONE, 0xFFU, now_ms,
                                 context.home_prime_active_mask);
                if ((selected_mask & 0x01U) != 0U &&
                    (context.fresh_io_mask & 0x01U) != 0U &&
                    home_input_asserted(0U))
                    context.home_backoff_required_mask |= 0x01U;
                context.home_move_enable_pending = true;
                context.state = MKS_MOTION_STATE_DONE;
            }
        }
    }

    if (context.state == MKS_MOTION_STATE_STOPPING &&
        context.stop_feedback_verification_pending &&
        context.stop_feedback_verification_started) {
        if (context.stop_confirmed_mask == 0x07U) {
            context.stop_feedback_verification_pending = false;
            context.state = context.fault == MKS_MOTION_FAULT_NONE ?
                            MKS_MOTION_STATE_DONE : MKS_MOTION_STATE_FAULT;
        } else if (elapsed(now_ms,
                           context.stop_feedback_verification_started_ms,
                           MKS_STOP_VERIFY_TIMEOUT_MS)) {
            if (context.rtu_pending) {
                modbus_rtu_bridge_cancel();
                context.rtu_pending = false;
                context.transaction = TRANSACTION_NONE;
            }
            context.fault |= MKS_MOTION_FAULT_TIMEOUT;
            context.stop_feedback_verification_pending = false;
            context.state = MKS_MOTION_STATE_FAULT;
        }
    }

    if (motion_trace_capture &&
        (home_seek_active() ||
         context.command.command == MKS_MOTION_COMMAND_MOVE_J ||
         home_offset_move_active()) &&
        elapsed(now_ms, motion_trace_last_sample_ms,
                MKS_MOTION_TRACE_SAMPLE_MS)) {
        if (motion_trace_axis < 3U && axis_selected(motion_trace_axis))
            motion_trace_add(
                home_seek_active() ?
                    TRACE_HOME_SAMPLE : TRACE_MOVE_SAMPLE,
                motion_trace_axis, now_ms,
                (uint16_t)(((context.home_limit_released_mask >>
                             motion_trace_axis) & 1U) |
                           (((context.home_limit_seen_mask >>
                              motion_trace_axis) & 1U) << 1U) |
                           (((context.home_prime_active_mask >>
                              motion_trace_axis) & 1U) << 2U)));
        motion_trace_last_sample_ms = now_ms;
    }

    publish(now_ms);
    motion_trace_drain(now_ms);
}
