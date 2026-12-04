/*
 * Multi-client W5500 Modbus TCP stream adapter.
 *
 * Each hardware socket owns an independent TCP reassembly buffer. A single
 * global Modbus/RTU bridge remains intentional because all routed requests
 * share one half-duplex RS-485 bus. Local RAM operations bypass that bridge.
 * Each client reserves one response slot before executing a request. Complete
 * ADUs are admitted round-robin, with a configurable budget per millisecond,
 * and the response remembers its owner
 * socket. Slow or disconnected clients therefore cannot corrupt another
 * client's stream or receive another client's Transaction ID.
 */
#include "modbus_tcp_server.h"
#include "w5500_manager.h"
#include "modbus_tcp_bridge.h"
#include "modbus_protocol.h"
#include "gateway_app.h"
#include "gateway_io_map.h"
#include "gateway_config.h"
#include "gateway_rtos.h"
#if defined(GATEWAY_USE_FREERTOS)
#include "FreeRTOS.h"
#include "task.h"
#include "cm55_datalog_producer.h"
#define DIRECT_STATE_LOCK() taskENTER_CRITICAL()
#define DIRECT_STATE_UNLOCK() taskEXIT_CRITICAL()
#else
#define DIRECT_STATE_LOCK() ((void)0)
#define DIRECT_STATE_UNLOCK() ((void)0)
#endif
#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#define MODBUS_TCP_HEARTBEAT_HR_ADDRESS (48U)
#define MODBUS_TCP_DIRECT_STOP_COMMAND (4U)
#define MODBUS_TCP_DIRECT_STOP_AXIS_MASK (0x0007U)
#define MODBUS_TCP_MKS_EMERGENCY_STOP_REGISTER (0x00F7U)

typedef struct {
    uint8_t rx[2U * MODBUS_TCP_ADU_MAX_LENGTH];
    size_t rx_length;
    uint32_t head_frame_complete_ms;
    bool head_frame_complete;
    uint8_t tx[MODBUS_TCP_ADU_MAX_LENGTH];
    size_t tx_length;
#if GATEWAY_W5500_DIAGNOSTICS
    w5500_tx_timing_t tx_timing;
    bool tx_timing_valid;
#endif
    bool was_established;
    uint32_t generation;
    bool transport_tx_is_direct_disarm_echo;
} tcp_client_t;

/* The telemetry socket has its own protocol; do not reserve Modbus buffers. */
_Static_assert(GATEWAY_W5500_MODBUS_SOCKET_COUNT > 0U &&
               GATEWAY_W5500_MODBUS_SOCKET_COUNT <= GATEWAY_W5500_SOCKET_COUNT,
               "Invalid Modbus socket allocation");
_Static_assert(GATEWAY_MODBUS_ADMISSIONS_PER_MS > 0U,
               "Modbus admission budget must be nonzero");
static tcp_client_t clients[GATEWAY_W5500_MODBUS_SOCKET_COUNT];
static uint8_t admission_cursor;
static uint8_t bridge_owner;
static bool bridge_has_owner;
static uint32_t bridge_owner_generation;
static uint32_t last_admission_ms;
static uint32_t admissions_this_ms;
static uint32_t stream_error_count;
static uint32_t stale_response_count;
static uint32_t safe_disconnect_count;
static bool direct_owner_active;
static uint8_t direct_owner_socket;
static uint32_t direct_owner_generation;
static uint32_t direct_admitted_count;
static uint32_t direct_denied_count;
static modbus_tcp_admission_denial_reason_t direct_last_denial_reason;
static uint8_t direct_last_denied_socket;
static uint32_t direct_last_denied_generation;
static uint8_t direct_last_denied_function;
/* Tag ownership is separate from direct-control ownership and never renews
 * the PLC lease. Revision/session history survives socket and SAFE clears. */
static bool tag_owner_active;
static uint8_t tag_owner_socket;
static uint32_t tag_owner_generation;
static uint32_t tag_owner_session_id;
static uint32_t tag_last_session_id;
static bool tag_have_session_id;
static uint16_t tag_last_revision;
static bool tag_have_revision;
static uint16_t tag_last_payload[GATEWAY_TAG_WORDS];
static uint16_t tag_current_phase;
/* A disconnect from an armed session must not let a stale ordinary write
 * recover the old lease. A new exact KA or explicit KD can leave this state. */
static bool direct_rearm_required;
/* Only a clean KD from the exact owning socket/session may preserve its local
 * monitor stream through SAFE. The SAFE marker is never transferred to a new
 * generation or a different client. */
static bool direct_monitor_candidate;
static uint8_t direct_monitor_socket;
static uint32_t direct_monitor_generation;
static bool direct_monitor_safe;
static struct {
    const uint8_t *adu;
    size_t adu_length;
    uint8_t socket_index;
    uint32_t generation;
    bool valid;
} admission_context;
#if GATEWAY_W5500_DIAGNOSTICS
#define MODBUS_TCP_DIAG_GAP_WARN_MS (150U)
#define MODBUS_TCP_DIAG_SUMMARY_MS (1000U)
#define MODBUS_TCP_ADMIT_WARN_MS (20U)
static uint32_t diag_window_start_ms;
static uint32_t diag_window_requests;
static uint32_t diag_window_max_gap_ms;
static uint32_t diag_last_request_ms;
static uint8_t diag_last_socket;
static uint8_t diag_last_unit;
static uint8_t diag_last_function;
static uint16_t diag_last_transaction;
static uint8_t diag_local_tx_socket;
static uint8_t diag_local_tx_function;
static uint16_t diag_local_tx_transaction;
static bool diag_have_local_tx;
static bool diag_window_started;
static bool diag_have_last_request;

static void diagnostics_tick(uint32_t now_ms)
{
    uint32_t last_request_age_ms = UINT32_MAX;
    if (!diag_window_started) {
        diag_window_start_ms = now_ms;
        diag_window_started = true;
        return;
    }
    if ((now_ms - diag_window_start_ms) < MODBUS_TCP_DIAG_SUMMARY_MS) return;
    if (diag_have_last_request)
        last_request_age_ms = now_ms - diag_last_request_ms;
    {
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.event = GATEWAY_DIAG_EVENT_MODBUS_SUMMARY;
        record.observed_ms = now_ms;
        record.detail_a = diag_window_requests;
        record.detail_b = diag_window_max_gap_ms;
        record.detail_c = last_request_age_ms;
        record.detail_d = stream_error_count;
        record.detail_e = stale_response_count;
        record.detail_f = safe_disconnect_count;
        record.detail_g = gateway_rtos_timing_diagnostic_dropped();
        record.detail_socket = diag_last_socket;
        record.detail_unit = diag_last_unit;
        record.detail_function = diag_last_function;
        record.detail_tid = diag_last_transaction;
        record.detail_local_tx_valid = diag_have_local_tx ? 1U : 0U;
        record.detail_local_socket = diag_local_tx_socket;
        record.detail_local_function = diag_local_tx_function;
        record.detail_local_tid = diag_local_tx_transaction;
        record.detail_clients = w5500_manager_modbus_client_count();
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    }
    diag_have_local_tx = false;
    diag_window_start_ms = now_ms;
    diag_window_requests = 0U;
    diag_window_max_gap_ms = 0U;
}

static void diagnostics_note_request(uint8_t socket_index, uint8_t unit,
                                    uint8_t function, uint16_t transaction,
                                    uint32_t now_ms)
{
    uint32_t gap_ms = 0U;
    if (diag_have_last_request) {
        gap_ms = now_ms - diag_last_request_ms;
        if (gap_ms > diag_window_max_gap_ms)
            diag_window_max_gap_ms = gap_ms;
        if (gap_ms >= MODBUS_TCP_DIAG_GAP_WARN_MS) {
            gateway_timing_diagnostic_t record;
            memset(&record, 0, sizeof(record));
            record.event = GATEWAY_DIAG_EVENT_MODBUS_RX_GAP;
            record.observed_ms = now_ms;
            record.transaction_id = transaction;
            record.detail_a = gap_ms;
            record.detail_socket = socket_index;
            record.detail_unit = unit;
            record.detail_function = function;
            record.detail_previous_function = diag_last_function;
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);
        }
    }
    diag_last_request_ms = now_ms;
    diag_last_socket = socket_index;
    diag_last_unit = unit;
    diag_last_function = function;
    diag_last_transaction = transaction;
    diag_have_last_request = true;
    diag_window_requests++;
}
#endif

static void discard_first_frame(tcp_client_t *client, size_t frame_length)
{
    client->rx_length -= frame_length;
    memmove(client->rx, &client->rx[frame_length], client->rx_length);
    client->head_frame_complete = false;
}

static void direct_owner_clear_for_socket(uint8_t socket_index)
{
    DIRECT_STATE_LOCK();
    if (direct_owner_active && direct_owner_socket == socket_index) {
        direct_owner_active = false;
        direct_rearm_required = true;
    }
    DIRECT_STATE_UNLOCK();
}

static void tag_owner_clear_for_socket(uint8_t socket_index,
                                       uint32_t generation)
{
    bool clear_image = false;
    DIRECT_STATE_LOCK();
    if (tag_owner_active && tag_owner_socket == socket_index &&
        tag_owner_generation == generation) {
        tag_owner_active = false;
        tag_owner_generation = 0U;
        tag_owner_session_id = 0U;
        tag_current_phase = GATEWAY_TAG_PHASE_CLEAR;
        clear_image = true;
    }
    DIRECT_STATE_UNLOCK();
    if (clear_image) gateway_io_map_clear_tag_metadata();
}

static void tag_owner_clear_all(void)
{
    DIRECT_STATE_LOCK();
    tag_owner_active = false;
    tag_owner_socket = 0U;
    tag_owner_generation = 0U;
    tag_owner_session_id = 0U;
    tag_current_phase = GATEWAY_TAG_PHASE_CLEAR;
    DIRECT_STATE_UNLOCK();
    gateway_io_map_clear_tag_metadata();
}

static void direct_monitor_clear(void)
{
    direct_monitor_candidate = false;
    direct_monitor_socket = 0U;
    direct_monitor_generation = 0U;
    direct_monitor_safe = false;
}

static void direct_monitor_clear_for_socket(uint8_t socket_index)
{
    if (direct_monitor_candidate && direct_monitor_socket == socket_index)
        direct_monitor_clear();
}

static void direct_monitor_mark(uint8_t socket_index, uint32_t generation,
                                bool safe)
{
    direct_monitor_candidate = true;
    direct_monitor_socket = socket_index;
    direct_monitor_generation = generation;
    direct_monitor_safe = safe;
}

static bool direct_monitor_matches(uint8_t socket_index, uint32_t generation)
{
    return direct_monitor_candidate && direct_monitor_socket == socket_index &&
           direct_monitor_generation == generation;
}

static bool direct_monitor_safe_matches(uint8_t socket_index,
                                        uint32_t generation)
{
    return direct_monitor_safe &&
           direct_monitor_matches(socket_index, generation);
}

static bool direct_owner_matches(uint8_t socket_index, uint32_t generation)
{
    return direct_owner_active && direct_owner_socket == socket_index &&
           direct_owner_generation == generation;
}

static bool request_is_direct_command(uint16_t token)
{
    return admission_context.valid && admission_context.adu != NULL &&
           admission_context.adu_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           admission_context.adu[6] == GATEWAY_IO_UNIT_ID &&
           admission_context.adu[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&admission_context.adu[8]) ==
               MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS &&
           modbus_get_be16(&admission_context.adu[10]) == token;
}

static bool request_is_direct_arm(void)
{
    return request_is_direct_command(MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
}

static bool request_is_direct_disarm(void)
{
    return request_is_direct_command(MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
}

static bool request_is_di_stop_ack(void)
{
    return request_is_direct_command(MODBUS_TCP_DI_STOP_ACK_TOKEN);
}

/* HR95 is a command mailbox, not a generic parameter. Reserve its writes so
 * only the exact FC06 KA/KD/KR tokens below can reach the local map. */
static bool request_writes_direct_command_register(void)
{
    const uint8_t *adu = admission_context.adu;
    uint16_t start;
    uint16_t count;

    if (!admission_context.valid || adu == NULL ||
        adu[6] != GATEWAY_IO_UNIT_ID)
        return false;

    if (adu[7] == MODBUS_FC_WRITE_SINGLE_REGISTER)
        return admission_context.adu_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
               modbus_get_be16(&adu[8]) ==
                   MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS;

    if (adu[7] != MODBUS_FC_WRITE_MULTIPLE_REGISTERS ||
        admission_context.adu_length < MODBUS_TCP_MBAP_LENGTH + 6U)
        return false;

    start = modbus_get_be16(&adu[8]);
    count = modbus_get_be16(&adu[10]);
    return count != 0U && start <= MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS &&
           (uint32_t)start + count > MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS;
}

static bool request_is_tag_metadata_write(void)
{
    const uint8_t *adu = admission_context.adu;
    const uint8_t *pdu;
    if (!admission_context.valid || adu == NULL ||
        admission_context.adu_length != MODBUS_TCP_MBAP_LENGTH + 6U +
                                                2U * GATEWAY_TAG_WORDS ||
        adu[6] != GATEWAY_IO_UNIT_ID ||
        adu[7] != MODBUS_FC_WRITE_MULTIPLE_REGISTERS)
        return false;
    pdu = &adu[MODBUS_TCP_MBAP_LENGTH];
    return modbus_get_be16(&pdu[1]) == GATEWAY_TAG_BASE_HR &&
           modbus_get_be16(&pdu[3]) == GATEWAY_TAG_WORDS &&
           pdu[5] == (uint8_t)(2U * GATEWAY_TAG_WORDS);
}

static bool read_tag_request_words(uint16_t words[GATEWAY_TAG_WORDS])
{
    const uint8_t *pdu;
    if (words == NULL || !request_is_tag_metadata_write()) return false;
    pdu = &admission_context.adu[MODBUS_TCP_MBAP_LENGTH];
    for (uint16_t i = 0U; i < GATEWAY_TAG_WORDS; ++i)
        words[i] = modbus_get_be16(&pdu[6U + 2U * i]);
    return true;
}

static bool tag_revision_is_newer(uint16_t revision, uint16_t previous)
{
    const uint16_t delta = (uint16_t)(revision - previous);
    return delta != 0U && delta < 0x8000U;
}

static uint32_t tag_words_u32(const uint16_t words[GATEWAY_TAG_WORDS],
                              uint16_t high_word)
{
    return ((uint32_t)words[high_word] << 16U) | words[high_word + 1U];
}

/* Called only after map validation, while the map mutex serializes the FC16
 * commit. It only updates this separate owner state; it never notes PLC
 * activity, changes the direct-control lease, or reserves RTU transport. */
static bool admit_tag_metadata_write(void)
{
    uint16_t words[GATEWAY_TAG_WORDS];
    uint32_t request_session_id;
    uint16_t request_revision;
    uint16_t request_phase;
    bool same_revision;
    bool exact_duplicate;
    bool newer_revision;
    bool admitted = false;

    if (!read_tag_request_words(words)) return false;
    request_session_id = tag_words_u32(words, 2U);
    request_revision = words[1U];
    request_phase = words[6U];

    DIRECT_STATE_LOCK();
    same_revision = tag_have_revision &&
                    request_revision == tag_last_revision;
    exact_duplicate = same_revision &&
        memcmp(words, tag_last_payload, sizeof(tag_last_payload)) == 0;
    newer_revision = !tag_have_revision ||
        tag_revision_is_newer(request_revision, tag_last_revision);

    if (tag_owner_active) {
        const bool same_owner =
            tag_owner_socket == admission_context.socket_index &&
            tag_owner_generation == admission_context.generation;
        if (same_owner && exact_duplicate) {
            admitted = true;
        } else if (same_owner && newer_revision &&
                   request_phase == GATEWAY_TAG_PHASE_CLEAR) {
            memcpy(tag_last_payload, words, sizeof(tag_last_payload));
            tag_last_revision = request_revision;
            tag_have_revision = true;
            tag_current_phase = GATEWAY_TAG_PHASE_CLEAR;
            tag_owner_session_id = 0U;
            admitted = true;
        } else if (same_owner && newer_revision &&
                   tag_current_phase == GATEWAY_TAG_PHASE_CLEAR &&
                   request_phase == GATEWAY_TAG_PHASE_PICKING &&
                   (!tag_have_session_id ||
                    request_session_id != tag_last_session_id)) {
            tag_owner_session_id = request_session_id;
            tag_last_session_id = request_session_id;
            tag_have_session_id = true;
            tag_current_phase = request_phase;
            tag_last_revision = request_revision;
            tag_have_revision = true;
            memcpy(tag_last_payload, words, sizeof(tag_last_payload));
            admitted = true;
        } else if (same_owner && newer_revision &&
                   request_phase != GATEWAY_TAG_PHASE_CLEAR &&
                   request_session_id == tag_owner_session_id) {
            tag_current_phase = request_phase;
            tag_last_session_id = request_session_id;
            tag_have_session_id = true;
            tag_last_revision = request_revision;
            tag_have_revision = true;
            memcpy(tag_last_payload, words, sizeof(tag_last_payload));
            admitted = true;
        }
    } else if (request_phase == GATEWAY_TAG_PHASE_CLEAR) {
        if (!tag_have_revision || exact_duplicate || newer_revision) {
            tag_current_phase = GATEWAY_TAG_PHASE_CLEAR;
            tag_last_revision = request_revision;
            tag_have_revision = true;
            memcpy(tag_last_payload, words, sizeof(tag_last_payload));
            admitted = true;
        }
    } else if (request_phase == GATEWAY_TAG_PHASE_PICKING &&
               newer_revision &&
               (!tag_have_session_id ||
                request_session_id != tag_last_session_id)) {
        tag_owner_active = true;
        tag_owner_socket = admission_context.socket_index;
        tag_owner_generation = admission_context.generation;
        tag_owner_session_id = request_session_id;
        tag_last_session_id = request_session_id;
        tag_have_session_id = true;
        tag_current_phase = request_phase;
        tag_last_revision = request_revision;
        tag_have_revision = true;
        memcpy(tag_last_payload, words, sizeof(tag_last_payload));
        admitted = true;
    }
    DIRECT_STATE_UNLOCK();
    return admitted;
}

static bool direct_command_adu_matches(const uint8_t *adu, size_t length,
                                       uint16_t token)
{
    return adu != NULL && length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           modbus_get_be16(&adu[2]) == MODBUS_TCP_PROTOCOL_ID &&
           modbus_get_be16(&adu[4]) == 6U &&
           adu[6] == GATEWAY_IO_UNIT_ID &&
           adu[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&adu[8]) ==
               MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS &&
           modbus_get_be16(&adu[10]) == token;
}

static bool safe_monitor_adu_allowed(const uint8_t *adu, size_t length)
{
    uint16_t start;
    uint16_t count;
    uint16_t limit;

    if (adu == NULL || length < MODBUS_TCP_MBAP_LENGTH + 5U ||
        length > MODBUS_TCP_ADU_MAX_LENGTH ||
        modbus_get_be16(&adu[2]) != MODBUS_TCP_PROTOCOL_ID ||
        (size_t)modbus_get_be16(&adu[4]) + 6U != length ||
        adu[6] != GATEWAY_IO_UNIT_ID)
        return false;

    if (adu[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
        length == MODBUS_TCP_MBAP_LENGTH + 5U &&
        modbus_get_be16(&adu[8]) == MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS &&
        modbus_get_be16(&adu[10]) ==
            MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN)
        return true;

    if ((adu[7] != MODBUS_FC_READ_HOLDING_REGISTERS &&
         adu[7] != MODBUS_FC_READ_INPUT_REGISTERS) ||
        length != MODBUS_TCP_MBAP_LENGTH + 5U)
        return false;

    start = modbus_get_be16(&adu[8]);
    count = modbus_get_be16(&adu[10]);
    limit = adu[7] == MODBUS_FC_READ_HOLDING_REGISTERS ?
            GATEWAY_IO_HOLDING_COUNT : GATEWAY_IO_INPUT_COUNT;
    return count != 0U && count <= 125U &&
           (uint32_t)start + count <= limit;
}

static bool safe_monitor_adu_or_recovery_allowed(const uint8_t *adu,
                                                 size_t length)
{
    return safe_monitor_adu_allowed(adu, length) ||
           direct_command_adu_matches(
               adu, length, MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN) ||
           direct_command_adu_matches(
               adu, length, MODBUS_TCP_DI_STOP_ACK_TOKEN);
}

static bool safe_monitor_rx_is_clean(const tcp_client_t *client,
                                    bool allow_partial,
                                    bool allow_recovery_command)
{
    size_t offset = 0U;

    while (offset < client->rx_length) {
        size_t frame_length;
        const size_t remaining = client->rx_length - offset;
        const uint8_t *frame = &client->rx[offset];

        if (remaining < 4U) return allow_partial;
        if (modbus_get_be16(&frame[2]) != MODBUS_TCP_PROTOCOL_ID)
            return false;
        if (remaining < 6U) return allow_partial;
        frame_length = (size_t)modbus_get_be16(&frame[4]) + 6U;
        if (frame_length < MODBUS_TCP_MBAP_LENGTH + 2U ||
            frame_length > MODBUS_TCP_ADU_MAX_LENGTH ||
            (remaining >= frame_length &&
             !(allow_recovery_command ?
                   safe_monitor_adu_or_recovery_allowed(frame, frame_length) :
                   safe_monitor_adu_allowed(frame, frame_length))))
            return false;
        if (remaining < frame_length) return allow_partial;
        offset += frame_length;
    }
    return true;
}

static bool is_exact_direct_disarm_response(const tcp_client_t *client)
{
    return client->tx_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           modbus_get_be16(&client->tx[2]) == MODBUS_TCP_PROTOCOL_ID &&
           modbus_get_be16(&client->tx[4]) == 6U &&
           client->tx[6] == GATEWAY_IO_UNIT_ID &&
           client->tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&client->tx[8]) ==
               MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS &&
           modbus_get_be16(&client->tx[10]) ==
               MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN;
}

static bool request_is_unit100_stop(void)
{
    const uint8_t *pdu;
    uint16_t count;
    uint16_t sequence;
    uint16_t axis_mask;
    if (!admission_context.valid || admission_context.adu == NULL ||
        admission_context.adu_length < MODBUS_TCP_MBAP_LENGTH + 6U ||
        admission_context.adu[6] != GATEWAY_IO_UNIT_ID ||
        admission_context.adu[7] != MODBUS_FC_WRITE_MULTIPLE_REGISTERS)
        return false;
    pdu = &admission_context.adu[7];
    if (admission_context.adu_length != MODBUS_TCP_MBAP_LENGTH + 6U +
            (size_t)pdu[5] ||
        modbus_get_be16(&pdu[1]) != GATEWAY_MOTION_COMMAND_BASE_HR)
        return false;
    count = modbus_get_be16(&pdu[3]);
    if ((count != 13U && count != GATEWAY_MOTION_COMMAND_WORDS) ||
        pdu[5] != (uint8_t)(count * 2U))
        return false;
    sequence = modbus_get_be16(&pdu[6]);
    if (sequence == 0U ||
        modbus_get_be16(&pdu[8]) != MODBUS_TCP_DIRECT_STOP_COMMAND)
        return false;
    axis_mask = modbus_get_be16(&pdu[6U + 2U * 12U]);
    return axis_mask != 0U &&
           (axis_mask & (uint16_t)~MODBUS_TCP_DIRECT_STOP_AXIS_MASK) == 0U;
}

static bool request_is_mks_emergency_stop(void)
{
    return admission_context.valid && admission_context.adu != NULL &&
           admission_context.adu_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           admission_context.adu[6] == MODBUS_RTU_BROADCAST_UNIT_ID &&
           admission_context.adu[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&admission_context.adu[8]) ==
               MODBUS_TCP_MKS_EMERGENCY_STOP_REGISTER &&
           modbus_get_be16(&admission_context.adu[10]) == 1U;
}

static bool request_is_safety_stop(void)
{
    return request_is_unit100_stop() || request_is_mks_emergency_stop();
}

/* This callback is reached only after the local map or RTU bridge validates a
 * write. Keep the socket/session decision and watchdog admission in one short
 * critical section so SAFE cannot race an accepted owner renewal. */
static bool admit_control_write(void)
{
    bool admitted = false;
    bool safety_stop;
    if (request_is_tag_metadata_write())
        return admit_tag_metadata_write();
    DIRECT_STATE_LOCK();
    safety_stop = request_is_safety_stop();
    if (request_is_di_stop_ack()) {
        /* KR acknowledges only the latched DI stop. It cannot renew a lease,
         * clear SAFE, or run while a Direct client owns the command path. */
        admitted = !direct_owner_active &&
                   gateway_app_try_acknowledge_di_stop();
        if (admitted && direct_rearm_required)
            direct_rearm_required = false;
    } else if (request_writes_direct_command_register() &&
               !request_is_direct_arm() &&
               !request_is_direct_disarm()) {
        /* KA, KD and KR are the only valid HR95 FC06 values. FC16 spans that
         * include HR95 are generic writes and are never command aliases. */
        admitted = false;
    } else if (safety_stop) {
        /* Exact STOP requests bypass lease admission without refreshing the
         * watchdog. The RTU broadcast path keeps its own safety-active gate. */
        admitted = true;
    } else if (direct_owner_active) {
        if (request_is_direct_disarm() &&
            direct_owner_matches(admission_context.socket_index,
                                 admission_context.generation)) {
            direct_owner_active = false;
            direct_rearm_required = false;
            direct_monitor_mark(admission_context.socket_index,
                                admission_context.generation, false);
            admitted = true;
        } else if (direct_owner_matches(admission_context.socket_index,
                                        admission_context.generation)) {
            /* The armed socket may refresh only a live lease. This gate cannot
             * clear SAFE or revive an expired owner. */
            admitted = gateway_app_try_note_live_plc_activity();
        }
    } else if (direct_rearm_required && request_is_direct_arm() &&
               gateway_app_safe_transition_is_applied()) {
        /* KA is the only explicit recovery once a disconnected direct session
         * left a stale lease behind. Do not let a second session take over a
         * still-live orphan; wait until SAFE is installed, then require the
         * explicit legacy admission before binding the new session. */
        if (admission_context.valid && gateway_app_try_arm_direct()) {
            direct_owner_active = true;
            direct_owner_socket = admission_context.socket_index;
            direct_owner_generation = admission_context.generation;
            direct_rearm_required = true;
            admitted = true;
        }
    } else if (direct_rearm_required && request_is_direct_disarm() &&
               gateway_app_safe_transition_is_applied()) {
        /* After an armed session is lost and SAFE is fully installed, an
         * explicit unowned KD releases direct mode without reviving SAFE. */
        direct_rearm_required = false;
        direct_monitor_mark(admission_context.socket_index,
                            admission_context.generation, true);
        admitted = true;
    } else if (direct_rearm_required) {
        /* Until explicit KA/KD at the completed-SAFE boundary, no ordinary
         * write can renew or take over the orphaned direct lease. */
        admitted = false;
    } else if (request_is_direct_arm()) {
        /* First opt-in, with no previous orphaned owner: preserve the normal
         * legacy admission/recovery contract for this explicit arm. */
        if (admission_context.valid && gateway_app_try_arm_direct()) {
            direct_owner_active = true;
            direct_owner_socket = admission_context.socket_index;
            direct_owner_generation = admission_context.generation;
            direct_rearm_required = true;
            admitted = true;
        }
    } else if (request_is_direct_disarm()) {
        /* An unowned KD is an idempotent no-op. Keep the legacy UI able to
         * send it while disarmed, but never treat it as watchdog activity or
         * use it to clear an already-latched SAFE state. */
        admitted = true;
    } else {
        /* Preserve ordinary legacy behavior when direct mode was never armed
         * or was explicitly released with KD. */
        admitted = gateway_app_try_note_plc_activity();
    }
    if (admitted && !request_is_direct_disarm() &&
        !request_is_di_stop_ack())
        direct_monitor_clear();
    if (admitted) {
        direct_admitted_count++;
    } else {
        direct_denied_count++;
        if (direct_owner_active &&
            !direct_owner_matches(admission_context.socket_index,
                                  admission_context.generation)) {
            direct_last_denial_reason =
                MODBUS_TCP_ADMISSION_DENIAL_OWNER_OTHER;
        } else if (!direct_owner_active && direct_rearm_required) {
            direct_last_denial_reason =
                MODBUS_TCP_ADMISSION_DENIAL_RECOVERY_REQUIRED;
        } else {
            direct_last_denial_reason =
                MODBUS_TCP_ADMISSION_DENIAL_LEASE_OR_SAFE;
        }
        direct_last_denied_socket = admission_context.socket_index;
        direct_last_denied_generation = admission_context.generation;
        direct_last_denied_function =
            admission_context.valid && admission_context.adu != NULL &&
            admission_context.adu_length > 7U ? admission_context.adu[7] : 0U;
    }
    DIRECT_STATE_UNLOCK();
    return admitted;
}

static bool reserve_opaque_control_tx(void)
{
    bool allowed;
    DIRECT_STATE_LOCK();
    allowed = direct_owner_active ?
              direct_owner_matches(admission_context.socket_index,
                                   admission_context.generation) :
              !direct_rearm_required;
    if (allowed) allowed = gateway_app_try_reserve_opaque_plc_tx();
    DIRECT_STATE_UNLOCK();
    return allowed;
}

static bool is_full_input_map_read(const tcp_client_t *client,
                                   size_t frame_length)
{
    return frame_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           client->rx[6] == GATEWAY_IO_UNIT_ID &&
           client->rx[7] == MODBUS_FC_READ_INPUT_REGISTERS &&
           modbus_get_be16(&client->rx[8]) == 0U &&
           modbus_get_be16(&client->rx[10]) == GATEWAY_IO_INPUT_COUNT;
}

static bool is_successful_full_input_map_response(const tcp_client_t *client)
{
    return client->tx_length == MODBUS_TCP_MBAP_LENGTH + 2U +
                                     2U * GATEWAY_IO_INPUT_COUNT &&
           client->tx[7] == MODBUS_FC_READ_INPUT_REGISTERS &&
           client->tx[8] == (uint8_t)(2U * GATEWAY_IO_INPUT_COUNT);
}

static bool client_head_is_safety_stop(uint8_t socket_index,
                                       size_t frame_length)
{
    tcp_client_t *client = &clients[socket_index];
    bool is_stop;
    admission_context.adu = client->rx;
    admission_context.adu_length = frame_length;
    admission_context.socket_index = socket_index;
    admission_context.generation = client->generation;
    admission_context.valid = true;
    is_stop = request_is_safety_stop();
    admission_context.adu = NULL;
    admission_context.adu_length = 0U;
    admission_context.valid = false;
    return is_stop;
}

static void cancel_owner_if(uint8_t socket_index)
{
    if (!bridge_has_owner || bridge_owner != socket_index) return;
    modbus_tcp_bridge_cancel();
    bridge_has_owner = false;
}

static void reset_client(uint8_t socket_index, bool close_socket)
{
    tcp_client_t *client = &clients[socket_index];
    const uint32_t generation = client->generation;
    client->rx_length = 0U;
    client->head_frame_complete = false;
    client->tx_length = 0U;
#if GATEWAY_W5500_DIAGNOSTICS
    client->tx_timing_valid = false;
#endif
    client->was_established = false;
    client->generation = 0U;
    client->transport_tx_is_direct_disarm_echo = false;
    cancel_owner_if(socket_index);
    direct_owner_clear_for_socket(socket_index);
    tag_owner_clear_for_socket(socket_index, generation);
    direct_monitor_clear_for_socket(socket_index);
    if (close_socket) w5500_manager_socket_close(socket_index);
}

static void collect_bridge_response(void)
{
    tcp_client_t *client;

    if (!bridge_has_owner) return;
    if (w5500_manager_socket_generation(bridge_owner) !=
        bridge_owner_generation) {
        /* The hardware socket index has been reused by another TCP peer. A
         * response from the previous peer must never cross that boundary. */
        stale_response_count++;
        modbus_tcp_bridge_cancel();
        bridge_has_owner = false;
        return;
    }
    if (!w5500_manager_socket_established_at(bridge_owner)) {
        modbus_tcp_bridge_cancel();
        bridge_has_owner = false;
        return;
    }
    /* Reserve is guaranteed at admission. Release the RTU bridge even if this
     * peer's TCP window is closed; other peers must not wait for its TX. */
    client = &clients[bridge_owner];
    if (client->tx_length != 0U) return;
    if (!modbus_tcp_bridge_take_response(client->tx, sizeof(client->tx),
                                         &client->tx_length)) return;
    bridge_has_owner = false;
}

static void send_client_response(uint8_t index, uint32_t now_ms)
{
    tcp_client_t *client = &clients[index];
    bool disarm_echo;
#if !GATEWAY_W5500_DIAGNOSTICS
    (void)now_ms;
#endif
#if GATEWAY_W5500_DIAGNOSTICS
    bool local_tx_metadata = false;
    uint16_t local_tx_transaction = 0U;
    uint8_t local_tx_function = 0U;
#endif
    if (direct_monitor_safe_matches(index, client->generation) &&
        !gateway_app_safe_transition_is_applied())
        return;
    if (client->tx_length == 0U || !w5500_manager_socket_write_ready(index)) return;
    disarm_echo = is_exact_direct_disarm_response(client);
#if GATEWAY_W5500_DIAGNOSTICS
    if (client->tx_length >= MODBUS_TCP_MBAP_LENGTH + 1U &&
        client->tx[6] == GATEWAY_IO_UNIT_ID &&
        ((client->tx[7] & 0x7FU) == MODBUS_FC_READ_HOLDING_REGISTERS ||
         (client->tx[7] & 0x7FU) == MODBUS_FC_READ_INPUT_REGISTERS ||
         (client->tx[7] & 0x7FU) == MODBUS_FC_WRITE_SINGLE_REGISTER)) {
        local_tx_metadata = true;
        local_tx_transaction = modbus_get_be16(client->tx);
        local_tx_function = (uint8_t)(client->tx[7] & 0x7FU);
    }
#endif
    if (!w5500_manager_socket_write_timed(
            index, client->tx, client->tx_length,
#if GATEWAY_W5500_DIAGNOSTICS
            client->tx_timing_valid ? &client->tx_timing : NULL
#else
            NULL
#endif
            )) {
#if GATEWAY_W5500_DIAGNOSTICS
        if (client->tx_timing_valid) {
            gateway_timing_diagnostic_t record;
            memset(&record, 0, sizeof(record));
            record.observed_ms = now_ms;
            record.transaction_id = modbus_get_be16(client->tx);
            record.event = GATEWAY_DIAG_EVENT_QUEUE_FAIL;
            record.socket_index = index;
            record.unit_id = client->tx[6];
            record.function_code = (uint8_t)(client->tx[7] & 0x7FU);
            record.frame_complete_to_dispatch_ms = -1;
            record.dispatch_to_ready_ms = -1;
            record.ready_to_stage_ms = -1;
            record.stage_to_commit_ms = -1;
            record.commit_to_cr_send_ms = -1;
            record.cr_send_to_observation_ms = -1;
            record.ready_to_observation_ms = -1;
            record.frame_complete_to_observation_ms = -1;
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);
        }
#endif
        reset_client(index, true);
        return;
    }
#if GATEWAY_W5500_DIAGNOSTICS
    if (local_tx_metadata) {
        diag_have_local_tx = true;
        diag_local_tx_socket = index;
        diag_local_tx_transaction = local_tx_transaction;
        diag_local_tx_function = local_tx_function;
    }
    client->tx_timing_valid = false;
#endif
    client->tx_length = 0U;
    client->transport_tx_is_direct_disarm_echo = disarm_echo;
}

static void service_client_input(uint8_t socket_index)
{
    tcp_client_t *client = &clients[socket_index];
    size_t incoming_length = 0U;
    size_t available;
    const bool established =
        w5500_manager_socket_established_at(socket_index);
    const uint32_t generation =
        w5500_manager_socket_generation(socket_index);

    if (!established) {
        if (client->was_established) reset_client(socket_index, false);
        return;
    }
    if (!client->was_established || client->generation != generation) {
        /* A close/re-LISTEN can complete between two server ticks. Generation
         * detection prevents bytes from two TCP streams being concatenated. */
        client->rx_length = 0U;
        client->head_frame_complete = false;
        client->tx_length = 0U;
        client->transport_tx_is_direct_disarm_echo = false;
#if GATEWAY_W5500_DIAGNOSTICS
        client->tx_timing_valid = false;
#endif
        cancel_owner_if(socket_index);
        direct_owner_clear_for_socket(socket_index);
        tag_owner_clear_for_socket(socket_index, client->generation);
        direct_monitor_clear_for_socket(socket_index);
        client->generation = generation;
    }
    client->was_established = true;
    available = sizeof(client->rx) - client->rx_length;
    /* Leave excess bytes in W5500 instead of consuming and discarding them.
     * Its RX buffer/window provides back-pressure while this client waits. */
    if (available == 0U) return;
    if (!w5500_manager_socket_read(socket_index, &client->rx[client->rx_length], available,
                                   &incoming_length)) {
        stream_error_count++;
        reset_client(socket_index, true);
        return;
    }
    if (incoming_length == 0U) return;
    if (incoming_length > available) {
        /* Once bytes are discarded from a TCP stream, MBAP framing cannot be
         * recovered reliably. Close only the offending socket and re-LISTEN. */
        stream_error_count++;
        reset_client(socket_index, true);
        return;
    }
    client->rx_length += incoming_length;
}

/* Drain every byte already present in the W5500 manager's RX cache before
 * deciding whether a released stream can cross SAFE. A full server buffer is
 * ambiguous because more cached bytes may remain, so it is never retained. */
static bool direct_monitor_drain_input(uint8_t socket_index,
                                      bool allow_partial)
{
    tcp_client_t *client = &clients[socket_index];

    for (;;) {
        size_t incoming_length = 0U;
        size_t available = sizeof(client->rx) - client->rx_length;
        if (available == 0U ||
            !w5500_manager_socket_read(socket_index,
                                       &client->rx[client->rx_length],
                                       available, &incoming_length))
            return false;
        if (incoming_length > available) return false;
        client->rx_length += incoming_length;
        if (incoming_length < available) break;
    }
    return safe_monitor_rx_is_clean(
        client, allow_partial,
        allow_partial && direct_monitor_safe_matches(
                             socket_index, client->generation) &&
            gateway_app_safe_transition_is_applied());
}

static void mark_head_frame_complete(tcp_client_t *client, uint32_t now_ms)
{
    size_t length;
    if (client->head_frame_complete || client->rx_length < 6U) return;
    length = (size_t)modbus_get_be16(&client->rx[4]) + 6U;
    if (length < 8U || length > MODBUS_TCP_ADU_MAX_LENGTH ||
        modbus_get_be16(&client->rx[2]) != MODBUS_TCP_PROTOCOL_ID ||
        client->rx_length < length)
        return;
    client->head_frame_complete_ms = now_ms;
    client->head_frame_complete = true;
}

static bool client_has_complete_frame(uint8_t socket_index, size_t *frame_length,
                                     uint32_t now_ms)
{
    tcp_client_t *client = &clients[socket_index];
    size_t length;
    if (client->rx_length < 6U) return false;
    length = (size_t)modbus_get_be16(&client->rx[4]) + 6U;
    if (length < 8U || length > MODBUS_TCP_ADU_MAX_LENGTH ||
        modbus_get_be16(&client->rx[2]) != MODBUS_TCP_PROTOCOL_ID) {
        /* Log malformed MBAP header for diagnosis of CODESYS framing issues */
        printf("[MODBUS-MALFORMED] sock=%u rx_len=%u TID=%04X PID=%04X LEN=%u "
               "calc_len=%u max=%u hdr=%02X%02X%02X%02X%02X%02X\r\n",
               socket_index, (unsigned)client->rx_length,
               modbus_get_be16(&client->rx[0]),
               modbus_get_be16(&client->rx[2]),
               modbus_get_be16(&client->rx[4]),
               (unsigned)length,
               (unsigned)MODBUS_TCP_ADU_MAX_LENGTH,
               client->rx[0], client->rx[1], client->rx[2],
               client->rx[3], client->rx[4], client->rx[5]);
        stream_error_count++;
        reset_client(socket_index, true);
        return false;
    }
    if (client->rx_length < length) return false;
    *frame_length = length;
    if (!client->head_frame_complete) {
        client->head_frame_complete_ms = now_ms;
        client->head_frame_complete = true;
    }
    return true;
}

static bool is_heartbeat_write(const tcp_client_t *client, size_t frame_length)
{
    return frame_length == MODBUS_TCP_MBAP_LENGTH + 5U &&
           client->rx[6] == GATEWAY_IO_UNIT_ID &&
           client->rx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER &&
           modbus_get_be16(&client->rx[8]) == MODBUS_TCP_HEARTBEAT_HR_ADDRESS;
}

#if GATEWAY_W5500_DIAGNOSTICS
static bool needs_local_tx_timing(const tcp_client_t *client)
{
    const uint8_t function = client->rx[7];
    return client->rx[6] == GATEWAY_IO_UNIT_ID &&
           (function == MODBUS_FC_READ_HOLDING_REGISTERS ||
            function == MODBUS_FC_READ_INPUT_REGISTERS ||
            function == MODBUS_FC_WRITE_SINGLE_REGISTER);
}
#endif

static void admit_one_request(uint8_t socket_index, size_t frame_length,
                              uint32_t now_ms)
{
    tcp_client_t *client = &clients[socket_index];
    const uint8_t accepted_unit = client->rx[6];
#if GATEWAY_W5500_DIAGNOSTICS
    const uint32_t dispatch_ms = now_ms;
#endif

    bool accepted;
    if (direct_monitor_matches(socket_index, client->generation) &&
        !safe_monitor_adu_allowed(client->rx, frame_length) &&
        !(direct_monitor_safe_matches(socket_index, client->generation) &&
          gateway_app_safe_transition_is_applied() &&
          direct_command_adu_matches(
              client->rx, frame_length,
              MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN)) &&
        !(direct_monitor_safe_matches(socket_index, client->generation) &&
          gateway_app_safe_transition_is_applied() &&
          direct_command_adu_matches(
              client->rx, frame_length,
              MODBUS_TCP_DI_STOP_ACK_TOKEN))) {
        if (direct_monitor_safe) {
            stream_error_count++;
            reset_client(socket_index, true);
            return;
        }
        direct_monitor_clear_for_socket(socket_index);
    }
    if (direct_monitor_safe_matches(socket_index, client->generation) &&
        !gateway_app_safe_transition_is_applied())
        return;
    admission_context.adu = client->rx;
    admission_context.adu_length = frame_length;
    admission_context.socket_index = socket_index;
    admission_context.generation = client->generation;
    admission_context.valid = true;
    /* The caller reserves this client's response slot and preserves request
     * order on the same TCP stream. Other clients may execute local reads
     * while a remote device is waiting for its 50 ms RTU deadline. */
    if (accepted_unit == GATEWAY_IO_UNIT_ID) {
        accepted = modbus_tcp_bridge_process_local_with_admission(
            client->rx, frame_length, client->tx, sizeof(client->tx),
            &client->tx_length, admit_control_write);
        if (accepted && is_full_input_map_read(client, frame_length) &&
            is_successful_full_input_map_response(client)) {
            DIRECT_STATE_LOCK();
            if (direct_owner_matches(socket_index, client->generation))
                (void)gateway_app_try_note_live_plc_activity();
            DIRECT_STATE_UNLOCK();
        }
#if GATEWAY_W5500_DIAGNOSTICS
        if (accepted && client->tx_length != 0U &&
            needs_local_tx_timing(client)) {
            const uint32_t response_ready_ms = gateway_rtos_now_ms();
            client->tx_timing.frame_complete_ms =
                client->head_frame_complete
                    ? client->head_frame_complete_ms : dispatch_ms;
            client->tx_timing.dispatch_ms = dispatch_ms;
            /* Sample after local processing so a millisecond tick crossed
             * during the synchronous map operation is represented. */
            client->tx_timing.response_ready_ms = response_ready_ms;
            client->tx_timing_valid = true;
        }
#endif
    } else {
        accepted = modbus_tcp_bridge_start_with_admission(
            client->rx, frame_length, now_ms,
            admit_control_write,
            reserve_opaque_control_tx,
            gateway_app_release_opaque_plc_tx);
        if (accepted) {
            bridge_owner = socket_index;
            bridge_owner_generation = client->generation;
            bridge_has_owner = true;
        }
    }
    admission_context.adu = NULL;
    admission_context.adu_length = 0U;
    admission_context.valid = false;
    admissions_this_ms++;
    if (!accepted) {
        stream_error_count++;
        reset_client(socket_index, true);
        return;
    }
#if GATEWAY_W5500_DIAGNOSTICS
    diagnostics_note_request(socket_index, accepted_unit, client->rx[7],
                              modbus_get_be16(client->rx), now_ms);
    if (client->head_frame_complete &&
        (now_ms - client->head_frame_complete_ms) >=
            MODBUS_TCP_ADMIT_WARN_MS) {
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.observed_ms = now_ms;
        record.transaction_id = modbus_get_be16(client->rx);
        record.event = GATEWAY_DIAG_EVENT_MODBUS_ADMIT;
        record.socket_index = socket_index;
        record.unit_id = accepted_unit;
        record.function_code = client->rx[7];
        record.frame_complete_to_dispatch_ms =
            (int32_t)(now_ms - client->head_frame_complete_ms);
        record.dispatch_to_ready_ms = -1;
        record.ready_to_stage_ms = -1;
        record.stage_to_commit_ms = -1;
        record.commit_to_cr_send_ms = -1;
        record.cr_send_to_observation_ms = -1;
        record.ready_to_observation_ms = -1;
        record.frame_complete_to_observation_ms = -1;
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    }
#endif
    w5500_manager_note_modbus_activity(socket_index, now_ms);
    discard_first_frame(client, frame_length);

    (void)gateway_io_map_take_heartbeat_event();
    collect_bridge_response();
    send_client_response(socket_index, now_ms);
}

void modbus_tcp_server_init(void)
{
    memset(clients, 0, sizeof(clients));
    admission_cursor = 0U;
    bridge_owner = 0U;
    bridge_owner_generation = 0U;
    bridge_has_owner = false;
    last_admission_ms = UINT32_MAX;
    admissions_this_ms = 0U;
    stream_error_count = 0U;
    stale_response_count = 0U;
    safe_disconnect_count = 0U;
    direct_owner_active = false;
    direct_owner_socket = 0U;
    direct_owner_generation = 0U;
    DIRECT_STATE_LOCK();
    direct_admitted_count = 0U;
    direct_denied_count = 0U;
    direct_last_denial_reason = MODBUS_TCP_ADMISSION_DENIAL_NONE;
    direct_last_denied_socket = 0U;
    direct_last_denied_generation = 0U;
    direct_last_denied_function = 0U;
    tag_owner_active = false;
    tag_owner_socket = 0U;
    tag_owner_generation = 0U;
    tag_owner_session_id = 0U;
    tag_last_session_id = 0U;
    tag_have_session_id = false;
    tag_last_revision = 0U;
    tag_have_revision = false;
    memset(tag_last_payload, 0, sizeof(tag_last_payload));
    tag_current_phase = GATEWAY_TAG_PHASE_CLEAR;
    DIRECT_STATE_UNLOCK();
    direct_rearm_required = false;
    direct_monitor_clear();
    memset(&admission_context, 0, sizeof(admission_context));
#if GATEWAY_W5500_DIAGNOSTICS
    diag_window_start_ms = 0U;
    diag_window_requests = 0U;
    diag_window_max_gap_ms = 0U;
    diag_last_request_ms = 0U;
    diag_last_socket = 0U;
    diag_last_unit = 0U;
    diag_last_function = 0U;
    diag_last_transaction = 0U;
    diag_local_tx_socket = 0U;
    diag_local_tx_function = 0U;
    diag_local_tx_transaction = 0U;
    diag_have_local_tx = false;
    diag_window_started = false;
    diag_have_last_request = false;
#endif
    modbus_tcp_bridge_cancel();
}

void modbus_tcp_server_enter_safe_state(void)
{
    /* Retain exactly the clean, explicitly disarmed local monitor stream.
     * Every other TCP byte stream closes at SAFE so partial framing or queued
     * commands cannot cross the safety boundary. */
    DIRECT_STATE_LOCK();
    if (direct_owner_active) {
        direct_owner_active = false;
        direct_rearm_required = true;
    }
    DIRECT_STATE_UNLOCK();
    tag_owner_clear_all();
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        tcp_client_t *client = &clients[i];
        bool active = client->was_established ||
                      w5500_manager_socket_established_at(i);
        bool retain_monitor = false;

        if (active && direct_monitor_matches(i, client->generation)) {
            service_client_input(i);
            active = client->was_established ||
                     w5500_manager_socket_established_at(i);
            if (active && direct_monitor_matches(
                              i, w5500_manager_socket_generation(i)) &&
                direct_monitor_drain_input(i, false)) {
                const bool manager_tx_clean =
                    w5500_manager_socket_write_ready(i) ||
                    client->transport_tx_is_direct_disarm_echo;
                const bool staged_tx_clean = client->tx_length == 0U ||
                    is_exact_direct_disarm_response(client);
                retain_monitor = manager_tx_clean && staged_tx_clean;
            }
        }
        if (retain_monitor) {
            direct_monitor_safe = true;
            client->head_frame_complete = false;
            client->head_frame_complete_ms = 0U;
            continue;
        }
        direct_monitor_clear_for_socket(i);
#if GATEWAY_W5500_DIAGNOSTICS
        if (active) {
            gateway_timing_diagnostic_t record;
            memset(&record, 0, sizeof(record));
            record.event = GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE;
            record.socket_index = i;
            (void)gateway_rtos_timing_diagnostic_enqueue(&record);
        }
#endif
        reset_client(i, active);
        if (active) safe_disconnect_count++;
    }
#if GATEWAY_W5500_DIAGNOSTICS
    {
        gateway_timing_diagnostic_t record;
        memset(&record, 0, sizeof(record));
        record.event = GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT;
        record.detail_a = safe_disconnect_count;
        (void)gateway_rtos_timing_diagnostic_enqueue(&record);
    }
#endif
    bridge_has_owner = false;
    bridge_owner_generation = 0U;
    last_admission_ms = UINT32_MAX;
    admissions_this_ms = 0U;
    modbus_tcp_bridge_cancel();
}

bool modbus_tcp_server_control_pending(void)
{
    if (bridge_has_owner || modbus_tcp_bridge_busy()) return true;
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i)
        if (clients[i].rx_length != 0U || clients[i].tx_length != 0U) return true;
    return false;
}

uint32_t modbus_tcp_server_stream_error_count(void)
{
    return stream_error_count;
}

uint32_t modbus_tcp_server_stale_response_count(void)
{
    return stale_response_count;
}

uint32_t modbus_tcp_server_safe_disconnect_count(void)
{
    return safe_disconnect_count;
}

void modbus_tcp_server_get_admission_snapshot(
    modbus_tcp_admission_snapshot_t *snapshot)
{
    if (snapshot == NULL) return;
    DIRECT_STATE_LOCK();
    snapshot->admitted_count = direct_admitted_count;
    snapshot->denied_count = direct_denied_count;
    snapshot->last_denial_reason = direct_last_denial_reason;
    snapshot->last_denied_socket = direct_last_denied_socket;
    snapshot->last_denied_generation = direct_last_denied_generation;
    snapshot->last_denied_function = direct_last_denied_function;
    snapshot->direct_owner_active = direct_owner_active;
    snapshot->direct_owner_socket = direct_owner_socket;
    snapshot->direct_owner_generation = direct_owner_generation;
    snapshot->direct_rearm_required = direct_rearm_required;
    snapshot->safe_applied = gateway_app_safe_transition_is_applied();
    DIRECT_STATE_UNLOCK();
}

void modbus_tcp_server_tick(uint32_t now_ms)
{
    size_t frame_length;
#if GATEWAY_W5500_DIAGNOSTICS
    diagnostics_tick(now_ms);
#endif

    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        service_client_input(i);
        if (direct_monitor_safe_matches(i, clients[i].generation)) {
            if (!direct_monitor_drain_input(i, true)) {
                stream_error_count++;
                reset_client(i, true);
                continue;
            }
            if (!gateway_app_safe_transition_is_applied()) continue;
        }
        send_client_response(i, now_ms);
        /* Start age tracking at frame completion, even if the response slot
         * is still occupied by the preceding ADU. */
        mark_head_frame_complete(&clients[i], now_ms);
    }

    modbus_tcp_bridge_tick(now_ms);
    collect_bridge_response();
    if (last_admission_ms != now_ms) {
        last_admission_ms = now_ms;
        admissions_this_ms = 0U;
    }

    /* Validated safety STOP head frames get first choice of the same bounded
     * budget. They never skip earlier ADUs on their own TCP stream. */
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        if (admissions_this_ms >= GATEWAY_MODBUS_ADMISSIONS_PER_MS) break;
        if (!w5500_manager_socket_established_at(i)) continue;
        if (direct_monitor_safe_matches(i, clients[i].generation) &&
            !gateway_app_safe_transition_is_applied()) continue;
        if (clients[i].tx_length != 0U ||
            (bridge_has_owner && bridge_owner == i)) continue;
        if (!client_has_complete_frame(i, &frame_length, now_ms)) continue;
        if (client_head_is_safety_stop(i, frame_length)) {
            admit_one_request(i, frame_length, now_ms);
        }
    }

    if (admissions_this_ms >= GATEWAY_MODBUS_ADMISSIONS_PER_MS) return;

    /* Give exact Unit-100 FC06 HR48 heartbeat writes first choice of the same
     * remaining budget, preserving same-stream head order. */
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        if (admissions_this_ms >= GATEWAY_MODBUS_ADMISSIONS_PER_MS) break;
        if (!w5500_manager_socket_established_at(i)) continue;
        if (direct_monitor_safe_matches(i, clients[i].generation) &&
            !gateway_app_safe_transition_is_applied()) continue;
        if (clients[i].tx_length != 0U ||
            (bridge_has_owner && bridge_owner == i)) continue;
        if (!client_has_complete_frame(i, &frame_length, now_ms)) continue;
        if (is_heartbeat_write(&clients[i], frame_length)) {
            admit_one_request(i, frame_length, now_ms);
        }
    }

    if (admissions_this_ms >= GATEWAY_MODBUS_ADMISSIONS_PER_MS) return;

    for (uint8_t count = 0U; count < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++count) {
        const uint8_t index = admission_cursor;
        admission_cursor = (uint8_t)((admission_cursor + 1U) %
                                     GATEWAY_W5500_MODBUS_SOCKET_COUNT);
        if (!w5500_manager_socket_established_at(index)) continue;
        if (direct_monitor_safe_matches(index, clients[index].generation) &&
            !gateway_app_safe_transition_is_applied()) continue;
        if (clients[index].tx_length != 0U ||
            (bridge_has_owner && bridge_owner == index)) continue;
        if (!client_has_complete_frame(index, &frame_length, now_ms)) continue;
        if (clients[index].rx[6] != GATEWAY_IO_UNIT_ID &&
            (bridge_has_owner || modbus_tcp_bridge_busy())) continue;
        admit_one_request(index, frame_length, now_ms);
        return;
    }
}
