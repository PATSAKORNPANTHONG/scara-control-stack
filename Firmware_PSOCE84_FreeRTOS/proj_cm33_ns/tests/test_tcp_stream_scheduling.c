/* Host integration: real stream server + router + map + RTU state machine.
 * Only hardware/socket buffers and the application heartbeat are replaced. */
#ifdef TCP_STREAM_SCHEDULING_TEST
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "gateway_app.h"
#include "gateway_config.h"
#include "gateway_io_map.h"
#include "gateway_rs485_uart.h"
#include "modbus_protocol.h"
#include "modbus_rtu_bridge.h"
#include "modbus_tcp_bridge.h"
#include "modbus_tcp_server.h"
#include "w5500_manager.h"
#include "gateway_rtos.h"

#define TEST_FC_READ_WRITE_MULTIPLE_REGISTERS (0x17U)

static void request_direct_keepalive_command(uint8_t socket_index,
                                             uint16_t transaction,
                                             uint16_t token);
static void mark_safe_transition_applied(void);
static void prepare_clean_disarmed_monitor(void);
static void enter_safe_at_lease_boundary(void);

typedef struct {
    bool connected, writable, tx_pending;
    uint32_t generation;
    uint8_t rx[4096], tx[MODBUS_TCP_ADU_MAX_LENGTH];
    size_t length, tx_length;
    unsigned int sent, closed;
    uint16_t transactions[256];
    bool timing_valid;
    w5500_tx_timing_t timing;
} fake_socket_t;
static fake_socket_t sockets[GATEWAY_W5500_SOCKET_COUNT];
static unsigned int heartbeats;
static unsigned int direct_arm_attempts;
static unsigned int direct_keepalives;
static unsigned int di_stop_ack_attempts;
static bool di_stop_latched;
static bool di_stop_ack_allowed;
static uint32_t test_now_ms;
static uint32_t response_ready_clock_advance_ms;
static gateway_timing_diagnostic_queue_t timing_diagnostic_queue;
static uint32_t last_activity_ms;
static bool safe_latched;
static bool safe_transition_applied;
static bool field_safe_pending;
static bool communication_safe_pending;
static bool opaque_tx_reserved;
static bool advance_to_timeout_during_opaque_start;
static bool uart_start_should_fail;
static uint8_t uart_unit;
static unsigned int uart_tx_count;
static uint8_t uart_tx_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t uart_tx_length;
static bool tx_done;
static uint8_t send_order[1024];
static unsigned int send_count;
static bool timed_write_should_fail;
static bool hold_transport_tx_pending;
static bool deny_next_activity_admission;

bool gateway_rtos_timing_diagnostic_enqueue(
    const gateway_timing_diagnostic_t *record)
{
    return gateway_timing_diagnostic_queue_push(&timing_diagnostic_queue,
                                                 record);
}

uint32_t gateway_rtos_timing_diagnostic_dropped(void)
{
    return timing_diagnostic_queue.dropped;
}

uint32_t gateway_rtos_now_ms(void)
{
    return test_now_ms + response_ready_clock_advance_ms;
}

static void simulate_supervisor_timeout_pass(void)
{
    const uint32_t age = test_now_ms - last_activity_ms;
    if (age >= GATEWAY_PLC_TIMEOUT_MS && !safe_latched &&
        !opaque_tx_reserved) {
        safe_latched = true;
        safe_transition_applied = false;
        field_safe_pending = true;
        communication_safe_pending = true;
    }
}

bool w5500_manager_socket_established_at(uint8_t i) { return sockets[i].connected; }
uint8_t w5500_manager_modbus_client_count(void)
{
    uint8_t count = 0U;
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i)
        if (sockets[i].connected) count++;
    return count;
}
uint32_t w5500_manager_socket_generation(uint8_t i) { return sockets[i].generation; }
bool w5500_manager_socket_write_ready(uint8_t i)
{ return sockets[i].connected && sockets[i].writable && !sockets[i].tx_pending; }
bool w5500_manager_socket_write_timed(uint8_t i, const uint8_t *p, size_t n,
                                      const w5500_tx_timing_t *timing)
{
    fake_socket_t *s = &sockets[i];
    assert(n <= sizeof(s->tx));
    if (timed_write_should_fail) return false;
    if (!w5500_manager_socket_write_ready(i)) return false;
    memcpy(s->tx, p, n); s->tx_length = n;
    s->tx_pending = hold_transport_tx_pending;
    s->timing_valid = timing != NULL;
    if (timing != NULL) s->timing = *timing;
    assert(s->sent < 256U);
    s->transactions[s->sent++] = modbus_get_be16(p);
    assert(send_count < sizeof(send_order));
    send_order[send_count++] = i;
    return true;
}
bool w5500_manager_socket_write(uint8_t i, const uint8_t *p, size_t n)
{ return w5500_manager_socket_write_timed(i, p, n, NULL); }
bool w5500_manager_socket_read(uint8_t i, uint8_t *p, size_t cap, size_t *n)
{
    fake_socket_t *s = &sockets[i];
    *n = s->length < cap ? s->length : cap;
    memcpy(p, s->rx, *n); s->length -= *n;
    memmove(s->rx, s->rx + *n, s->length);
    return true;
}
void w5500_manager_socket_close(uint8_t i)
{ sockets[i].connected = false; sockets[i].length = 0U; sockets[i].tx_pending = false; sockets[i].closed++; }
void w5500_manager_note_modbus_activity(uint8_t i, uint32_t now)
{ (void)i; (void)now; }
bool gateway_app_try_note_plc_activity(void)
{
    const uint32_t age = test_now_ms - last_activity_ms;
    if (deny_next_activity_admission) {
        deny_next_activity_admission = false;
        return false;
    }
    if (field_safe_pending || communication_safe_pending) return false;
    if (safe_latched) {
        if (!safe_transition_applied) return false;
        safe_latched = false;
        safe_transition_applied = false;
    } else if (age >= GATEWAY_PLC_TIMEOUT_MS) {
        return false;
    }
    last_activity_ms = test_now_ms;
    heartbeats++;
    return true;
}
bool gateway_app_try_arm_direct(void)
{
    direct_arm_attempts++;
    return gateway_app_try_note_plc_activity();
}
bool gateway_app_try_acknowledge_di_stop(void)
{
    di_stop_ack_attempts++;
    if (!di_stop_latched || !di_stop_ack_allowed ||
        !gateway_app_safe_transition_is_applied())
        return false;
    di_stop_latched = false;
    return true;
}
bool gateway_app_try_note_live_plc_activity(void)
{
    const uint32_t age = test_now_ms - last_activity_ms;
    if (field_safe_pending || communication_safe_pending || safe_latched ||
        safe_transition_applied || age >= GATEWAY_PLC_TIMEOUT_MS)
        return false;
    last_activity_ms = test_now_ms;
    direct_keepalives++;
    return true;
}
bool gateway_app_safe_transition_is_applied(void)
{
    return safe_latched && safe_transition_applied &&
           !field_safe_pending && !communication_safe_pending;
}
bool gateway_app_plc_lease_is_live(void)
{
    const uint32_t age = test_now_ms - last_activity_ms;
    return !field_safe_pending && !communication_safe_pending &&
           !safe_latched && !safe_transition_applied &&
           age < GATEWAY_PLC_TIMEOUT_MS;
}
bool gateway_app_try_reserve_opaque_plc_tx(void)
{
    const uint32_t age = test_now_ms - last_activity_ms;
    if (opaque_tx_reserved || field_safe_pending || communication_safe_pending ||
        safe_latched || safe_transition_applied ||
        age >= GATEWAY_PLC_TIMEOUT_MS)
        return false;
    opaque_tx_reserved = true;
    return true;
}
void gateway_app_release_opaque_plc_tx(void)
{ opaque_tx_reserved = false; }
bool gateway_rs485_uart_start_tx(const uint8_t *p, size_t n)
{
    if (advance_to_timeout_during_opaque_start) {
        advance_to_timeout_during_opaque_start = false;
        test_now_ms = GATEWAY_PLC_TIMEOUT_MS;
        simulate_supervisor_timeout_pass();
        assert(opaque_tx_reserved && !safe_latched);
    }
    if (uart_start_should_fail) return false;
    assert(n >= 4U && n <= sizeof(uart_tx_frame));
    uart_unit = p[0];
    memcpy(uart_tx_frame, p, n);
    uart_tx_length = n;
    uart_tx_count++;
    tx_done = false;
    return true;
}
uint32_t gateway_rs485_uart_get_baud_rate(void) { return GATEWAY_RS485_BAUD_RATE; }
void gateway_rs485_uart_service_tx(void) { tx_done = true; }
bool gateway_rs485_uart_tx_complete(void) { return tx_done; }
void gateway_rs485_uart_abort(void) { tx_done = true; }
size_t gateway_rs485_uart_read_available(uint8_t *p, size_t cap)
{ (void)p; (void)cap; return 0U; }

static void reset(void)
{
    test_now_ms = 0U;
    response_ready_clock_advance_ms = 0U;
    memset(&timing_diagnostic_queue, 0, sizeof(timing_diagnostic_queue));
    last_activity_ms = 0U;
    safe_latched = false;
    safe_transition_applied = false;
    field_safe_pending = false;
    communication_safe_pending = false;
    opaque_tx_reserved = false;
    advance_to_timeout_during_opaque_start = false;
    uart_start_should_fail = false;
    modbus_tcp_server_init();
    modbus_rtu_bridge_cancel();
    gateway_io_map_init();
    /* These transport tests model an initialized relay; offline DO admission
     * is exercised by the map and app/relay integration suites. */
    gateway_io_map_set_lan_relay_ready(true);
    memset(sockets, 0, sizeof(sockets));
    for (unsigned int i = 0; i < GATEWAY_W5500_SOCKET_COUNT; ++i) {
        sockets[i].connected = true; sockets[i].writable = true;
        sockets[i].generation = 1U;
    }
    heartbeats = 0;
    direct_arm_attempts = 0;
    direct_keepalives = 0U;
    di_stop_ack_attempts = 0U;
    di_stop_latched = false;
    di_stop_ack_allowed = false;
    uart_unit = 0U;
    uart_tx_count = 0U;
    uart_tx_length = 0U;
    tx_done = false;
    send_count = 0U;
    timed_write_should_fail = false;
    hold_transport_tx_pending = false;
    deny_next_activity_admission = false;
}
static void append(uint8_t i, const uint8_t *p, size_t n)
{
    assert(sockets[i].length + n <= sizeof(sockets[i].rx));
    memcpy(sockets[i].rx + sockets[i].length, p, n); sockets[i].length += n;
}
static void request(uint8_t i, uint16_t transaction, uint8_t unit)
{
    uint8_t p[] = {0,0,0,0,0,6,0,4,0,0,0,1};
    modbus_put_be16(p, transaction); p[6] = unit; append(i,p,sizeof(p));
}
static void request_pdu(uint8_t i, uint16_t transaction, uint8_t unit,
                        const uint8_t *pdu, size_t pdu_length)
{
    uint8_t adu[MODBUS_TCP_ADU_MAX_LENGTH];
    assert(pdu != NULL && pdu_length > 0U &&
           pdu_length + MODBUS_TCP_MBAP_LENGTH <= sizeof(adu));
    modbus_put_be16(&adu[0], transaction);
    modbus_put_be16(&adu[2], MODBUS_TCP_PROTOCOL_ID);
    modbus_put_be16(&adu[4], (uint16_t)(pdu_length + 1U));
    adu[6] = unit;
    memcpy(&adu[MODBUS_TCP_MBAP_LENGTH], pdu, pdu_length);
    append(i, adu, pdu_length + MODBUS_TCP_MBAP_LENGTH);
}
static void tick(uint32_t now)
{ test_now_ms = now; modbus_rtu_bridge_tick(now); modbus_tcp_server_tick(now); }

static void settle_rtu_after_cancel(void)
{
    tick(0U); tick(1U); tick(2U); tick(3U);
}

static void snapshot_holding(uint16_t holding[GATEWAY_IO_HOLDING_COUNT])
{
    uint16_t input[GATEWAY_IO_INPUT_COUNT], coils, discrete_inputs;
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
           input, GATEWAY_IO_INPUT_COUNT, &coils, &discrete_inputs));
}

static void test_admission_diagnostics_capture_decisions_without_mutating_owner(void)
{
    modbus_tcp_admission_snapshot_t before, after;

    reset();
    modbus_tcp_server_get_admission_snapshot(&before);
    assert(before.admitted_count == 0U && before.denied_count == 0U);
    assert(before.last_denial_reason == MODBUS_TCP_ADMISSION_DENIAL_NONE);
    assert(!before.direct_owner_active && !before.direct_rearm_required &&
           !before.safe_applied);

    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    modbus_tcp_server_get_admission_snapshot(&before);
    assert(before.admitted_count == 1U && before.denied_count == 0U);
    assert(before.direct_owner_active && before.direct_owner_socket == 0U &&
           before.direct_owner_generation == 1U &&
           before.direct_rearm_required);

    modbus_tcp_server_get_admission_snapshot(&after);
    assert(after.admitted_count == before.admitted_count &&
           after.denied_count == before.denied_count &&
           after.direct_owner_active == before.direct_owner_active &&
           after.direct_owner_socket == before.direct_owner_socket &&
           after.direct_owner_generation == before.direct_owner_generation &&
           after.direct_rearm_required == before.direct_rearm_required);
}

static void test_orphaned_write_denial_is_distinct_from_socket_failure(void)
{
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };
    modbus_tcp_admission_snapshot_t snapshot;

    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    sockets[0].connected = false;
    tick(2U);
    sockets[0].connected = true;
    sockets[0].generation++;
    request_pdu(0U, 2U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(3U);

    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(snapshot.admitted_count == 1U && snapshot.denied_count == 1U);
    assert(snapshot.last_denial_reason ==
           MODBUS_TCP_ADMISSION_DENIAL_RECOVERY_REQUIRED);
    assert(snapshot.last_denied_socket == 0U &&
           snapshot.last_denied_generation == 2U &&
           snapshot.last_denied_function == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!snapshot.direct_owner_active && snapshot.direct_rearm_required);

    reset();
    timed_write_should_fail = true;
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(snapshot.admitted_count == 0U && snapshot.denied_count == 0U);
    assert(snapshot.last_denial_reason == MODBUS_TCP_ADMISSION_DENIAL_NONE);
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(1U);
    assert(sockets[0].sent == 0U);
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(snapshot.admitted_count == 1U && snapshot.denied_count == 0U);
    assert(snapshot.last_denial_reason == MODBUS_TCP_ADMISSION_DENIAL_NONE);
    assert(sockets[0].closed == 1U);

    reset();
    request_direct_keepalive_command(0U, 4U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    test_now_ms = GATEWAY_PLC_TIMEOUT_MS + 1U;
    request_pdu(0U, 5U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(test_now_ms);
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(snapshot.admitted_count == 1U && snapshot.denied_count == 1U);
    assert(snapshot.last_denial_reason ==
           MODBUS_TCP_ADMISSION_DENIAL_LEASE_OR_SAFE);
    assert(snapshot.direct_owner_active);
}

static void test_read_only_requests_do_not_refresh_watchdog(void)
{
    uint8_t pdu[5];

    reset();
    for (uint8_t function = MODBUS_FC_READ_COILS;
         function <= MODBUS_FC_READ_INPUT_REGISTERS; ++function) {
        pdu[0] = function;
        pdu[1] = 0U; pdu[2] = 0U; pdu[3] = 0U; pdu[4] = 1U;
        request_pdu(0U, function, GATEWAY_IO_UNIT_ID, pdu, sizeof(pdu));
        tick((uint32_t)function);
    }
    assert(sockets[0].sent == 4U && heartbeats == 0U);

    /* Transparent drive reads are admitted too, but are not PLC activity. */
    for (uint8_t unit = GATEWAY_MKS_UNIT_ID_FIRST;
         unit <= GATEWAY_MKS_UNIT_ID_LAST; ++unit) {
        reset();
        /* A cancelled RTU request leaves the bus quiet for the inter-frame
         * interval. Let that guard expire before asserting the next TX. */
        tick(0U); tick(1U); tick(2U); tick(3U);
        request(0U, unit, unit); /* Existing FC04 offset 0, quantity 1 helper. */
        tick(4U);
        assert(uart_unit == unit);
        assert(heartbeats == 0U);
    }

    /* All standardized read FCs retain the transparent RTU path at an
     * expired-but-not-yet-committed lease, without renewing activity. */
    for (uint8_t function = MODBUS_FC_READ_COILS;
         function <= MODBUS_FC_READ_INPUT_REGISTERS; ++function) {
        uint8_t read_pdu[] = {function, 0U, 1U, 0U, 1U};
        reset();
        settle_rtu_after_cancel();
        request_pdu(0U, (uint16_t)(20U + function),
                    GATEWAY_MKS_UNIT_ID_FIRST, read_pdu, sizeof(read_pdu));
        tick(GATEWAY_PLC_TIMEOUT_MS);
        assert(uart_tx_count == 1U &&
               uart_unit == GATEWAY_MKS_UNIT_ID_FIRST);
        assert(uart_tx_length == sizeof(read_pdu) + 3U);
        assert(memcmp(&uart_tx_frame[1], read_pdu, sizeof(read_pdu)) == 0);
        assert(heartbeats == 0U && last_activity_ms == 0U);
    }
}

static void test_local_timing_metadata_follows_fc03_fc04_fc06_response(void)
{
    const uint8_t functions[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS,
        MODBUS_FC_READ_INPUT_REGISTERS,
        MODBUS_FC_WRITE_SINGLE_REGISTER
    };
    const uint8_t heartbeat_pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U
    };

    for (size_t i = 0U; i < sizeof(functions); ++i) {
        const uint32_t tick_ms = 20U + (uint32_t)i;
        uint8_t read_pdu[] = {functions[i], 0U, 0U, 0U, 1U};
        const uint8_t *pdu = i == 2U ? heartbeat_pdu : read_pdu;
        const size_t pdu_length = i == 2U
                                      ? sizeof(heartbeat_pdu)
                                      : sizeof(read_pdu);

        reset();
        response_ready_clock_advance_ms = 2U;
        request_pdu(0U, (uint16_t)(0x24U + i), GATEWAY_IO_UNIT_ID,
                    pdu, pdu_length);
        if (i == 0U) {
            sockets[0].writable = false;
            tick(tick_ms);
            assert(sockets[0].sent == 0U);
            sockets[0].writable = true;
            tick(tick_ms + 10U);
        } else {
            tick(tick_ms);
        }

        assert(sockets[0].sent == 1U && sockets[0].timing_valid);
        assert(sockets[0].transactions[0] == (uint16_t)(0x24U + i));
        assert(sockets[0].timing.frame_complete_ms == tick_ms);
        assert(sockets[0].timing.dispatch_ms == tick_ms);
        assert(sockets[0].timing.response_ready_ms == tick_ms + 2U);
        assert(sockets[0].tx[7] == functions[i]);
    }
}

static void test_queue_failure_is_handed_off_without_uart_print(void)
{
    const uint8_t pdu[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS, 0U, 0U, 0U, 1U
    };
    gateway_timing_diagnostic_t record;

    reset();
    timed_write_should_fail = true;
    request_pdu(0U, 0x0024U, GATEWAY_IO_UNIT_ID, pdu, sizeof(pdu));
    tick(30U);

    assert(sockets[0].sent == 0U && sockets[0].closed == 1U);
    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == GATEWAY_DIAG_EVENT_QUEUE_FAIL);
    assert(record.socket_index == 0U && record.transaction_id == 0x0024U);
    assert(record.unit_id == GATEWAY_IO_UNIT_ID &&
           record.function_code == MODBUS_FC_READ_HOLDING_REGISTERS);
    assert(record.observed_ms == 30U && record.dispatch_to_ready_ms == -1);
    assert(timing_diagnostic_queue.count == 0U);
}

static void test_admission_warning_is_queued_after_response_slot_wait(void)
{
    const uint8_t pdu[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS, 0U, 0U, 0U, 1U
    };
    gateway_timing_diagnostic_t record;

    reset();
    sockets[0].writable = false;
    request_pdu(0U, 0x0100U, GATEWAY_IO_UNIT_ID, pdu, sizeof(pdu));
    request_pdu(0U, 0x0101U, GATEWAY_IO_UNIT_ID, pdu, sizeof(pdu));
    tick(0U);
    tick(1U); /* Timestamp the pipelined second ADU while TX is reserved. */
    sockets[0].writable = true;
    tick(22U);

    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == GATEWAY_DIAG_EVENT_MODBUS_ADMIT);
    assert(record.socket_index == 0U && record.transaction_id == 0x0101U);
    assert(record.unit_id == GATEWAY_IO_UNIT_ID &&
           record.function_code == MODBUS_FC_READ_HOLDING_REGISTERS);
    assert(record.frame_complete_to_dispatch_ms >= 20);
    assert(timing_diagnostic_queue.count == 0U);
    assert(sockets[0].sent == 2U);
}

static void test_periodic_gap_and_safe_logs_are_queued(void)
{
    gateway_timing_diagnostic_t record;
    uint8_t safe_close_count = 0U;

    reset();
    tick(0U); /* Start the one-second diagnostic window. */
    request(0U, 0x0039U, GATEWAY_IO_UNIT_ID);
    tick(1U);
    assert(timing_diagnostic_queue.count == 0U); /* No per-request log. */

    request(0U, 0x0021U, GATEWAY_IO_UNIT_ID);
    tick(201U); /* 200 ms after the preceding complete request. */
    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == GATEWAY_DIAG_EVENT_MODBUS_RX_GAP);
    assert(record.detail_a == 200U && record.observed_ms == 201U);
    assert(record.transaction_id == 0x0021U &&
           record.detail_previous_function ==
               MODBUS_FC_READ_INPUT_REGISTERS);
    assert(timing_diagnostic_queue.count == 0U);

    tick(1000U);
    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == GATEWAY_DIAG_EVENT_MODBUS_SUMMARY);
    assert(record.detail_a == 2U && record.detail_tid == 0x0021U);
    assert(record.detail_unit == GATEWAY_IO_UNIT_ID &&
           record.detail_function == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(record.detail_local_tx_valid == 1U && record.detail_clients > 0U);
    assert(timing_diagnostic_queue.count == 0U);

    modbus_tcp_server_enter_safe_state();
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                    &record));
        assert(record.event == GATEWAY_DIAG_EVENT_PLC_WD_SAFE_CLOSE);
        assert(record.socket_index == i);
        safe_close_count++;
    }
    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == GATEWAY_DIAG_EVENT_PLC_WD_SAFE_DISCONNECT);
    assert(record.detail_a == safe_close_count);
    assert(timing_diagnostic_queue.count == 0U);
}

static void test_summary_queue_full_drops_without_stalling_diagnostics(void)
{
    gateway_timing_diagnostic_t fill_record;
    memset(&fill_record, 0, sizeof(fill_record));
    reset();
    for (uint8_t i = 0U; i < GATEWAY_TIMING_DIAG_QUEUE_CAPACITY; ++i)
        assert(gateway_timing_diagnostic_queue_push(
            &timing_diagnostic_queue, &fill_record));

    tick(0U);
    tick(1000U);
    assert(timing_diagnostic_queue.count ==
           GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    assert(gateway_rtos_timing_diagnostic_dropped() == 1U);
    tick(2000U); /* Periodic window advances even when its record is dropped. */
    assert(gateway_rtos_timing_diagnostic_dropped() == 2U);
    assert(timing_diagnostic_queue.count ==
           GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
}

static void assert_local_write_heartbeat(const uint8_t *pdu, size_t pdu_length,
                                         bool expected_heartbeat,
                                         bool expected_exception)
{
    reset();
    request_pdu(0U, 1U, GATEWAY_IO_UNIT_ID, pdu, pdu_length);
    tick(0U);
    assert(sockets[0].sent == 1U);
    assert(heartbeats == (expected_heartbeat ? 1U : 0U));
    assert(((sockets[0].tx[MODBUS_TCP_MBAP_LENGTH] & 0x80U) != 0U) ==
           expected_exception);
}

static void test_local_cyclic_writes_refresh_only_on_success(void)
{
    const uint8_t write_single_coil[] = {
        MODBUS_FC_WRITE_SINGLE_COIL, 0U, 0U, 0xFFU, 0U
    };
    const uint8_t write_single_register[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0x03U, 0xE8U
    };
    const uint8_t write_multiple_coils[] = {
        MODBUS_FC_WRITE_MULTIPLE_COILS, 0U, 0U, 0U, 1U, 1U, 1U
    };
    const uint8_t write_multiple_registers[] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS, 0U, 0U, 0U, 1U, 2U, 0x03U, 0xE8U
    };
    const uint8_t invalid_single_coil[] = {
        MODBUS_FC_WRITE_SINGLE_COIL, 0U, 0U, 0x12U, 0x34U
    };
    const uint8_t invalid_single_register[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0xFFU, 0xFFU, 0U, 1U
    };
    const uint8_t invalid_multiple_coils[] = {
        MODBUS_FC_WRITE_MULTIPLE_COILS, 0U, 16U, 0U, 1U, 1U, 1U
    };
    const uint8_t invalid_multiple_registers[] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0xFFU, 0xFFU, 0U, 1U, 2U, 0U, 1U
    };

    assert_local_write_heartbeat(write_single_coil, sizeof(write_single_coil),
                                  true, false);
    assert_local_write_heartbeat(write_single_register,
                                  sizeof(write_single_register), true, false);
    assert_local_write_heartbeat(write_multiple_coils,
                                  sizeof(write_multiple_coils), true, false);
    assert_local_write_heartbeat(write_multiple_registers,
                                  sizeof(write_multiple_registers), true, false);

    /* Unit-100 exception responses are excluded even though the request was
     * parsed and a TCP response was built. */
    assert_local_write_heartbeat(invalid_single_coil,
                                  sizeof(invalid_single_coil), false, true);
    assert_local_write_heartbeat(invalid_single_register,
                                  sizeof(invalid_single_register), false, true);
    assert_local_write_heartbeat(invalid_multiple_coils,
                                  sizeof(invalid_multiple_coils), false, true);
    assert_local_write_heartbeat(invalid_multiple_registers,
                                  sizeof(invalid_multiple_registers), false, true);
}

static void make_tag_write(uint8_t pdu[30], uint16_t revision,
                           uint32_t session_id, uint32_t trial_id,
                           uint16_t phase, uint16_t flags,
                           uint32_t mass_mg)
{
    memset(pdu, 0, 30U);
    pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&pdu[1], GATEWAY_TAG_BASE_HR);
    modbus_put_be16(&pdu[3], GATEWAY_TAG_WORDS);
    pdu[5] = 24U;
    modbus_put_be16(&pdu[6], GATEWAY_TAG_SCHEMA_VERSION);
    modbus_put_be16(&pdu[8], revision);
    modbus_put_be16(&pdu[10], (uint16_t)(session_id >> 16U));
    modbus_put_be16(&pdu[12], (uint16_t)session_id);
    modbus_put_be16(&pdu[14], (uint16_t)(trial_id >> 16U));
    modbus_put_be16(&pdu[16], (uint16_t)trial_id);
    modbus_put_be16(&pdu[18], phase);
    modbus_put_be16(&pdu[20], flags);
    modbus_put_be16(&pdu[22], (uint16_t)(mass_mg >> 16U));
    modbus_put_be16(&pdu[24], (uint16_t)mass_mg);
}

static void request_tag(uint8_t socket_index, uint16_t transaction,
                        uint16_t revision, uint32_t session_id,
                        uint32_t trial_id, uint16_t phase,
                        uint16_t flags, uint32_t mass_mg)
{
    uint8_t pdu[30];
    make_tag_write(pdu, revision, session_id, trial_id, phase, flags,
                   mass_mg);
    request_pdu(socket_index, transaction, GATEWAY_IO_UNIT_ID,
                pdu, sizeof(pdu));
}

static void set_tag_test_motion_command(uint16_t sequence, uint16_t command,
                                        uint16_t axis_mask)
{
    uint8_t pdu[32] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, GATEWAY_MOTION_COMMAND_BASE_HR,
        0U, 13U, 26U
    };
    uint8_t response[64];
    size_t response_length = 0U;

    modbus_put_be16(&pdu[6], sequence);
    modbus_put_be16(&pdu[8], command);
    modbus_put_be16(&pdu[30], axis_mask);
    assert(gateway_io_map_process(pdu, sizeof(pdu), response,
                                  sizeof(response), &response_length));
    assert(response_length == 5U &&
           response[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
}

static void publish_tag_test_motion(uint16_t accepted_sequence,
                                    uint16_t state,
                                    uint16_t active_command)
{
    const int32_t positions[3] = {0, 0, 0};
    const uint16_t axis_status[3] = {0U, 0U, 0U};
    const int16_t axis_speed[3] = {0, 0, 0};
    const uint16_t ages[3] = {0U, 0U, 0U};

    gateway_io_map_publish_motion(accepted_sequence, 0U, state, 0U, 0U,
                                  positions, axis_status, axis_speed,
                                  ages, ages, ages, 0U, 0U, 0U, 0U,
                                  active_command);
}

static void test_tag_owner_is_generation_bound_and_nonrenewing(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t ao_value = 0U;
    const uint32_t session_a = 0x12345678U;
    const uint32_t trial_a = 0x0000002AU;

    reset();
    {
        const uint8_t set_ao[] = {
            MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0x13U, 0x88U
        };
        uint8_t response[16];
        size_t response_length = 0U;
        assert(gateway_io_map_process(set_ao, sizeof(set_ao), response,
                                      sizeof(response), &response_length));
        assert(gateway_io_map_get_ao_command(0U, &ao_value));
        assert(ao_value == 5000U);
    }

    request_tag(0U, 1U, 1U, session_a, trial_a,
                GATEWAY_TAG_PHASE_PICKING, GATEWAY_TAG_FLAG_MASS_KNOWN,
                2500000U);
    tick(1U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    request_tag(1U, 2U, 1U, 0x87654321U, 0x0000002BU,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(2U);
    assert(sockets[1].sent == 1U &&
           sockets[1].tx[7] ==
               (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U) &&
           sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    request_tag(0U, 3U, 2U, session_a, trial_a,
                GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    tick(3U);
    assert(sockets[0].sent == 2U && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    /* Exact replay of the last revision is idempotent; an older one is not. */
    request_tag(0U, 4U, 2U, session_a, trial_a,
                GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    tick(4U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    request_tag(0U, 5U, 2U, session_a, trial_a,
                GATEWAY_TAG_PHASE_FINISHED, 0U, 0U);
    tick(5U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    request_tag(0U, 6U, 1U, session_a, trial_a,
                GATEWAY_TAG_PHASE_PICKING, GATEWAY_TAG_FLAG_MASS_KNOWN,
                2500000U);
    tick(6U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 2U);
    assert(holding[GATEWAY_TAG_PHASE_HR] == GATEWAY_TAG_PHASE_LIFTING);
    assert(gateway_io_map_get_ao_command(0U, &ao_value) && ao_value == 5000U);

    /* A disconnect clears the tag image and releases only its own generation. */
    sockets[0].connected = false;
    tick(7U);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 2U);
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);
    assert(gateway_io_map_get_ao_command(0U, &ao_value) && ao_value == 5000U);

    sockets[0].connected = true;
    sockets[0].generation++;
    request_tag(0U, 7U, 3U, session_a, trial_a,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(8U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    request_tag(0U, 8U, 3U, 0x87654321U, 0x0000002BU,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(9U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    /* SAFE also clears metadata without touching output commands or lease. */
    modbus_tcp_server_enter_safe_state();
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 3U);
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);
    assert(gateway_io_map_get_ao_command(0U, &ao_value) && ao_value == 5000U);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    sockets[0].connected = true;
    sockets[0].generation++;
    request_tag(0U, 9U, 4U, 0x87654321U, 0x0000002BU,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(10U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);
}

static void test_tag_revision_wrap_uses_half_range_ordering(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    const uint32_t session = 0xAABBCCDDU;
    const uint32_t trial = 0x00000011U;

    reset();
    request_tag(0U, 1U, 0xFFFEU, session, trial,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(1U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    request_tag(0U, 2U, 0xFFFFU, session, trial,
                GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    tick(2U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    request_tag(0U, 3U, 1U, session, trial,
                GATEWAY_TAG_PHASE_FINISHED, 0U, 0U);
    tick(3U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 1U);
    assert(holding[GATEWAY_TAG_PHASE_HR] == GATEWAY_TAG_PHASE_FINISHED);

    request_tag(0U, 4U, 0x8001U, session, trial,
                GATEWAY_TAG_PHASE_ABORTED, 0U, 0U);
    tick(4U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);
}

static void test_capture_window_busy_does_not_consume_stream_revision(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    const uint32_t session_id = 0x2468ACE0U;

    reset();
    request_tag(0U, 1U, 1U, session_id, 1U,
                GATEWAY_TAG_PHASE_PICKING,
                GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    tick(1U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);

    set_tag_test_motion_command(10U, 1U, 0x0004U);
    publish_tag_test_motion(10U, 2U, 1U); /* Bind the current Z move. */
    request_tag(0U, 2U, 2U, session_id, 2U,
                GATEWAY_TAG_PHASE_PICKING,
                GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    tick(2U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    publish_tag_test_motion(10U, 3U, 1U); /* Current capture is terminal. */
    request_tag(0U, 3U, 2U, session_id, 3U,
                GATEWAY_TAG_PHASE_PICKING,
                GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    tick(3U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 2U);
    assert(((uint32_t)holding[GATEWAY_TAG_TRIAL_HR] << 16U |
            holding[GATEWAY_TAG_TRIAL_HR + 1U]) == 3U);
    assert(heartbeats == 0U && last_activity_ms == 0U);
}

static void test_tag_clear_rotates_session_and_safe_revision_probe(void)
{
    const uint32_t session_a = 0x12345678U;
    const uint32_t session_b = 0x87654321U;
    const uint32_t session_c = 0xA1B2C3D4U;
    const uint32_t trial_id = 0x0000002AU;
    const uint8_t read_schema_revision[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS,
        0U, (uint8_t)GATEWAY_TAG_SCHEMA_HR, 0U, 2U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    reset();
    request_tag(0U, 1U, 1U, session_a, trial_id,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(1U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);

    request_tag(0U, 2U, 2U, 0U, 0U,
                GATEWAY_TAG_PHASE_CLEAR, 0U, 0U);
    tick(2U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 2U);
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);

    /* A clear closes session A. Replaying it is denied; a fresh session B
     * may begin with the next global revision on this same socket generation. */
    request_tag(0U, 3U, 3U, session_a, trial_id,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(3U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    request_tag(0U, 4U, 3U, session_b, trial_id,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(4U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 3U);
    assert(((uint32_t)holding[GATEWAY_TAG_SESSION_HR] << 16U |
            holding[GATEWAY_TAG_SESSION_HR + 1U]) == session_b);

    /* The real SAFE sequence first revokes owner admission, then installs
     * the SAFE map image. HR128..129 remain a usable schema/revision probe. */
    modbus_tcp_server_enter_safe_state();
    gateway_io_map_apply_safe();
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 3U);
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);

    sockets[0].connected = true;
    sockets[0].generation++;
    request_pdu(0U, 5U, GATEWAY_IO_UNIT_ID, read_schema_revision,
                sizeof(read_schema_revision));
    tick(5U);
    assert(sockets[0].tx[7] == MODBUS_FC_READ_HOLDING_REGISTERS);
    assert(sockets[0].tx[8] == 4U);
    assert(modbus_get_be16(&sockets[0].tx[9]) ==
           GATEWAY_TAG_SCHEMA_VERSION);
    assert(modbus_get_be16(&sockets[0].tx[11]) == 3U);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    request_tag(0U, 6U, 4U, session_c, trial_id,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(6U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);

    /* Session B cannot be replayed after SAFE even at a newer revision. */
    request_tag(0U, 7U, 5U, session_b, trial_id,
                GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    tick(7U);
    assert(sockets[0].tx[7] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 4U);
    assert(((uint32_t)holding[GATEWAY_TAG_SESSION_HR] << 16U |
            holding[GATEWAY_TAG_SESSION_HR + 1U]) == session_c);
    assert(heartbeats == 0U && last_activity_ms == 0U);
}

static void test_remote_write_admission_heartbeat_is_preserved(void)
{
    const uint8_t write_single_register[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 1U
    };

    reset();
    tick(0U); tick(1U); tick(2U); tick(3U);
    request_pdu(0U, 1U, GATEWAY_MKS_UNIT_ID_FIRST, write_single_register,
                sizeof(write_single_register));
    tick(4U);
    assert(uart_unit == GATEWAY_MKS_UNIT_ID_FIRST && heartbeats == 1U);

    /* Unit 0 has no drive response; preserve the existing write-admission
     * heartbeat while leaving RTU broadcast transport unchanged. */
    reset();
    tick(0U); tick(1U); tick(2U); tick(3U);
    request_pdu(0U, 2U, MODBUS_RTU_BROADCAST_UNIT_ID,
                write_single_register, sizeof(write_single_register));
    tick(4U);
    assert(uart_unit == MODBUS_RTU_BROADCAST_UNIT_ID && heartbeats == 1U);
}

static void test_local_lease_boundary_and_safe_recovery(void)
{
    const uint8_t write_heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    reset();
    request_pdu(0U, 1U, GATEWAY_IO_UNIT_ID, write_heartbeat,
                sizeof(write_heartbeat));
    tick(GATEWAY_PLC_TIMEOUT_MS - 1U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 1U &&
           last_activity_ms == GATEWAY_PLC_TIMEOUT_MS - 1U);
    snapshot_holding(holding);
    assert(holding[48] == 0x1234U);

    reset();
    request_pdu(0U, 2U, GATEWAY_IO_UNIT_ID, write_heartbeat,
                sizeof(write_heartbeat));
    tick(GATEWAY_PLC_TIMEOUT_MS); /* Lease elapsed, SAFE pass has not run. */
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U && !safe_latched);
    snapshot_holding(holding);
    assert(holding[48] == 0U);

    reset();
    field_safe_pending = true;
    request_pdu(0U, 5U, GATEWAY_IO_UNIT_ID, write_heartbeat,
                sizeof(write_heartbeat));
    tick(0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[8] ==
           MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);
    snapshot_holding(holding);
    assert(holding[48] == 0U);

    /* The interval after safe_latched changes but before the supervisor has
     * installed SAFE must still reject, even with owner flags not yet set. */
    reset();
    safe_latched = true;
    safe_transition_applied = false;
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID, write_heartbeat,
                sizeof(write_heartbeat));
    tick(0U);
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 0U && last_activity_ms == 0U);
    snapshot_holding(holding);
    assert(holding[48] == 0U);

    /* Recovery is allowed on a fresh TCP generation only after the SAFE
     * image/transition is complete and both owner flags have cleared. */
    reset();
    safe_latched = true;
    safe_transition_applied = true;
    modbus_tcp_server_enter_safe_state();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    sockets[0].connected = true;
    sockets[0].writable = true;
    sockets[0].generation++;
    request_pdu(0U, 4U, GATEWAY_IO_UNIT_ID, write_heartbeat,
                sizeof(write_heartbeat));
    tick(250U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 1U && last_activity_ms == 250U && !safe_latched);
    snapshot_holding(holding);
    assert(holding[48] == 0x1234U);
}

static void test_read_only_freshness_gate_does_not_recover_safe(void)
{
    reset();
    test_now_ms = GATEWAY_PLC_TIMEOUT_MS;
    safe_latched = true;
    safe_transition_applied = true;
    assert(!gateway_app_plc_lease_is_live());
    assert(!gateway_app_try_reserve_opaque_plc_tx());
    assert(safe_latched && safe_transition_applied);
    assert(!opaque_tx_reserved && heartbeats == 0U && last_activity_ms == 0U);
}

static void test_reads_and_invalid_writes_do_not_refresh(void)
{
    const uint8_t read_heartbeat[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS, 0U, 48U, 0U, 1U
    };
    const uint8_t invalid_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0xFFU, 0xFFU, 0U, 1U
    };

    reset();
    request_pdu(0U, 1U, GATEWAY_IO_UNIT_ID, read_heartbeat,
                sizeof(read_heartbeat));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           MODBUS_FC_READ_HOLDING_REGISTERS);
    assert(heartbeats == 0U && last_activity_ms == 0U);

    reset();
    request_pdu(0U, 2U, GATEWAY_IO_UNIT_ID, invalid_write,
                sizeof(invalid_write));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_ILLEGAL_DATA_ADDRESS);
    assert(heartbeats == 0U && last_activity_ms == 0U);
}

static void test_remote_stale_and_malformed_writes_stop_before_uart(void)
{
    const uint8_t valid_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 1U
    };
    const uint8_t malformed_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U
    };

    reset();
    request_pdu(0U, 1U, GATEWAY_MKS_UNIT_ID_FIRST, valid_write,
                sizeof(valid_write));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(uart_tx_count == 0U && heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    reset();
    request_pdu(0U, 2U, GATEWAY_MKS_UNIT_ID_FIRST, malformed_write,
                sizeof(malformed_write));
    tick(0U);
    assert(uart_tx_count == 0U && heartbeats == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_ILLEGAL_DATA_VALUE);

    reset();
    tick(0U); tick(1U); tick(2U); tick(3U);
    request_pdu(0U, 3U, MODBUS_RTU_BROADCAST_UNIT_ID, valid_write,
                sizeof(valid_write));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(uart_tx_count == 0U && heartbeats == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
}

static void test_remote_safety_rejection_does_not_transmit_write(void)
{
    const uint8_t valid_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 1U
    };

    reset();
    modbus_rtu_bridge_request_mks_emergency_stop();
    request_pdu(0U, 4U, GATEWAY_MKS_UNIT_ID_FIRST, valid_write,
                sizeof(valid_write));
    tick(0U);

    /* STOP owns dispatch immediately, but the RTU bridge must finish the
     * re-anchored silent interval before it can put the broadcast on wire. */
    assert(uart_tx_count == 0U);

    /* The normal write was rejected while STOP waits for RTU quiet. */
    assert(heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    {
        const uint8_t opaque_pdu[] = {0x41U, 0xAAU, 0x55U};
        request_pdu(0U, 5U, GATEWAY_MKS_UNIT_ID_FIRST, opaque_pdu,
                    sizeof(opaque_pdu));
        tick(1U);
        assert(uart_tx_count == 0U);
        assert(sockets[0].sent == 2U && sockets[0].tx[7] ==
               (opaque_pdu[0] | 0x80U));
        assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
        assert(heartbeats == 0U && last_activity_ms == 0U);

        tick(GATEWAY_RTU_INTERFRAME_TIMEOUT_MS);
        assert(uart_tx_count == 0U);
        tick(GATEWAY_RTU_INTERFRAME_TIMEOUT_MS + 1U);
        assert(uart_tx_count == 1U &&
               uart_unit == MODBUS_RTU_BROADCAST_UNIT_ID);
    }
}

static void test_remote_fc23_and_opaque_admission(void)
{
    const uint8_t fc23_valid[] = {
        TEST_FC_READ_WRITE_MULTIPLE_REGISTERS,
        0U, 1U, 0U, 1U, 0U, 2U, 0U, 1U, 2U, 0x12U, 0x34U
    };
    const uint8_t fc23_malformed[] = {
        TEST_FC_READ_WRITE_MULTIPLE_REGISTERS,
        0U, 1U, 0U, 1U, 0U, 2U, 0U, 1U, 1U, 0x12U
    };
    const uint8_t fc23_read_wrap[] = {
        TEST_FC_READ_WRITE_MULTIPLE_REGISTERS,
        0xFFU, 0xFFU, 0U, 2U, 0U, 2U, 0U, 1U, 2U, 0x12U, 0x34U
    };
    const uint8_t fc23_write_wrap[] = {
        TEST_FC_READ_WRITE_MULTIPLE_REGISTERS,
        0U, 1U, 0U, 1U, 0xFFU, 0xFFU, 0U, 2U, 4U,
        0x12U, 0x34U, 0x56U, 0x78U
    };
    const uint8_t opaque_pdu[] = {0x41U, 0xA5U, 0x5AU, 0x01U};

    reset();
    settle_rtu_after_cancel();
    request_pdu(0U, 10U, GATEWAY_MKS_UNIT_ID_FIRST, fc23_valid,
                sizeof(fc23_valid));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(uart_tx_count == 0U && heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (TEST_FC_READ_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    reset();
    settle_rtu_after_cancel();
    request_pdu(0U, 11U, GATEWAY_MKS_UNIT_ID_FIRST, fc23_malformed,
                sizeof(fc23_malformed));
    tick(4U);
    assert(uart_tx_count == 0U && heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (TEST_FC_READ_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_ILLEGAL_DATA_VALUE);

    {
        const uint8_t *wrapped_pdus[] = {fc23_read_wrap, fc23_write_wrap};
        const size_t wrapped_lengths[] = {
            sizeof(fc23_read_wrap), sizeof(fc23_write_wrap)
        };
        for (size_t i = 0U; i < 2U; ++i) {
            reset();
            settle_rtu_after_cancel();
            request_pdu(0U, (uint16_t)(15U + i), GATEWAY_MKS_UNIT_ID_FIRST,
                        wrapped_pdus[i], wrapped_lengths[i]);
            tick(4U);
            assert(uart_tx_count == 0U && heartbeats == 0U &&
                   last_activity_ms == 0U);
            assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
                   (TEST_FC_READ_WRITE_MULTIPLE_REGISTERS | 0x80U));
            assert(sockets[0].tx[8] == MODBUS_EX_ILLEGAL_DATA_ADDRESS);
        }
    }

    reset();
    settle_rtu_after_cancel();
    request_pdu(0U, 12U, GATEWAY_MKS_UNIT_ID_FIRST, fc23_valid,
                sizeof(fc23_valid));
    tick(GATEWAY_PLC_TIMEOUT_MS - 1U);
    assert(uart_tx_count == 1U && uart_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(uart_tx_length == sizeof(fc23_valid) + 3U);
    assert(memcmp(&uart_tx_frame[1], fc23_valid, sizeof(fc23_valid)) == 0);
    assert(heartbeats == 1U &&
           last_activity_ms == GATEWAY_PLC_TIMEOUT_MS - 1U);

    reset();
    settle_rtu_after_cancel();
    request_pdu(0U, 13U, GATEWAY_MKS_UNIT_ID_FIRST, opaque_pdu,
                sizeof(opaque_pdu));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(uart_tx_count == 0U && heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (opaque_pdu[0] | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);

    reset();
    settle_rtu_after_cancel();
    request_pdu(0U, 14U, GATEWAY_MKS_UNIT_ID_LAST, opaque_pdu,
                sizeof(opaque_pdu));
    tick(4U);
    assert(uart_tx_count == 1U && uart_unit == GATEWAY_MKS_UNIT_ID_LAST);
    assert(uart_tx_length == sizeof(opaque_pdu) + 3U);
    assert(memcmp(&uart_tx_frame[1], opaque_pdu, sizeof(opaque_pdu)) == 0);
    assert(heartbeats == 0U && last_activity_ms == 0U);
    assert(!opaque_tx_reserved);
}

static void test_opaque_reservation_orders_uart_start_before_safe(void)
{
    const uint8_t opaque_pdu[] = {0x41U, 0x33U, 0x77U};

    reset();
    settle_rtu_after_cancel();
    advance_to_timeout_during_opaque_start = true;
    request_pdu(0U, 30U, GATEWAY_MKS_UNIT_ID_FIRST, opaque_pdu,
                sizeof(opaque_pdu));
    tick(GATEWAY_PLC_TIMEOUT_MS - 1U);
    assert(uart_tx_count == 1U && uart_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(uart_tx_length == sizeof(opaque_pdu) + 3U);
    assert(memcmp(&uart_tx_frame[1], opaque_pdu, sizeof(opaque_pdu)) == 0);
    assert(test_now_ms == GATEWAY_PLC_TIMEOUT_MS && !safe_latched);
    assert(!opaque_tx_reserved && heartbeats == 0U && last_activity_ms == 0U);
    simulate_supervisor_timeout_pass();
    assert(safe_latched && field_safe_pending && communication_safe_pending);

    /* A failed UART start releases the reservation too, allowing the next
     * supervisor pass to commit SAFE instead of remaining deferred. */
    reset();
    settle_rtu_after_cancel();
    advance_to_timeout_during_opaque_start = true;
    uart_start_should_fail = true;
    request_pdu(0U, 31U, GATEWAY_MKS_UNIT_ID_FIRST, opaque_pdu,
                sizeof(opaque_pdu));
    tick(GATEWAY_PLC_TIMEOUT_MS - 1U);
    assert(uart_tx_count == 0U && !opaque_tx_reserved);
    assert(heartbeats == 0U && last_activity_ms == 0U);
    assert(sockets[0].sent == 1U && sockets[0].tx[7] ==
           (opaque_pdu[0] | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
    simulate_supervisor_timeout_pass();
    assert(safe_latched && field_safe_pending && communication_safe_pending);
}

static void test_fc21_fc22_remain_opaque_and_non_refreshing(void)
{
    const uint8_t file_record_pdu[] = {
        0x15U, 7U, 6U, 0U, 1U, 0U, 0U, 0U, 1U
    };
    const uint8_t mask_write_pdu[] = {
        0x16U, 0U, 1U, 0xFFU, 0U, 0U, 0xFFU
    };
    const uint8_t *pdus[] = {file_record_pdu, mask_write_pdu};
    const size_t lengths[] = {sizeof(file_record_pdu), sizeof(mask_write_pdu)};

    for (size_t i = 0U; i < 2U; ++i) {
        reset();
        settle_rtu_after_cancel();
        request_pdu(0U, (uint16_t)(40U + i), GATEWAY_MKS_UNIT_ID_FIRST,
                    pdus[i], lengths[i]);
        tick(4U);
        assert(uart_tx_count == 1U &&
               uart_unit == GATEWAY_MKS_UNIT_ID_FIRST);
        assert(uart_tx_length == lengths[i] + 3U);
        assert(memcmp(&uart_tx_frame[1], pdus[i], lengths[i]) == 0);
        assert(heartbeats == 0U && last_activity_ms == 0U);
        assert(!opaque_tx_reserved);
    }
}

static void test_fragmentation_and_pipeline(void)
{
    const uint8_t p[] = {0,9,0,0,0,6,100,4,0,0,0,1};
    reset(); gateway_io_map_set_ai_raw(0,0x1234);
    for (size_t k=0; k<sizeof(p); ++k) {
        append(0,p+k,1); tick((uint32_t)k);
        assert(sockets[0].sent == (k == sizeof(p)-1 ? 1U : 0U));
    }
    assert(sockets[0].tx_length == 11U && sockets[0].tx[8] == 2U);
    assert(sockets[0].tx[9] == 0x12U && sockets[0].tx[10] == 0x34U);
    reset();
    /* More than both the old 256-byte scratch and the server RX capacity. */
    for (uint16_t i=0; i<100; ++i) request(0,i,100);
    for (uint32_t t=0; t<150; ++t) tick(t);
    assert(sockets[0].sent == 100U && sockets[0].closed == 0U);
    for (uint16_t i=0; i<100; ++i) assert(sockets[0].transactions[i] == i);
}
static void test_local_while_remote_times_out(void)
{
    reset(); request(0,10,1); tick(0);
    assert(uart_unit == 1U && sockets[0].sent == 0U);
    request(0,11,100); /* Same stream must retain order behind RTU. */
    request(1,20,100); tick(1);
    assert(sockets[1].sent == 1U && sockets[0].sent == 0U);
    for(uint32_t t=2;t<60;++t) tick(t);
    assert(sockets[0].sent == 2U);
    assert(sockets[0].transactions[0] == 10 && sockets[0].transactions[1] == 11);
}
static void test_slow_peer_does_not_own_bridge(void)
{
    reset(); sockets[0].writable=false; request(0,10,1); tick(0);
    for(uint32_t t=1;t<55;++t) tick(t);
    assert(sockets[0].sent==0 && !modbus_tcp_bridge_busy());
    request(1,20,2); tick(55); assert(uart_unit==2);
    request(2,30,100); tick(56); assert(sockets[2].sent==1);
    sockets[0].writable=true; tick(57);
    assert(sockets[0].sent==1 && sockets[0].transactions[0]==10);
    assert(sockets[0].tx[7]==0x84 && sockets[0].tx[8]==0x0B);
}
static void test_budget_fairness_and_rollover(void)
{
    reset();
    for(uint8_t i=0;i<3;++i) for(uint16_t j=0;j<6;++j) request(i,j,100);
    for(unsigned int k=0;k<30;++k) tick(UINT32_MAX);
    assert(sockets[0].sent+sockets[1].sent+sockets[2].sent==GATEWAY_MODBUS_ADMISSIONS_PER_MS);
    assert(sockets[0].sent && sockets[1].sent && sockets[2].sent);
    for(unsigned int k=0;k<30;++k) tick(0);
    assert(sockets[0].sent+sockets[1].sent+sockets[2].sent==2U*GATEWAY_MODBUS_ADMISSIONS_PER_MS);
}
static void test_generation_discards_old_response(void)
{
    reset(); sockets[0].writable=false; request(0,10,100); tick(0);
    sockets[0].generation++; sockets[0].writable=true;
    request(0,20,100); tick(1);
    assert(sockets[0].sent==1 && sockets[0].transactions[0]==20);
    reset(); request(0,10,1); tick(0);
    sockets[0].generation++; request(0,20,100); tick(1);
    assert(sockets[0].sent==1 && sockets[0].transactions[0]==20);
}
static void test_invalid_headers_and_safe_flush(void)
{
    uint8_t p[]={0,1,0,1,0,6,100,4,0,0,0,1};
    reset(); append(0,p,sizeof(p)); tick(0);
    assert(sockets[0].closed==1 && heartbeats==0);
    reset(); p[3]=0; p[4]=1; p[5]=255; append(0,p,sizeof(p)); tick(0);
    assert(sockets[0].closed==1 && heartbeats==0);
    reset(); sockets[0].writable=false; request(0,1,100); tick(0);
    modbus_tcp_server_enter_safe_state();
    assert(sockets[0].closed==1 && !modbus_tcp_server_control_pending());
    sockets[0].connected=true; sockets[0].writable=true; sockets[0].generation++;
    request(0,2,100); tick(1);
    assert(sockets[0].sent==1 && sockets[0].transactions[0]==2);
}
static void test_elapsed_age_and_calibration(void)
{
    uint16_t hr[GATEWAY_IO_HOLDING_COUNT],ir[GATEWAY_IO_INPUT_COUNT],co,di;
    reset(); gateway_io_map_publish_ai(0,12,72,5);
    gateway_io_map_advance_time(37,37);
    assert(gateway_io_map_snapshot(hr,GATEWAY_IO_HOLDING_COUNT,ir,GATEWAY_IO_INPUT_COUNT,&co,&di));
    assert(ir[83]==37 && ir[84]==65535 && ir[82]==37);
    gateway_io_map_advance_time(UINT32_MAX,65535);
    assert(gateway_io_map_snapshot(hr,GATEWAY_IO_HOLDING_COUNT,ir,GATEWAY_IO_INPUT_COUNT,&co,&di));
    assert(ir[83]==65535);
    gateway_io_map_set_calibration(0,2000000,-10);
    assert(gateway_io_map_apply_calibration(0,100)==190);
    assert(gateway_io_map_apply_calibration(0,1)==0);
}
static void test_write_response_reservation(void)
{
    uint8_t p[]={0,1,0,0,0,6,100,6,0,0,3,232}; /* HR0 = 1000 mV */
    uint8_t out[MODBUS_TCP_ADU_MAX_LENGTH];
    size_t n=0;
    uint16_t hr[GATEWAY_IO_HOLDING_COUNT],ir[GATEWAY_IO_INPUT_COUNT],co,di;
    reset();
    /* A caller without room for a response must not mutate an output. */
    assert(!modbus_tcp_bridge_process_local(p,sizeof(p),out,8,&n));
    assert(gateway_io_map_snapshot(hr,GATEWAY_IO_HOLDING_COUNT,ir,GATEWAY_IO_INPUT_COUNT,&co,&di));
    assert(hr[0]==0);
    sockets[0].writable=false;
    append(0,p,sizeof(p)); p[1]=2; p[10]=7; p[11]=208; /* then 2000 mV */
    append(0,p,sizeof(p)); tick(0);
    for(uint32_t t=1;t<10;++t) tick(t);
    assert(gateway_io_map_snapshot(hr,GATEWAY_IO_HOLDING_COUNT,ir,GATEWAY_IO_INPUT_COUNT,&co,&di));
    assert(hr[0]==1000 && sockets[0].sent==0);
    sockets[0].writable=true; tick(10); tick(11);
    assert(gateway_io_map_snapshot(hr,GATEWAY_IO_HOLDING_COUNT,ir,GATEWAY_IO_INPUT_COUNT,&co,&di));
    assert(hr[0]==2000 && sockets[0].sent==2);
    assert(sockets[0].transactions[0]==1 && sockets[0].transactions[1]==2);
}

static void test_exact_heartbeat_write_is_prioritized(void)
{
    const uint8_t heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U
    };

    reset();
    request(0U, 10U, GATEWAY_IO_UNIT_ID); /* Normal local FC04. */
    request_pdu(1U, 20U, GATEWAY_IO_UNIT_ID, heartbeat, sizeof(heartbeat));
    tick(0U);

    /* The exact HR48 watchdog write takes the first admission opportunity. */
    assert(send_count == 2U && send_order[0] == 1U && send_order[1] == 0U);
    assert(sockets[1].transactions[0] == 20U);
}

static void test_fc06_hr0_uses_normal_bounded_admission(void)
{
    const uint8_t hr0_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0x03U, 0xE8U
    };

    reset();
    request(0U, 10U, GATEWAY_IO_UNIT_ID); /* Normal local FC04. */
    request_pdu(1U, 20U, GATEWAY_IO_UNIT_ID, hr0_write, sizeof(hr0_write));
    tick(0U);
    assert(send_count == 1U && send_order[0] == 0U);

    /* The second call in the same millisecond uses the remaining budget. */
    tick(0U);
    assert(send_count == 2U && send_order[1] == 1U);
}

static void test_malformed_hr48_fc06_does_not_use_priority(void)
{
    const uint8_t malformed_heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U, 0xAAU
    };

    reset();
    request(0U, 10U, GATEWAY_IO_UNIT_ID); /* Normal local FC04. */
    request_pdu(1U, 20U, GATEWAY_IO_UNIT_ID, malformed_heartbeat,
                sizeof(malformed_heartbeat));

    tick(0U);
    assert(send_count == 1U && send_order[0] == 0U);
    tick(0U);
    assert(send_count == 2U && send_order[1] == 1U);
    assert(sockets[1].transactions[0] == 20U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_ILLEGAL_DATA_VALUE);
}

static void test_same_socket_heartbeat_waits_for_remote_owner(void)
{
    const uint8_t heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    reset();
    request(0U, 10U, GATEWAY_MKS_UNIT_ID_FIRST);
    request_pdu(0U, 11U, GATEWAY_IO_UNIT_ID, heartbeat, sizeof(heartbeat));
    tick(0U); /* First frame owns the shared RTU bridge. */
    tick(1U);
    snapshot_holding(holding);
    assert(sockets[0].sent == 0U && holding[48] == 0U);

    /* The local frame runs only after the earlier remote response completes. */
    for (uint32_t now = 2U; now <= 60U; ++now) tick(now);
    assert(sockets[0].sent == 2U);
    assert(sockets[0].transactions[0] == 10U &&
           sockets[0].transactions[1] == 11U);
}

static void test_heartbeat_bypasses_unrelated_rtu_owner(void)
{
    const uint8_t heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0x12U, 0x34U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    reset();
    request(0U, 10U, GATEWAY_MKS_UNIT_ID_FIRST);
    tick(0U);
    request_pdu(1U, 20U, GATEWAY_IO_UNIT_ID, heartbeat, sizeof(heartbeat));
    tick(1U);

    snapshot_holding(holding);
    assert(uart_unit == GATEWAY_MKS_UNIT_ID_FIRST &&
           sockets[1].sent == 1U && holding[48] == 0x1234U);
}

static void test_heartbeat_priority_respects_global_budget(void)
{
    const uint8_t heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0U, 1U
    };

    reset();
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        request_pdu(i, (uint16_t)(10U + i), GATEWAY_IO_UNIT_ID,
                    heartbeat, sizeof(heartbeat));
        request_pdu(i, (uint16_t)(20U + i), GATEWAY_IO_UNIT_ID,
                    heartbeat, sizeof(heartbeat));
    }

    tick(0U);
    assert(send_count == GATEWAY_MODBUS_ADMISSIONS_PER_MS);
    tick(0U);
    assert(send_count == GATEWAY_MODBUS_ADMISSIONS_PER_MS);
    tick(1U);
    assert(send_count == 2U * GATEWAY_MODBUS_ADMISSIONS_PER_MS);
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i)
        assert(sockets[i].sent == 2U);
}

static void write_be16(uint8_t *bytes, uint16_t value)
{
    bytes[0] = (uint8_t)(value >> 8U);
    bytes[1] = (uint8_t)value;
}

static void request_full_input_map(uint8_t socket_index, uint16_t transaction)
{
    const uint8_t pdu[] = {
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 0U,
        (uint8_t)(GATEWAY_IO_INPUT_COUNT >> 8U),
        (uint8_t)GATEWAY_IO_INPUT_COUNT
    };
    request_pdu(socket_index, transaction, GATEWAY_IO_UNIT_ID,
                pdu, sizeof(pdu));
}

static void request_direct_keepalive_command(uint8_t socket_index,
                                             uint16_t transaction,
                                             uint16_t token)
{
    const uint8_t pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER,
        0U, MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS,
        (uint8_t)(token >> 8U), (uint8_t)token
    };
    request_pdu(socket_index, transaction, GATEWAY_IO_UNIT_ID,
                pdu, sizeof(pdu));
}

static void request_unit100_stop(uint8_t socket_index, uint16_t transaction,
                                 uint16_t sequence, uint16_t axis_mask)
{
    uint8_t pdu[32] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, GATEWAY_MOTION_COMMAND_BASE_HR,
        0U, 13U, 26U
    };
    modbus_put_be16(&pdu[6], sequence);
    modbus_put_be16(&pdu[8], 4U);
    modbus_put_be16(&pdu[30], axis_mask);
    request_pdu(socket_index, transaction, GATEWAY_IO_UNIT_ID,
                pdu, sizeof(pdu));
}

static void test_legacy_di_ack_waits_for_distinct_normal_recovery_write(void)
{
    uint8_t motion_write[38] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, GATEWAY_MOTION_COMMAND_BASE_HR,
        0U, GATEWAY_MOTION_COMMAND_WORDS, 32U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    modbus_tcp_admission_snapshot_t snapshot;
    const uint32_t safe_now = 1U + GATEWAY_PLC_TIMEOUT_MS;

    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    sockets[0].connected = false;
    tick(2U);
    test_now_ms = safe_now;
    simulate_supervisor_timeout_pass();
    modbus_tcp_server_enter_safe_state();
    mark_safe_transition_applied();

    sockets[1].connected = true;
    sockets[1].generation++;
    di_stop_latched = true;
    di_stop_ack_allowed = true;
    modbus_put_be16(&motion_write[6], 2U);
    modbus_put_be16(&motion_write[8], 1U);
    modbus_put_be16(&motion_write[36], 7U);

    /* A first motion mailbox write from the new session is still orphaned. */
    request_pdu(1U, 2U, GATEWAY_IO_UNIT_ID,
                motion_write, sizeof(motion_write));
    tick(safe_now + 1U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    snapshot_holding(holding);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 0U);
    assert(di_stop_ack_attempts == 0U && last_activity_ms == 1U &&
           heartbeats == 1U);

    request_direct_keepalive_command(1U, 3U,
                                     MODBUS_TCP_DI_STOP_ACK_TOKEN);
    tick(safe_now + 2U);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(di_stop_ack_attempts == 1U && !di_stop_latched);
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(!snapshot.direct_owner_active && !snapshot.direct_rearm_required);
    assert(safe_latched && safe_transition_applied &&
           last_activity_ms == 1U && heartbeats == 1U);

    /* A delayed duplicate KR cannot recover the lease after the latch is gone. */
    di_stop_ack_allowed = false;
    request_direct_keepalive_command(1U, 4U,
                                     MODBUS_TCP_DI_STOP_ACK_TOKEN);
    tick(safe_now + 3U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(safe_latched && safe_transition_applied &&
           last_activity_ms == 1U && heartbeats == 1U);

    /* Recovery remains the next ordinary PLC write's existing responsibility. */
    {
        const uint8_t write[] = {
            MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 1U
        };
        request_pdu(1U, 5U, GATEWAY_IO_UNIT_ID, write, sizeof(write));
    }
    tick(safe_now + 4U);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && !safe_transition_applied &&
           last_activity_ms == safe_now + 4U && heartbeats == 2U);
}

static void test_di_ack_is_exact_and_denied_during_direct_ownership(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    const uint8_t reserved_fc16[] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS,
        0U, 1U, 2U, 0x12U, 0x34U
    };

    reset();
    di_stop_ack_allowed = true;
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DI_STOP_ACK_TOKEN);
    tick(1U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(di_stop_ack_attempts == 1U && !di_stop_latched);
    assert(last_activity_ms == 0U && heartbeats == 0U);

    /* Neither an unknown FC06 value nor FC16 can alias the HR95 command. */
    request_direct_keepalive_command(0U, 2U, 0x4B53U);
    tick(2U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                reserved_fc16, sizeof(reserved_fc16));
    tick(3U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    snapshot_holding(holding);
    assert(holding[MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS] == 0U);
    assert(last_activity_ms == 0U && heartbeats == 0U);

    reset();
    di_stop_latched = true;
    di_stop_ack_allowed = true;
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    request_direct_keepalive_command(0U, 2U,
                                     MODBUS_TCP_DI_STOP_ACK_TOKEN);
    tick(2U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(di_stop_ack_attempts == 0U && di_stop_latched);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);
}

static void test_safe_monitor_keeps_its_identity_through_kr(void)
{
    const uint8_t kr_adu[] = {
        0U, 3U, 0U, 0U, 0U, 6U, GATEWAY_IO_UNIT_ID,
        MODBUS_FC_WRITE_SINGLE_REGISTER,
        0U, MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS,
        (uint8_t)(MODBUS_TCP_DI_STOP_ACK_TOKEN >> 8U),
        (uint8_t)MODBUS_TCP_DI_STOP_ACK_TOKEN
    };
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 1U
    };
    uint32_t safe_now;

    reset();
    prepare_clean_disarmed_monitor();
    enter_safe_at_lease_boundary();
    safe_now = test_now_ms;
    di_stop_latched = true;
    di_stop_ack_allowed = true;

    append(0U, kr_adu, 5U);
    tick(safe_now + 1U);
    assert(sockets[0].connected && sockets[0].sent == 2U);
    assert(safe_latched && last_activity_ms == 1U &&
           di_stop_ack_attempts == 0U);

    append(0U, &kr_adu[5], sizeof(kr_adu) - 5U);
    tick(safe_now + 2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!di_stop_latched && di_stop_ack_attempts == 1U);
    assert(safe_latched && safe_transition_applied &&
           last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);

    /* KR preserves the clean read-only monitor; an ordinary command still
     * closes this SAFE-bound stream instead of recovering it. */
    request_pdu(0U, 4U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(safe_now + 3U);
    assert(!sockets[0].connected && safe_latched &&
           last_activity_ms == 1U && heartbeats == 1U);
}

static void test_direct_keepalive_requires_explicit_same_session_full_fc04(void)
{
    const uint8_t short_read[] = {
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 0U, 0U, 1U
    };
    const uint8_t partial_map_read[] = {
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 1U,
        (uint8_t)(GATEWAY_IO_INPUT_COUNT >> 8U),
        (uint8_t)GATEWAY_IO_INPUT_COUNT
    };

    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 1U && last_activity_ms == 1U);

    request_full_input_map(1U, 2U);
    tick(2U);
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID, short_read, sizeof(short_read));
    tick(3U);
    request_pdu(0U, 4U, GATEWAY_IO_UNIT_ID,
                partial_map_read, sizeof(partial_map_read));
    tick(4U);
    assert(direct_keepalives == 0U && last_activity_ms == 1U);

    request_full_input_map(0U, 5U);
    tick(5U);
    assert(sockets[0].tx[7] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(direct_keepalives == 1U && last_activity_ms == 5U);

    /* A second session cannot steal a live direct keepalive owner. */
    request_direct_keepalive_command(1U, 6U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(6U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 1U && last_activity_ms == 5U);
}

static void test_direct_keepalive_cannot_revive_expired_safe_lease(void)
{
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(0U);
    assert(heartbeats == 1U && last_activity_ms == 0U);

    test_now_ms = GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    safe_transition_applied = true;
    request_full_input_map(0U, 2U);
    tick(GATEWAY_PLC_TIMEOUT_MS);

    /* The read remains available, but it neither clears SAFE nor restarts the
     * lease after the configured watchdog boundary. */
    assert(sockets[0].tx[7] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && safe_transition_applied);
    assert(direct_keepalives == 0U && last_activity_ms == 0U);

    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(GATEWAY_PLC_TIMEOUT_MS);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(safe_latched && last_activity_ms == 0U && heartbeats == 1U);

    /* SAFE disconnect clears the owner. An explicit unowned KD after the SAFE
     * image is installed releases direct mode without clearing SAFE. */
    modbus_tcp_server_enter_safe_state();
    field_safe_pending = false;
    communication_safe_pending = false;
    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        sockets[i].connected = true;
        sockets[i].generation++;
    }
    request_pdu(0U, 4U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(GATEWAY_PLC_TIMEOUT_MS + 1U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(safe_latched && heartbeats == 1U && last_activity_ms == 0U);

    request_direct_keepalive_command(1U, 4U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(GATEWAY_PLC_TIMEOUT_MS + 2U);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(safe_latched && heartbeats == 1U && last_activity_ms == 0U);

    request_pdu(0U, 5U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(GATEWAY_PLC_TIMEOUT_MS + 3U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && heartbeats == 2U);
    assert(last_activity_ms == GATEWAY_PLC_TIMEOUT_MS + 3U);
}

static void test_direct_keepalive_arm_recovers_only_after_session_clear(void)
{
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    test_now_ms = GATEWAY_PLC_TIMEOUT_MS + 1U;
    simulate_supervisor_timeout_pass();
    safe_transition_applied = true;
    field_safe_pending = false;
    communication_safe_pending = false;
    modbus_tcp_server_enter_safe_state();

    for (uint8_t i = 0U; i < GATEWAY_W5500_MODBUS_SOCKET_COUNT; ++i) {
        sockets[i].connected = true;
        sockets[i].generation++;
    }
    request_direct_keepalive_command(1U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(GATEWAY_PLC_TIMEOUT_MS + 2U);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && heartbeats == 2U);
    assert(last_activity_ms == GATEWAY_PLC_TIMEOUT_MS + 2U);
}

static void test_direct_keepalive_disarm_and_reconnect_clear_owner(void)
{
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    request_direct_keepalive_command(0U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(2U);
    request_full_input_map(1U, 3U);
    tick(3U);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(direct_keepalives == 0U && last_activity_ms == 1U);

    reset();
    request_direct_keepalive_command(0U, 4U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    sockets[0].generation++;
    request_full_input_map(0U, 5U);
    request_direct_keepalive_command(1U, 6U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(2U);
    assert(direct_keepalives == 0U && heartbeats == 1U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(last_activity_ms == 1U);
}

static void test_unowned_direct_disarm_is_nonrenewing_and_safe_neutral(void)
{
    reset();
    test_now_ms = 12U;
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(test_now_ms);
    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 0U && direct_keepalives == 0U &&
           last_activity_ms == 0U);

    reset();
    test_now_ms = 250U;
    last_activity_ms = 0U;
    safe_latched = true;
    safe_transition_applied = true;
    request_direct_keepalive_command(1U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(test_now_ms);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(safe_latched && safe_transition_applied);
    assert(heartbeats == 0U && direct_keepalives == 0U &&
           last_activity_ms == 0U);
}

static void test_direct_owner_rejects_other_writes_but_prioritizes_stop(void)
{
    const uint8_t heartbeat[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 48U, 0U, 0x55U
    };
    uint8_t stop[32] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, GATEWAY_MOTION_COMMAND_BASE_HR,
        0U, 13U, 26U
    };
    uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    write_be16(&stop[6], 1U);  /* New mailbox sequence. */
    write_be16(&stop[8], 4U);  /* STOP. */
    write_be16(&stop[30], 7U); /* Axes 1..3. */

    reset();
    request_direct_keepalive_command(2U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(0U);
    request_pdu(0U, 2U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    request_pdu(1U, 3U, GATEWAY_IO_UNIT_ID, stop, sizeof(stop));
    request_pdu(0U, 4U, GATEWAY_IO_UNIT_ID, heartbeat, sizeof(heartbeat));
    tick(1U);

    /* STOP is selected before other sockets' queued writes, stays under the
     * existing admission cap, and does not renew the owner's lease. */
    assert(send_count == 3U && send_order[1] == 1U);
    assert(sockets[1].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    tick(2U); /* The earlier same-socket write must precede HR48. */
    assert(send_count == 4U && sockets[0].transactions[0] == 2U &&
           sockets[0].transactions[1] == 4U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(heartbeats == 1U && last_activity_ms == 0U);
    {
        modbus_tcp_admission_snapshot_t snapshot;
        modbus_tcp_server_get_admission_snapshot(&snapshot);
        assert(snapshot.admitted_count == 2U && snapshot.denied_count == 2U);
        assert(snapshot.last_denial_reason ==
               MODBUS_TCP_ADMISSION_DENIAL_OWNER_OTHER);
        assert(snapshot.last_denied_function ==
               MODBUS_FC_WRITE_SINGLE_REGISTER);
    }
    snapshot_holding(holding);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 1U);
    assert(holding[GATEWAY_MOTION_COMMAND_CODE_HR] == 4U);
    assert(holding[GATEWAY_MOTION_AXIS_MASK_HR] == 7U);
}

static void test_legacy_stop_is_admitted_during_di_safe_without_lease(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    modbus_tcp_admission_snapshot_t snapshot;

    reset();
    di_stop_latched = true;
    safe_latched = true;
    safe_transition_applied = true;
    request_unit100_stop(0U, 1U, 1U, 1U);
    tick(1U);

    assert(sockets[0].tx[7] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(safe_latched && safe_transition_applied && di_stop_latched);
    assert(last_activity_ms == 0U && heartbeats == 0U &&
           di_stop_ack_attempts == 0U);
    modbus_tcp_server_get_admission_snapshot(&snapshot);
    assert(!snapshot.direct_owner_active && !snapshot.direct_rearm_required);
    snapshot_holding(holding);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 1U &&
           holding[GATEWAY_MOTION_COMMAND_CODE_HR] == 4U &&
           holding[GATEWAY_MOTION_AXIS_MASK_HR] == 1U);

    /* A malformed STOP-shaped mailbox write cannot use the exception. */
    deny_next_activity_admission = true;
    request_unit100_stop(0U, 2U, 2U, 0U);
    tick(2U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(safe_latched && safe_transition_applied && di_stop_latched);
    assert(last_activity_ms == 0U && heartbeats == 0U);
    snapshot_holding(holding);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 1U &&
           holding[GATEWAY_MOTION_AXIS_MASK_HR] == 1U);
}

static void prepare_clean_disarmed_monitor(void)
{
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    request_direct_keepalive_command(0U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 1U && last_activity_ms == 1U);
}

static void enter_safe_at_lease_boundary(void)
{
    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    safe_transition_applied = true;
    field_safe_pending = false;
    communication_safe_pending = false;
}

static void mark_safe_transition_applied(void)
{
    safe_transition_applied = true;
    field_safe_pending = false;
    communication_safe_pending = false;
}

static void test_disarmed_monitor_survives_safe_as_read_only(void)
{
    const uint8_t holding_read[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS, 0U, 0U, 0U, 2U
    };

    reset();
    prepare_clean_disarmed_monitor();
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                holding_read, sizeof(holding_read));
    request_full_input_map(0U, 4U);
    /* These complete reads are queued in the socket manager at the watchdog
     * boundary, before the server has consumed them. */
    enter_safe_at_lease_boundary();

    assert(sockets[0].connected && sockets[1].closed == 1U);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);
    tick(test_now_ms + 1U);
    assert(sockets[0].connected &&
           sockets[0].tx[7] == MODBUS_FC_READ_HOLDING_REGISTERS);
    tick(test_now_ms + 2U);
    assert(sockets[0].connected &&
           sockets[0].tx[7] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);
}

static void test_disarmed_monitor_waits_for_safe_image_before_serving(void)
{
    reset();
    prepare_clean_disarmed_monitor();
    request_full_input_map(0U, 3U);

    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    assert(sockets[0].connected && sockets[0].sent == 2U);

    /* The retained transport does not expose monitoring data until the SAFE
     * image has actually been applied by the supervisor. */
    tick(test_now_ms + 1U);
    assert(sockets[0].connected && sockets[0].sent == 2U);
    assert(safe_latched && !safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);

    mark_safe_transition_applied();
    {
        modbus_tcp_admission_snapshot_t snapshot;
        modbus_tcp_server_get_admission_snapshot(&snapshot);
        assert(snapshot.safe_applied);
    }
    tick(test_now_ms + 2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);
}

static void test_unowned_kd_does_not_retain_a_monitor_session_at_safe(void)
{
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(1U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(heartbeats == 0U && direct_keepalives == 0U &&
           last_activity_ms == 0U);

    test_now_ms = GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 0U && heartbeats == 0U);
}

static void test_orphan_kd_monitor_reads_are_safe_and_nonrenewing(void)
{
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };
    uint32_t rearm_ms;
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    mark_safe_transition_applied();

    /* A fresh session may explicitly release an orphaned direct lease after
     * SAFE is installed. That session can then monitor read-only. */
    sockets[1].generation++;
    sockets[1].connected = true;
    request_direct_keepalive_command(1U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(test_now_ms + 1U);
    assert(sockets[1].connected && sockets[1].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    request_full_input_map(1U, 3U);
    tick(test_now_ms + 2U);
    assert(sockets[1].connected && sockets[1].tx[7] ==
           MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);

    /* The same monitor generation can explicitly rearm after SAFE. */
    request_direct_keepalive_command(1U, 4U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    rearm_ms = test_now_ms + 3U;
    tick(rearm_ms);
    assert(sockets[1].connected && sockets[1].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && !safe_transition_applied);
    assert(last_activity_ms == rearm_ms && heartbeats == 2U);

    sockets[0].connected = true;
    sockets[0].generation++;
    request_pdu(0U, 5U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(rearm_ms + 1U);
    assert(sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(last_activity_ms == rearm_ms && heartbeats == 2U);
}

static void test_safe_monitor_rearm_is_exact_and_admission_gated(void)
{
    const uint8_t ka_adu[] = {
        0U, 5U, 0U, 0U, 0U, 6U, GATEWAY_IO_UNIT_ID,
        MODBUS_FC_WRITE_SINGLE_REGISTER,
        0U, MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS,
        (uint8_t)(MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN >> 8U),
        (uint8_t)MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN
    };
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };
    uint32_t safe_now;

    reset();
    prepare_clean_disarmed_monitor();
    enter_safe_at_lease_boundary();
    safe_now = test_now_ms;

    /* A denied explicit KA returns BUSY while keeping SAFE and the read-only
     * monitor marker intact; a subsequent read still works without renewal. */
    deny_next_activity_admission = true;
    request_direct_keepalive_command(0U, 3U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(safe_now + 1U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[0].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);
    assert(direct_arm_attempts == 2U);
    request_full_input_map(0U, 4U);
    tick(safe_now + 2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && last_activity_ms == 1U);

    /* A valid KA may itself arrive fragmented after the boundary. It binds
     * this generation only after the normal application admission succeeds. */
    append(0U, ka_adu, 5U);
    tick(safe_now + 3U);
    assert(sockets[0].connected && sockets[0].sent == 4U);
    assert(safe_latched && safe_transition_applied);
    assert(direct_arm_attempts == 2U);
    append(0U, &ka_adu[5], sizeof(ka_adu) - 5U);
    tick(safe_now + 4U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && !safe_transition_applied);
    assert(last_activity_ms == safe_now + 4U && heartbeats == 2U);

    /* The accepted KA bound its owner identity to this generation. */
    sockets[1].connected = true;
    sockets[1].generation++;
    request_pdu(1U, 6U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(safe_now + 5U);
    assert(sockets[1].tx[7] ==
           (MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(sockets[1].tx[8] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(last_activity_ms == safe_now + 4U && heartbeats == 2U);
    assert(direct_arm_attempts == 3U);
}

static void test_safe_boundary_rejects_queued_ka(void)
{
    reset();
    prepare_clean_disarmed_monitor();
    request_direct_keepalive_command(0U, 3U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);
}

static void test_safe_monitor_rejects_complete_ka_before_safe_application(void)
{
    reset();
    prepare_clean_disarmed_monitor();
    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();

    /* A complete KA arriving after the boundary but before application is
     * rejected and cannot be replayed into a later SAFE-recovery admission. */
    request_direct_keepalive_command(0U, 3U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(test_now_ms + 1U);
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && !safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U &&
           direct_keepalives == 0U);

    mark_safe_transition_applied();
    tick(test_now_ms + 2U);
    assert(safe_latched && safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U);
}

static void test_safe_monitor_fragment_can_complete_after_application(void)
{
    const uint8_t ka_adu[] = {
        0U, 7U, 0U, 0U, 0U, 6U, GATEWAY_IO_UNIT_ID,
        MODBUS_FC_WRITE_SINGLE_REGISTER,
        0U, MODBUS_TCP_DIRECT_KEEPALIVE_HR_ADDRESS,
        (uint8_t)(MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN >> 8U),
        (uint8_t)MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN
    };
    uint32_t safe_now;

    reset();
    prepare_clean_disarmed_monitor();
    test_now_ms = 1U + GATEWAY_PLC_TIMEOUT_MS;
    simulate_supervisor_timeout_pass();
    assert(safe_latched && communication_safe_pending);
    modbus_tcp_server_enter_safe_state();
    safe_now = test_now_ms;

    /* An incomplete MBAP prefix can remain buffered while SAFE is pending.
     * Its exact KA is admitted only when the remaining bytes arrive after
     * the SAFE image is installed. */
    append(0U, ka_adu, 5U);
    tick(safe_now + 1U);
    assert(sockets[0].connected && sockets[0].sent == 2U);
    assert(safe_latched && !safe_transition_applied);
    assert(last_activity_ms == 1U && heartbeats == 1U);

    mark_safe_transition_applied();
    append(0U, &ka_adu[5], sizeof(ka_adu) - 5U);
    tick(safe_now + 2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(!safe_latched && !safe_transition_applied);
    assert(last_activity_ms == safe_now + 2U && heartbeats == 2U);
}

static void test_safe_transition_closes_queued_command_and_partial_stream(void)
{
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };
    const uint8_t full_read[] = {
        0U, 9U, 0U, 0U, 0U, 6U, GATEWAY_IO_UNIT_ID,
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 0U, 0U, 1U
    };

    reset();
    prepare_clean_disarmed_monitor();
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    enter_safe_at_lease_boundary();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);

    reset();
    prepare_clean_disarmed_monitor();
    append(0U, full_read, 4U); /* Partial MBAP header is ambiguous. */
    enter_safe_at_lease_boundary();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);
}

static void test_safe_transition_closes_staged_or_inflight_read_response(void)
{
    reset();
    prepare_clean_disarmed_monitor();
    sockets[0].writable = false;
    request_full_input_map(0U, 3U);
    tick(3U); /* Response is staged in the server TX buffer. */
    enter_safe_at_lease_boundary();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);

    reset();
    prepare_clean_disarmed_monitor();
    hold_transport_tx_pending = true;
    request_full_input_map(0U, 3U);
    tick(3U); /* Response has moved to the W5500 transport queue. */
    assert(sockets[0].tx_pending);
    enter_safe_at_lease_boundary();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);
}

static void test_safe_transition_preserves_only_the_exact_kd_echo(void)
{
    reset();
    request_direct_keepalive_command(0U, 1U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_ARM_TOKEN);
    tick(1U);
    hold_transport_tx_pending = true;
    request_direct_keepalive_command(0U, 2U,
                                     MODBUS_TCP_DIRECT_KEEPALIVE_DISARM_TOKEN);
    tick(2U); /* Leave only the exact KD echo in the transport queue. */
    assert(sockets[0].sent == 2U && sockets[0].tx_pending);

    enter_safe_at_lease_boundary();
    assert(sockets[0].connected && sockets[0].closed == 0U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);

    sockets[0].tx_pending = false; /* Model completion of the KD echo. */
    hold_transport_tx_pending = false;
    tick(test_now_ms + 1U);
    assert(sockets[0].connected && sockets[0].sent == 2U);
    assert(sockets[0].transactions[1] == 2U &&
           sockets[0].tx[7] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    request_full_input_map(0U, 3U);
    tick(test_now_ms + 2U);
    assert(sockets[0].connected && sockets[0].tx[7] ==
           MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);
}

static void test_safe_monitor_reassembles_allowed_fragments_and_rejects_commands(void)
{
    const uint8_t full_read[] = {
        0U, 9U, 0U, 0U, 0U, 6U, GATEWAY_IO_UNIT_ID,
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 0U, 0U, 1U
    };
    const uint8_t ordinary_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0U, 0U, 0U, 0x77U
    };

    reset();
    prepare_clean_disarmed_monitor();
    enter_safe_at_lease_boundary();
    append(0U, full_read, 5U); /* A split MBAP header must remain buffered. */
    tick(test_now_ms + 1U);
    assert(sockets[0].connected && sockets[0].closed == 0U);
    assert(sockets[0].sent == 2U);
    append(0U, &full_read[5], sizeof(full_read) - 5U);
    tick(test_now_ms + 1U);
    assert(sockets[0].connected &&
           sockets[0].tx[7] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);

    reset();
    prepare_clean_disarmed_monitor();
    enter_safe_at_lease_boundary();
    request_pdu(0U, 3U, GATEWAY_IO_UNIT_ID,
                ordinary_write, sizeof(ordinary_write));
    tick(test_now_ms + 1U);
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);

    reset();
    prepare_clean_disarmed_monitor();
    sockets[0].generation++;
    enter_safe_at_lease_boundary();
    assert(!sockets[0].connected && sockets[0].closed == 1U);
    assert(safe_latched && last_activity_ms == 1U && heartbeats == 1U);
}

int main(void)
{
    test_admission_diagnostics_capture_decisions_without_mutating_owner();
    test_orphaned_write_denial_is_distinct_from_socket_failure();
    test_read_only_requests_do_not_refresh_watchdog();
    test_local_timing_metadata_follows_fc03_fc04_fc06_response();
    test_queue_failure_is_handed_off_without_uart_print();
    test_admission_warning_is_queued_after_response_slot_wait();
    test_periodic_gap_and_safe_logs_are_queued();
    test_summary_queue_full_drops_without_stalling_diagnostics();
    test_local_cyclic_writes_refresh_only_on_success();
    test_tag_owner_is_generation_bound_and_nonrenewing();
    test_tag_revision_wrap_uses_half_range_ordering();
    test_capture_window_busy_does_not_consume_stream_revision();
    test_tag_clear_rotates_session_and_safe_revision_probe();
    test_remote_write_admission_heartbeat_is_preserved();
    test_local_lease_boundary_and_safe_recovery();
    test_read_only_freshness_gate_does_not_recover_safe();
    test_reads_and_invalid_writes_do_not_refresh();
    test_remote_stale_and_malformed_writes_stop_before_uart();
    test_fragmentation_and_pipeline();
    test_local_while_remote_times_out();
    test_slow_peer_does_not_own_bridge();
    test_budget_fairness_and_rollover();
    test_generation_discards_old_response();
    test_invalid_headers_and_safe_flush();
    test_elapsed_age_and_calibration();
    test_write_response_reservation();
    test_exact_heartbeat_write_is_prioritized();
    test_fc06_hr0_uses_normal_bounded_admission();
    test_malformed_hr48_fc06_does_not_use_priority();
    test_same_socket_heartbeat_waits_for_remote_owner();
    test_heartbeat_bypasses_unrelated_rtu_owner();
    test_heartbeat_priority_respects_global_budget();
    test_remote_fc23_and_opaque_admission();
    test_opaque_reservation_orders_uart_start_before_safe();
    test_fc21_fc22_remain_opaque_and_non_refreshing();
    test_remote_safety_rejection_does_not_transmit_write();
    test_direct_keepalive_requires_explicit_same_session_full_fc04();
    test_legacy_di_ack_waits_for_distinct_normal_recovery_write();
    test_di_ack_is_exact_and_denied_during_direct_ownership();
    test_safe_monitor_keeps_its_identity_through_kr();
    test_direct_keepalive_cannot_revive_expired_safe_lease();
    test_direct_keepalive_arm_recovers_only_after_session_clear();
    test_direct_keepalive_disarm_and_reconnect_clear_owner();
    test_unowned_direct_disarm_is_nonrenewing_and_safe_neutral();
    test_direct_owner_rejects_other_writes_but_prioritizes_stop();
    test_legacy_stop_is_admitted_during_di_safe_without_lease();
    test_disarmed_monitor_survives_safe_as_read_only();
    test_disarmed_monitor_waits_for_safe_image_before_serving();
    test_unowned_kd_does_not_retain_a_monitor_session_at_safe();
    test_orphan_kd_monitor_reads_are_safe_and_nonrenewing();
    test_safe_monitor_rearm_is_exact_and_admission_gated();
    test_safe_boundary_rejects_queued_ka();
    test_safe_monitor_rejects_complete_ka_before_safe_application();
    test_safe_monitor_fragment_can_complete_after_application();
    test_safe_transition_closes_queued_command_and_partial_stream();
    test_safe_transition_closes_staged_or_inflight_read_response();
    test_safe_transition_preserves_only_the_exact_kd_echo();
    test_safe_monitor_reassembles_allowed_fragments_and_rejects_commands();
    puts("PASS: watchdog lease boundary/recovery, FC01..04 non-refresh forwarding, FC23 validation/admission, opaque vendor reservation/transparent forwarding, FC21/FC22 non-refresh, UART-start/SAFE ordering and reservation release, remote safety rejection, local writes and tag ownership, stream fragmentation, 100-frame pipeline, RTU isolation, slow peer, fairness, rollover, reconnect, safe flush, ages, calibration, exact HR48 priority/order, HR0 bounded admission, exact HR95 DI ACK/orphan recovery/monitor retention, legacy SAFE STOP admission without lease renewal, malformed HR48 rejection, unrelated RTU bypass, heartbeat budget");
    return 0;
}
#endif
