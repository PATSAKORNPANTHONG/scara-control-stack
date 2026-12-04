/*
 * Non-blocking Modbus RTU master state machine.
 *
 * Each scheduler call performs only a finite amount of FIFO work:
 *   unicast:  TX_FILL -> TX_DRAIN -> RX_COLLECT -> SUCCESS/FAILURE -> QUIET
 *   broadcast: TX_FILL -> TX_DRAIN -> SILENT_GUARD -> BROADCAST_SENT
 * It never waits in a DelayUs loop for an MKS response. The TCP layer keeps
 * the original request pending and sends its response only when this machine
 * reaches a terminal state.
 */
#include "modbus_rtu_bridge.h"
#include "modbus_protocol.h"
#include "gateway_config.h"
#include "gateway_io_map.h"
#include "gateway_rs485_uart.h"
#if defined(GATEWAY_USE_FREERTOS)
#include "gateway_rtos.h"
#endif

#include <string.h>

typedef enum {
    RTU_STATE_IDLE = 0,
    RTU_STATE_TX,
    RTU_STATE_RX,
    RTU_STATE_BROADCAST_GUARD,
    RTU_STATE_BROADCAST_SENT,
    RTU_STATE_SUCCESS,
    RTU_STATE_FAILURE,
    /* Enforce a full RTU silent interval after a transaction before another
     * master request is allowed onto the shared multidrop bus. */
    RTU_STATE_QUIET
} rtu_state_t;

typedef enum {
    RTU_OWNER_NONE = 0,
    RTU_OWNER_TCP,
    RTU_OWNER_SAFETY
} rtu_owner_t;

static rtu_state_t state;
static rtu_owner_t owner;
static uint8_t request_unit;
static uint8_t request_function;
static uint8_t request_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t request_frame_length;
static uint8_t response_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t response_length;
static uint32_t transaction_started_ms;
static uint32_t last_rx_ms;
static bool quiet_anchor_on_next_tick;
static bool safety_requested;
static bool safety_broadcast_pending;
static uint8_t safety_next_unit;
static uint8_t safety_success_mask;
static uint8_t safety_failure_mask;
static uint16_t diagnostic_request_count;
static uint16_t diagnostic_success_count;
static uint16_t diagnostic_empty_timeout_count;
static uint16_t diagnostic_invalid_frame_count;
static uint16_t diagnostic_last_rx_length;
static uint16_t diagnostic_last_result;
static modbus_rtu_trace_t last_trace;
static uint32_t next_trace_id;
static uint32_t last_tick_ms;
static bool tick_seen;

static uint32_t interframe_timeout_ms(void)
{
    const uint32_t baud = gateway_rs485_uart_get_baud_rate();
    /* 3.5 characters of 8N1 at <= 19200 baud, rounded up to the 1 ms task
     * tick. At higher baud use the configured 1.75 ms, rounded to 2 ms. */
    if (baud != 0U && baud <= 19200U) {
        const uint32_t bit_time_us = (35000000U + baud - 1U) / baud;
        const uint32_t ms = (bit_time_us + 999U) / 1000U;
        return ms < GATEWAY_RTU_INTERFRAME_TIMEOUT_MS ?
               GATEWAY_RTU_INTERFRAME_TIMEOUT_MS : ms;
    }
    return GATEWAY_RTU_INTERFRAME_TIMEOUT_MS;
}

static uint32_t tx_timeout_ms(void)
{
    const uint32_t baud = gateway_rs485_uart_get_baud_rate();
    uint32_t wire_time_ms;

    /* A request can legitimately take longer than the response timeout to
     * leave the UART at a low baud. Keep TX bounded, but grant its 8N1 wire
     * time plus the normal response-timeout margin. */
    if (baud == 0U) return GATEWAY_RTU_RESPONSE_TIMEOUT_MS;
    wire_time_ms = (uint32_t)((request_frame_length * 10000U + baud - 1U) /
                              baud);
    return GATEWAY_RTU_RESPONSE_TIMEOUT_MS + wire_time_ms;
}

enum {
    RTU_DIAGNOSTIC_NONE = 0U,
    RTU_DIAGNOSTIC_SUCCESS = 1U,
    RTU_DIAGNOSTIC_EMPTY_TIMEOUT = 2U,
    RTU_DIAGNOSTIC_INVALID_FRAME = 3U,
    RTU_DIAGNOSTIC_TX_TIMEOUT = 4U
};

static void publish_diagnostics(void)
{
    gateway_io_map_publish_rtu_diagnostics(
        diagnostic_request_count, diagnostic_success_count,
        diagnostic_empty_timeout_count, diagnostic_invalid_frame_count,
        diagnostic_last_rx_length, diagnostic_last_result);
}

static const uint8_t mks_emergency_stop_pdu[] = {
    MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
};

static bool elapsed(uint32_t now_ms, uint32_t then_ms, uint32_t interval_ms)
{
    return (uint32_t)(now_ms - then_ms) >= interval_ms;
}

static bool valid_response(const uint8_t *frame, size_t length)
{
    uint16_t received_crc;
    if (!frame || length < 5U || frame[0] != request_unit ||
        (frame[1] != request_function &&
         frame[1] != (uint8_t)(request_function | 0x80U))) return false;
    received_crc = (uint16_t)frame[length - 2U] |
                   ((uint16_t)frame[length - 1U] << 8U);
    if (modbus_rtu_crc16(frame, length - 2U) != received_crc) return false;

    /* An exception response is always Unit + exception-FC + code + CRC. */
    if (frame[1] == (uint8_t)(request_function | 0x80U)) return length == 5U;

    switch (request_function) {
    case MODBUS_FC_READ_COILS:
    case MODBUS_FC_READ_DISCRETE_INPUTS: {
        const uint16_t quantity = modbus_get_be16(&request_frame[4]);
        const uint8_t expected_bytes = (uint8_t)((quantity + 7U) / 8U);
        return length == (size_t)frame[2] + 5U && frame[2] == expected_bytes;
    }
    case MODBUS_FC_READ_HOLDING_REGISTERS:
    case MODBUS_FC_READ_INPUT_REGISTERS: {
        const uint16_t quantity = modbus_get_be16(&request_frame[4]);
        return length == (size_t)frame[2] + 5U &&
               frame[2] == (uint8_t)(quantity * 2U);
    }
    case MODBUS_FC_WRITE_SINGLE_COIL:
    case MODBUS_FC_WRITE_MULTIPLE_COILS:
        return length == 8U && request_frame_length >= 8U &&
               frame[2] == request_frame[2] && frame[3] == request_frame[3] &&
               frame[4] == request_frame[4] && frame[5] == request_frame[5];
    case MODBUS_FC_WRITE_SINGLE_REGISTER:
        /* MKS manual V1.0.9 section 2.4 uses data 0xFFFF to report a
         * syntactically valid FC06 configuration that the drive rejected. */
        return length == 8U && request_frame_length >= 8U &&
               frame[2] == request_frame[2] && frame[3] == request_frame[3] &&
               ((frame[4] == request_frame[4] && frame[5] == request_frame[5]) ||
                (frame[4] == 0xFFU && frame[5] == 0xFFU));
    case MODBUS_FC_WRITE_MULTIPLE_REGISTERS:
        /* The corresponding MKS FC10 failure response returns count zero. */
        return length == 8U && request_frame_length >= 8U &&
               frame[2] == request_frame[2] && frame[3] == request_frame[3] &&
               ((frame[4] == request_frame[4] && frame[5] == request_frame[5]) ||
                (frame[4] == 0U && frame[5] == 0U));
    default:
        /* Preserve transparent routing for vendor-specific functions. CRC,
         * Unit ID and Function Code have still been verified above. */
        return true;
    }
}

static bool accepted_response(const uint8_t *frame, size_t length)
{
    if (!valid_response(frame, length)) return false;
    /* A Modbus exception is a valid response to forward to a TCP client, but
     * it does not prove that an internal emergency-stop command executed. */
    if (owner != RTU_OWNER_SAFETY) return true;
    if ((frame[1] & 0x80U) != 0U) return false;
    if (request_function == MODBUS_FC_WRITE_SINGLE_REGISTER &&
        length == 8U && frame[4] == 0xFFU && frame[5] == 0xFFU) return false;
    if (request_function == MODBUS_FC_WRITE_MULTIPLE_REGISTERS &&
        length == 8U && frame[4] == 0U && frame[5] == 0U) return false;
    return true;
}

#define RTU_MAX_LEADING_NOISE_BYTES (4U)
static size_t expected_response_length(const uint8_t *frame, size_t length);

/* A few garbage bytes can precede an otherwise valid MKS response on this
 * bus. Resynchronize only to a suffix that passes the same Unit/FC/length,
 * CRC, request-echo, and safety acceptance checks as a clean frame. */
static size_t find_valid_response_suffix(size_t raw_length)
{
    const size_t max_prefix = raw_length > 5U ?
        ((raw_length - 5U) < RTU_MAX_LEADING_NOISE_BYTES ?
         raw_length - 5U : RTU_MAX_LEADING_NOISE_BYTES) : 0U;

    for (size_t prefix = 1U; prefix <= max_prefix; ++prefix) {
        const size_t candidate_length = raw_length - prefix;
        const uint8_t *candidate = &response_frame[prefix];

        if (expected_response_length(candidate, candidate_length) ==
                candidate_length &&
            accepted_response(candidate, candidate_length))
            return prefix;
    }
    return 0U;
}

static void report_response_resync(uint32_t now_ms, size_t raw_length,
                                   size_t prefix_length,
                                   size_t frame_length)
{
#if defined(GATEWAY_USE_FREERTOS)
    gateway_timing_diagnostic_t record;
    memset(&record, 0, sizeof(record));
    record.event = GATEWAY_DIAG_EVENT_MOTION_RTU_RESYNC;
    record.observed_ms = now_ms;
    record.detail_a = last_trace.transaction_id;
    record.detail_b = request_unit;
    record.detail_c = request_function;
    record.detail_d = (uint32_t)raw_length;
    record.detail_e = (uint32_t)prefix_length;
    record.detail_f = (uint32_t)frame_length;
    record.motion_rtu_tx_length = last_trace.request_length;
    record.motion_rtu_tx_preview_length = last_trace.request_preview_length;
    memcpy(record.motion_rtu_tx_preview, last_trace.request_preview,
           record.motion_rtu_tx_preview_length);
    record.motion_rtu_rx_preview_length = (uint8_t)(
        raw_length < GATEWAY_MOTION_RTU_PREVIEW_LENGTH ?
        raw_length : GATEWAY_MOTION_RTU_PREVIEW_LENGTH);
    memcpy(record.motion_rtu_rx_preview, response_frame,
           record.motion_rtu_rx_preview_length);
    (void)gateway_rtos_timing_diagnostic_enqueue(&record);
#else
    (void)now_ms;
    (void)raw_length;
    (void)prefix_length;
    (void)frame_length;
#endif
}

static void report_invalid_response(uint32_t now_ms, uint32_t stage)
{
#if defined(GATEWAY_USE_FREERTOS)
    gateway_timing_diagnostic_t record;
    const bool unit_matches = response_length >= 1U &&
                              response_frame[0] == request_unit;
    const bool function_matches = response_length >= 2U &&
        (response_frame[1] == request_function ||
         response_frame[1] == (uint8_t)(request_function | 0x80U));
    const bool crc_available = response_length >= 4U;
    uint16_t received_crc = 0U;
    uint16_t calculated_crc = 0U;
    uint32_t flags = (unit_matches ? 1U : 0U) |
                     (function_matches ? 2U : 0U);

    if (crc_available) {
        received_crc = (uint16_t)response_frame[response_length - 2U] |
                       ((uint16_t)response_frame[response_length - 1U] << 8U);
        calculated_crc = modbus_rtu_crc16(response_frame, response_length - 2U);
        flags |= 1U << 5U;
        if (received_crc == calculated_crc) flags |= 1U << 2U;
    }
    if (valid_response(response_frame, response_length)) flags |= 1U << 3U;
    if (accepted_response(response_frame, response_length)) flags |= 1U << 4U;

    memset(&record, 0, sizeof(record));
    record.event = GATEWAY_DIAG_EVENT_MOTION_RTU_INVALID;
    record.observed_ms = now_ms;
    record.unit_id = request_unit;
    record.function_code = request_function;
    record.detail_a = last_trace.transaction_id;
    record.detail_b = (uint32_t)owner;
    record.detail_c = stage;
    record.detail_d = last_trace.expected_response_length;
    record.detail_e = (uint32_t)response_length;
    record.detail_f = (uint32_t)expected_response_length(response_frame,
                                                         response_length);
    record.detail_j = last_trace.tx_completed ?
        last_trace.tx_completed_ms - last_trace.tx_started_ms : 0U;
    record.detail_k = last_trace.first_rx_seen && last_trace.tx_completed ?
        last_trace.first_rx_ms - last_trace.tx_completed_ms : 0U;
    record.detail_l = last_trace.first_rx_seen ?
        last_trace.last_rx_ms - last_trace.first_rx_ms : 0U;
    record.detail_m = last_trace.max_service_gap_ms;
    record.detail_n = received_crc;
    record.detail_o = calculated_crc;
    record.detail_p = flags;
    record.motion_rtu_tx_length = last_trace.request_length;
    record.motion_rtu_tx_preview_length = last_trace.request_preview_length;
    memcpy(record.motion_rtu_tx_preview, last_trace.request_preview,
           record.motion_rtu_tx_preview_length);
    record.motion_rtu_rx_preview_length = (uint8_t)(
        response_length < GATEWAY_MOTION_RTU_PREVIEW_LENGTH ?
        response_length : GATEWAY_MOTION_RTU_PREVIEW_LENGTH);
    memcpy(record.motion_rtu_rx_preview, response_frame,
           record.motion_rtu_rx_preview_length);
    (void)gateway_rtos_timing_diagnostic_enqueue(&record);
#else
    (void)now_ms;
    (void)stage;
#endif
}

static size_t expected_response_length(const uint8_t *frame, size_t length)
{
    if (frame == NULL || length < 2U) return 0U;
    if ((frame[1] & 0x80U) != 0U) return 5U;
    switch (frame[1]) {
    case MODBUS_FC_READ_COILS:
    case MODBUS_FC_READ_DISCRETE_INPUTS:
    case MODBUS_FC_READ_HOLDING_REGISTERS:
    case MODBUS_FC_READ_INPUT_REGISTERS:
        return length >= 3U ? (size_t)frame[2] + 5U : 0U;
    case MODBUS_FC_WRITE_SINGLE_COIL:
    case MODBUS_FC_WRITE_MULTIPLE_COILS:
    case MODBUS_FC_WRITE_SINGLE_REGISTER:
    case MODBUS_FC_WRITE_MULTIPLE_REGISTERS:
        return 8U;
    default:
        /* Vendor-specific frames have no standard length. Let the RTU
         * inter-frame detector delimit them as before. */
        return 0U;
    }
}

static uint16_t expected_request_response_length(const uint8_t *frame,
                                                size_t length)
{
    uint16_t quantity;
    if (frame == NULL || length < 2U) return 0U;
    if ((frame[1] & 0x80U) != 0U) return 5U;
    switch (frame[1]) {
    case MODBUS_FC_READ_COILS:
    case MODBUS_FC_READ_DISCRETE_INPUTS:
    case MODBUS_FC_READ_HOLDING_REGISTERS:
    case MODBUS_FC_READ_INPUT_REGISTERS:
        if (length < 6U) return 0U;
        quantity = modbus_get_be16(&frame[4]);
        return (uint16_t)(5U + quantity * 2U);
    case MODBUS_FC_WRITE_SINGLE_COIL:
    case MODBUS_FC_WRITE_MULTIPLE_COILS:
    case MODBUS_FC_WRITE_SINGLE_REGISTER:
    case MODBUS_FC_WRITE_MULTIPLE_REGISTERS:
        return 8U;
    default:
        return 0U;
    }
}

uint16_t modbus_rtu_crc16(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xFFFFU;
    for (size_t i = 0U; i < length; ++i) {
        crc ^= data[i];
        for (uint8_t bit = 0U; bit < 8U; ++bit)
            crc = (crc & 1U) ? (uint16_t)((crc >> 1U) ^ 0xA001U) :
                               (uint16_t)(crc >> 1U);
    }
    return crc;
}

static bool start_request(uint8_t unit_id, const uint8_t *pdu, size_t pdu_len,
                          uint32_t now_ms, rtu_owner_t request_owner)
{
    uint16_t crc;
    if (state != RTU_STATE_IDLE || !pdu || pdu_len == 0U ||
        pdu_len > MODBUS_PDU_MAX_LENGTH) return false;

    /* Unit 0 is legal for a validated PLC write or the internal MKS emergency
     * stop. No other owner exists. */

    request_frame[0] = unit_id;
    for (size_t i = 0U; i < pdu_len; ++i) request_frame[1U + i] = pdu[i];
    crc = modbus_rtu_crc16(request_frame, pdu_len + 1U);
    request_frame[pdu_len + 1U] = (uint8_t)crc;
    request_frame[pdu_len + 2U] = (uint8_t)(crc >> 8U);
    request_frame_length = pdu_len + 3U;
    request_unit = unit_id;
    request_function = pdu[0];
    response_length = 0U;
    transaction_started_ms = now_ms;
    last_rx_ms = now_ms;

    if (!gateway_rs485_uart_start_tx(request_frame, request_frame_length)) return false;
    memset(&last_trace, 0, sizeof(last_trace));
    last_trace.transaction_id = ++next_trace_id;
    last_trace.tx_started_ms = now_ms;
    last_trace.expected_response_length =
        expected_request_response_length(request_frame, request_frame_length);
    last_trace.request_length = (uint16_t)request_frame_length;
    last_trace.request_preview_length = (uint8_t)(
        request_frame_length < MODBUS_RTU_TRACE_TX_PREVIEW_LENGTH ?
        request_frame_length : MODBUS_RTU_TRACE_TX_PREVIEW_LENGTH);
    memcpy(last_trace.request_preview, request_frame,
           last_trace.request_preview_length);
    last_trace.unit_id = unit_id;
    last_trace.function = request_function;
    last_trace.owner = (uint8_t)request_owner;
    last_trace.baud_rate = gateway_rs485_uart_get_baud_rate();
    last_tick_ms = now_ms;
    tick_seen = true;
    diagnostic_request_count++;
    diagnostic_last_rx_length = 0U;
    diagnostic_last_result = RTU_DIAGNOSTIC_NONE;
    publish_diagnostics();
    owner = request_owner;
    state = RTU_STATE_TX;
    return true;
}

bool modbus_rtu_bridge_start(uint8_t unit_id, const uint8_t *pdu, size_t pdu_len,
                             uint32_t now_ms)
{
    if (safety_requested || owner == RTU_OWNER_SAFETY) return false;
    return start_request(unit_id, pdu, pdu_len, now_ms, RTU_OWNER_TCP);
}

/* Set to 1 to build the pre-refactor tick sequence, kept verbatim below for
 * A/B comparison on hardware. Both variants implement the same state machine;
 * the refactor only splits it into one handler per state. */
#ifndef GATEWAY_RTU_LEGACY_SEQUENCE
#define GATEWAY_RTU_LEGACY_SEQUENCE (1U)
#endif

/* Stage codes reported in [MOTION-RTU-INVALID] (decoded by gateway_rtos.c). */
enum {
    RTU_INVALID_STAGE_LENGTH_MATCH = 1U,
    RTU_INVALID_STAGE_QUIET_GAP = 2U
};

#if GATEWAY_RTU_LEGACY_SEQUENCE
/* ---- Legacy sequence (before 2026-10-29 refactor) ---------------------- */
void modbus_rtu_bridge_tick(uint32_t now_ms)
{
    size_t received;

    if (tick_seen && (state == RTU_STATE_TX || state == RTU_STATE_RX)) {
        const uint32_t service_gap = now_ms - last_tick_ms;
        if (service_gap > last_trace.max_service_gap_ms)
            last_trace.max_service_gap_ms = service_gap;
    }
    last_tick_ms = now_ms;
    tick_seen = true;

    if (state == RTU_STATE_QUIET) {
        uint8_t discarded[MODBUS_RTU_ADU_MAX_LENGTH];

        /* Drain late/stray slave bytes during the turnaround window. Any
         * received byte restarts the required silent interval, so a retry
         * cannot begin in the middle of a delayed response. */
        if (quiet_anchor_on_next_tick) {
            last_rx_ms = now_ms;
            quiet_anchor_on_next_tick = false;
        }
        received = gateway_rs485_uart_read_available(discarded,
                                                      sizeof(discarded));
        if (received != 0U) last_rx_ms = now_ms;
        if (elapsed(now_ms, last_rx_ms, interframe_timeout_ms()))
            state = RTU_STATE_IDLE;
        return;
    }

    if (owner == RTU_OWNER_SAFETY && state == RTU_STATE_BROADCAST_SENT) {
        /* The broadcast gives every drive the earliest possible stop command,
         * but it cannot set an acknowledgement mask because slaves are silent.
         * Continue with Units 1..3 to verify/retry the command individually. */
        response_length = 0U;
        owner = RTU_OWNER_NONE;
        state = RTU_STATE_IDLE;
        safety_broadcast_pending = false;
    }

    if (owner == RTU_OWNER_SAFETY &&
        (state == RTU_STATE_SUCCESS || state == RTU_STATE_FAILURE)) {
        if (state == RTU_STATE_FAILURE) quiet_anchor_on_next_tick = true;
        const uint8_t bit = (uint8_t)(1U << (request_unit - GATEWAY_MKS_UNIT_ID_FIRST));
        if (state == RTU_STATE_SUCCESS) safety_success_mask |= bit;
        else safety_failure_mask |= bit;
        response_length = 0U;
        owner = RTU_OWNER_NONE;
        state = RTU_STATE_QUIET;
        safety_next_unit++;
    }

    if (safety_requested && state == RTU_STATE_IDLE) {
        if (safety_broadcast_pending) {
            if (!start_request(MODBUS_RTU_BROADCAST_UNIT_ID,
                               mks_emergency_stop_pdu,
                               sizeof(mks_emergency_stop_pdu), now_ms,
                               RTU_OWNER_SAFETY))
                safety_broadcast_pending = false;
            return;
        }
        if (safety_next_unit > GATEWAY_MKS_UNIT_ID_LAST) {
            safety_requested = false;
            return;
        }
        if (!start_request(safety_next_unit, mks_emergency_stop_pdu,
                           sizeof(mks_emergency_stop_pdu), now_ms,
                           RTU_OWNER_SAFETY)) {
            safety_failure_mask |= (uint8_t)(1U <<
                (safety_next_unit - GATEWAY_MKS_UNIT_ID_FIRST));
            safety_next_unit++;
        }
        return;
    }

    if (state == RTU_STATE_TX) {
        gateway_rs485_uart_service_tx();
        if (gateway_rs485_uart_tx_complete()) {
            last_rx_ms = now_ms;
            last_trace.tx_completed_ms = now_ms;
            last_trace.tx_completed = true;
            state = (request_unit == MODBUS_RTU_BROADCAST_UNIT_ID) ?
                    RTU_STATE_BROADCAST_GUARD : RTU_STATE_RX;
        } else if (elapsed(now_ms, transaction_started_ms,
                           tx_timeout_ms())) {
            gateway_rs485_uart_abort();
            diagnostic_last_result = RTU_DIAGNOSTIC_TX_TIMEOUT;
            last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
            last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_TX_TIMEOUT;
            publish_diagnostics();
            state = RTU_STATE_FAILURE;
        }
        return;
    }

    if (state == RTU_STATE_BROADCAST_GUARD) {
        /* Broadcast slaves deliberately send no response. Hold the bus idle
         * for the RTU inter-frame interval before allowing another request. */
        if (elapsed(now_ms, last_rx_ms, interframe_timeout_ms()))
            state = RTU_STATE_BROADCAST_SENT;
        return;
    }

    if (state != RTU_STATE_RX) return;

    if (response_length < sizeof(response_frame)) {
        received = gateway_rs485_uart_read_available(&response_frame[response_length],
                                                      sizeof(response_frame) - response_length);
        if (received != 0U) {
            if (!last_trace.first_rx_seen) {
                last_trace.first_rx_seen = true;
                last_trace.first_rx_ms = now_ms;
            }
            response_length += received;
            last_trace.response_length = (uint16_t)response_length;
            last_trace.last_rx_ms = now_ms;
            {
                const size_t preview_length = response_length <
                    MODBUS_RTU_TRACE_PREVIEW_LENGTH ? response_length :
                    MODBUS_RTU_TRACE_PREVIEW_LENGTH;
                memcpy(last_trace.response_preview, response_frame,
                       preview_length);
            }
            diagnostic_last_rx_length = (uint16_t)response_length;
            publish_diagnostics();
            last_rx_ms = now_ms;
            if (response_length == expected_response_length(response_frame,
                                                             response_length)) {
                if (accepted_response(response_frame, response_length)) {
                    diagnostic_success_count++;
                    diagnostic_last_result = RTU_DIAGNOSTIC_SUCCESS;
                    last_trace.result = (uint8_t)MODBUS_RTU_SUCCESS;
                    last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_SUCCESS;
                    state = RTU_STATE_SUCCESS;
                } else {
                    diagnostic_invalid_frame_count++;
                    diagnostic_last_result = RTU_DIAGNOSTIC_INVALID_FRAME;
                    last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
                    last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_INVALID_FRAME;
                    report_invalid_response(now_ms, 1U);
                    state = RTU_STATE_FAILURE;
                }
                publish_diagnostics();
                return;
            }
            {
                const size_t prefix_length =
                    find_valid_response_suffix(response_length);
                if (prefix_length != 0U) {
                    const size_t raw_length = response_length;
                    const size_t frame_length = raw_length - prefix_length;
                    report_response_resync(now_ms, raw_length, prefix_length,
                                           frame_length);
                    memmove(response_frame, &response_frame[prefix_length],
                            frame_length);
                    response_length = frame_length;
                    diagnostic_success_count++;
                    diagnostic_last_result = RTU_DIAGNOSTIC_SUCCESS;
                    last_trace.result = (uint8_t)MODBUS_RTU_SUCCESS;
                    last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_SUCCESS;
                    state = RTU_STATE_SUCCESS;
                    publish_diagnostics();
                    return;
                }
            }
        }
    }

    /* Keep the configured RTU quiet interval before finalizing a frame. */
    if (response_length != 0U && elapsed(now_ms, last_rx_ms,
                                         interframe_timeout_ms())) {
        if (accepted_response(response_frame, response_length)) {
            diagnostic_success_count++;
            diagnostic_last_result = RTU_DIAGNOSTIC_SUCCESS;
            last_trace.result = (uint8_t)MODBUS_RTU_SUCCESS;
            last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_SUCCESS;
            state = RTU_STATE_SUCCESS;
        } else {
            diagnostic_invalid_frame_count++;
            diagnostic_last_result = RTU_DIAGNOSTIC_INVALID_FRAME;
            last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
            last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_INVALID_FRAME;
            report_invalid_response(now_ms, 2U);
            state = RTU_STATE_FAILURE;
        }
        publish_diagnostics();
    } else if (elapsed(now_ms, last_trace.tx_completed_ms,
                       GATEWAY_RTU_RESPONSE_TIMEOUT_MS)) {
        diagnostic_empty_timeout_count++;
        diagnostic_last_result = RTU_DIAGNOSTIC_EMPTY_TIMEOUT;
        last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
        last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_EMPTY_TIMEOUT;
        publish_diagnostics();
        state = RTU_STATE_FAILURE;
    }
}
/* ---- End of legacy sequence -------------------------------------------- */
#else

/* Sequence per scheduler tick:
 *   1. record the service gap for an active transaction
 *   2. QUIET: drain stray bytes until one silent interval passes
 *   3. retire a finished safety transaction (masks, next unit)
 *   4. safety stop owns an idle bus before any TCP request
 *   5. service exactly one active state: TX, BROADCAST_GUARD or RX */

static void complete_success(void)
{
    diagnostic_success_count++;
    diagnostic_last_result = RTU_DIAGNOSTIC_SUCCESS;
    last_trace.result = (uint8_t)MODBUS_RTU_SUCCESS;
    last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_SUCCESS;
    state = RTU_STATE_SUCCESS;
    publish_diagnostics();
}

static void complete_failure(uint16_t diagnostic_result,
                             modbus_rtu_trace_reason_t reason)
{
    if (diagnostic_result == RTU_DIAGNOSTIC_INVALID_FRAME)
        diagnostic_invalid_frame_count++;
    else if (diagnostic_result == RTU_DIAGNOSTIC_EMPTY_TIMEOUT)
        diagnostic_empty_timeout_count++;
    diagnostic_last_result = diagnostic_result;
    last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
    last_trace.reason = (uint8_t)reason;
    state = RTU_STATE_FAILURE;
    publish_diagnostics();
}

static void complete_invalid_frame(uint32_t now_ms, uint32_t stage)
{
    report_invalid_response(now_ms, stage);
    complete_failure(RTU_DIAGNOSTIC_INVALID_FRAME,
                     MODBUS_RTU_TRACE_INVALID_FRAME);
}

static void trace_service_gap(uint32_t now_ms)
{
    if (tick_seen && (state == RTU_STATE_TX || state == RTU_STATE_RX)) {
        const uint32_t service_gap = now_ms - last_tick_ms;
        if (service_gap > last_trace.max_service_gap_ms)
            last_trace.max_service_gap_ms = service_gap;
    }
    last_tick_ms = now_ms;
    tick_seen = true;
}

static void service_quiet(uint32_t now_ms)
{
    uint8_t discarded[MODBUS_RTU_ADU_MAX_LENGTH];

    /* Drain late/stray slave bytes during the turnaround window. Any
     * received byte restarts the required silent interval, so a retry
     * cannot begin in the middle of a delayed response. */
    if (quiet_anchor_on_next_tick) {
        last_rx_ms = now_ms;
        quiet_anchor_on_next_tick = false;
    }
    if (gateway_rs485_uart_read_available(discarded, sizeof(discarded)) != 0U)
        last_rx_ms = now_ms;
    if (elapsed(now_ms, last_rx_ms, interframe_timeout_ms()))
        state = RTU_STATE_IDLE;
}

static void retire_safety_transaction(void)
{
    if (owner != RTU_OWNER_SAFETY) return;

    if (state == RTU_STATE_BROADCAST_SENT) {
        /* The broadcast gives every drive the earliest possible stop command,
         * but it cannot set an acknowledgement mask because slaves are silent.
         * Continue with Units 1..3 to verify/retry the command individually. */
        response_length = 0U;
        owner = RTU_OWNER_NONE;
        state = RTU_STATE_IDLE;
        safety_broadcast_pending = false;
        return;
    }

    if (state == RTU_STATE_SUCCESS || state == RTU_STATE_FAILURE) {
        const uint8_t bit =
            (uint8_t)(1U << (request_unit - GATEWAY_MKS_UNIT_ID_FIRST));
        if (state == RTU_STATE_SUCCESS) {
            safety_success_mask |= bit;
        } else {
            safety_failure_mask |= bit;
            quiet_anchor_on_next_tick = true;
        }
        response_length = 0U;
        owner = RTU_OWNER_NONE;
        state = RTU_STATE_QUIET;
        safety_next_unit++;
    }
}

/* Returns true when the safety sequence consumed this tick. */
static bool service_safety_sequence(uint32_t now_ms)
{
    if (!safety_requested || state != RTU_STATE_IDLE) return false;

    if (safety_broadcast_pending) {
        if (!start_request(MODBUS_RTU_BROADCAST_UNIT_ID,
                           mks_emergency_stop_pdu,
                           sizeof(mks_emergency_stop_pdu), now_ms,
                           RTU_OWNER_SAFETY))
            safety_broadcast_pending = false;
        return true;
    }
    if (safety_next_unit > GATEWAY_MKS_UNIT_ID_LAST) {
        safety_requested = false;
        return true;
    }
    if (!start_request(safety_next_unit, mks_emergency_stop_pdu,
                       sizeof(mks_emergency_stop_pdu), now_ms,
                       RTU_OWNER_SAFETY)) {
        safety_failure_mask |= (uint8_t)(1U <<
            (safety_next_unit - GATEWAY_MKS_UNIT_ID_FIRST));
        safety_next_unit++;
    }
    return true;
}

static void service_tx(uint32_t now_ms)
{
    gateway_rs485_uart_service_tx();
    if (gateway_rs485_uart_tx_complete()) {
        last_rx_ms = now_ms;
        last_trace.tx_completed_ms = now_ms;
        last_trace.tx_completed = true;
        state = (request_unit == MODBUS_RTU_BROADCAST_UNIT_ID) ?
                RTU_STATE_BROADCAST_GUARD : RTU_STATE_RX;
    } else if (elapsed(now_ms, transaction_started_ms, tx_timeout_ms())) {
        gateway_rs485_uart_abort();
        complete_failure(RTU_DIAGNOSTIC_TX_TIMEOUT, MODBUS_RTU_TRACE_TX_TIMEOUT);
    }
}

static void service_broadcast_guard(uint32_t now_ms)
{
    /* Broadcast slaves deliberately send no response. Hold the bus idle
     * for the RTU inter-frame interval before allowing another request. */
    if (elapsed(now_ms, last_rx_ms, interframe_timeout_ms()))
        state = RTU_STATE_BROADCAST_SENT;
}

static void record_rx_bytes(uint32_t now_ms, size_t received)
{
    const size_t preview_length = response_length + received <
        MODBUS_RTU_TRACE_PREVIEW_LENGTH ? response_length + received :
        MODBUS_RTU_TRACE_PREVIEW_LENGTH;

    if (!last_trace.first_rx_seen) {
        last_trace.first_rx_seen = true;
        last_trace.first_rx_ms = now_ms;
    }
    response_length += received;
    last_trace.response_length = (uint16_t)response_length;
    last_trace.last_rx_ms = now_ms;
    memcpy(last_trace.response_preview, response_frame, preview_length);
    diagnostic_last_rx_length = (uint16_t)response_length;
    publish_diagnostics();
    last_rx_ms = now_ms;
}

/* Finish early once the buffered bytes form a complete frame, either at the
 * expected length or after skipping a few leading noise bytes. Returns true
 * when the transaction reached a terminal state. */
static bool try_complete_frame(uint32_t now_ms)
{
    size_t prefix_length;

    if (response_length == expected_response_length(response_frame,
                                                     response_length)) {
        if (accepted_response(response_frame, response_length))
            complete_success();
        else
            complete_invalid_frame(now_ms, RTU_INVALID_STAGE_LENGTH_MATCH);
        return true;
    }

    prefix_length = find_valid_response_suffix(response_length);
    if (prefix_length == 0U) return false;
    {
        const size_t raw_length = response_length;
        const size_t frame_length = raw_length - prefix_length;
        report_response_resync(now_ms, raw_length, prefix_length,
                               frame_length);
        memmove(response_frame, &response_frame[prefix_length], frame_length);
        response_length = frame_length;
    }
    complete_success();
    return true;
}

static void service_rx(uint32_t now_ms)
{
    if (response_length < sizeof(response_frame)) {
        const size_t received = gateway_rs485_uart_read_available(
            &response_frame[response_length],
            sizeof(response_frame) - response_length);
        if (received != 0U) {
            record_rx_bytes(now_ms, received);
            if (try_complete_frame(now_ms)) return;
        }
    }

    /* Keep the configured RTU quiet interval before finalizing a frame. */
    if (response_length != 0U &&
        elapsed(now_ms, last_rx_ms, interframe_timeout_ms())) {
        if (accepted_response(response_frame, response_length))
            complete_success();
        else
            complete_invalid_frame(now_ms, RTU_INVALID_STAGE_QUIET_GAP);
    } else if (elapsed(now_ms, last_trace.tx_completed_ms,
                       GATEWAY_RTU_RESPONSE_TIMEOUT_MS)) {
        complete_failure(RTU_DIAGNOSTIC_EMPTY_TIMEOUT,
                         MODBUS_RTU_TRACE_EMPTY_TIMEOUT);
    }
}

void modbus_rtu_bridge_tick(uint32_t now_ms)
{
    trace_service_gap(now_ms);

    if (state == RTU_STATE_QUIET) {
        service_quiet(now_ms);
        return;
    }

    retire_safety_transaction();
    /* A retired safety unicast enters QUIET; nothing else runs this tick. */
    if (state == RTU_STATE_QUIET) return;

    if (service_safety_sequence(now_ms)) return;

    switch (state) {
    case RTU_STATE_TX:
        service_tx(now_ms);
        break;
    case RTU_STATE_BROADCAST_GUARD:
        service_broadcast_guard(now_ms);
        break;
    case RTU_STATE_RX:
        service_rx(now_ms);
        break;
    default:
        /* IDLE, SUCCESS, FAILURE and BROADCAST_SENT wait for the owner. */
        break;
    }
}
#endif /* GATEWAY_RTU_LEGACY_SEQUENCE */

modbus_rtu_result_t modbus_rtu_bridge_result(void)
{
    if (owner != RTU_OWNER_TCP)
        return state == RTU_STATE_QUIET ? MODBUS_RTU_PENDING : MODBUS_RTU_IDLE;
    if (state == RTU_STATE_SUCCESS) return MODBUS_RTU_SUCCESS;
    if (state == RTU_STATE_BROADCAST_SENT) return MODBUS_RTU_BROADCAST_SENT;
    if (state == RTU_STATE_FAILURE) return MODBUS_RTU_FAILURE;
    return state == RTU_STATE_IDLE ? MODBUS_RTU_IDLE : MODBUS_RTU_PENDING;
}

bool modbus_rtu_bridge_take_response(uint8_t *response, size_t response_capacity,
                                     size_t *response_len)
{
    if (owner != RTU_OWNER_TCP || state != RTU_STATE_SUCCESS || !response || !response_len ||
        response_capacity < response_length) return false;
    for (size_t i = 0U; i < response_length; ++i) response[i] = response_frame[i];
    *response_len = response_length;
    response_length = 0U;
    owner = RTU_OWNER_NONE;
    state = RTU_STATE_QUIET;
    return true;
}

bool modbus_rtu_bridge_get_last_trace(modbus_rtu_trace_t *trace)
{
    if (trace == NULL || last_trace.transaction_id == 0U) return false;
    *trace = last_trace;
    return true;
}

bool modbus_rtu_bridge_take_broadcast_sent(void)
{
    if (owner != RTU_OWNER_TCP || state != RTU_STATE_BROADCAST_SENT) return false;
    last_trace.result = (uint8_t)MODBUS_RTU_BROADCAST_SENT;
    last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_BROADCAST_SENT;
    response_length = 0U;
    owner = RTU_OWNER_NONE;
    state = RTU_STATE_IDLE;
    return true;
}

void modbus_rtu_bridge_cancel(void)
{
    /* TCP disconnect/cancellation must never cancel an already requested
     * safety stop. */
    if (owner == RTU_OWNER_SAFETY || safety_requested) return;
    if (state == RTU_STATE_TX || state == RTU_STATE_RX) {
        last_trace.result = (uint8_t)MODBUS_RTU_FAILURE;
        last_trace.reason = (uint8_t)MODBUS_RTU_TRACE_CANCELLED;
        gateway_rs485_uart_abort();
        quiet_anchor_on_next_tick = true;
        state = RTU_STATE_QUIET;
    } else if (state == RTU_STATE_BROADCAST_GUARD ||
               state == RTU_STATE_BROADCAST_SENT) {
        /* The transmitted broadcast may still be on the bus. Preserve a
         * full quiet interval when its TCP owner disconnects. */
        quiet_anchor_on_next_tick = true;
        state = RTU_STATE_QUIET;
    } else if (state == RTU_STATE_SUCCESS || state == RTU_STATE_FAILURE) {
        if (state == RTU_STATE_FAILURE) quiet_anchor_on_next_tick = true;
        state = RTU_STATE_QUIET;
    }
    response_length = 0U;
    owner = RTU_OWNER_NONE;
}

void modbus_rtu_bridge_request_mks_emergency_stop(void)
{
    /* Safety owns the UART from this point. Any normal request is aborted;
     * its TCP side is cancelled by modbus_tcp_server_enter_safe_state(). */
    gateway_rs485_uart_abort();
    response_length = 0U;
    owner = RTU_OWNER_NONE;
    /* An aborted request may have put bytes on the wire. Re-anchor the
     * mandatory RTU silent interval on the next scheduler tick before the
     * higher-priority safety broadcast can take the bus. */
    state = RTU_STATE_QUIET;
    quiet_anchor_on_next_tick = true;
    safety_success_mask = 0U;
    safety_failure_mask = 0U;
    safety_broadcast_pending = true;
    safety_next_unit = GATEWAY_MKS_UNIT_ID_FIRST;
    safety_requested = true;
}

bool modbus_rtu_bridge_safety_active(void)
{
    return safety_requested || owner == RTU_OWNER_SAFETY;
}

uint8_t modbus_rtu_bridge_safety_success_mask(void) { return safety_success_mask; }
uint8_t modbus_rtu_bridge_safety_failure_mask(void) { return safety_failure_mask; }
