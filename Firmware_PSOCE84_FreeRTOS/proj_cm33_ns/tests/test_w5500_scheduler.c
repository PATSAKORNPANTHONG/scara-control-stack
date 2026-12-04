/* White-box arbiter tests: real manager state logic, no physical SPI/reset. */
#ifdef W5500_SCHEDULER_TEST
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "gateway_rtos.h"
int w5500_scheduler_capture_printf(const char *format, ...);
#define printf w5500_scheduler_capture_printf
#include "../devices/ethernet/w5500_manager.c"
#undef printf

static unsigned int transfers;
static bool reset_asserted;
#define CAPTURE_LIMIT (32U)
#define DIAGNOSTIC_CAPTURE_SIZE (4096U)
static char diagnostic_output[DIAGNOSTIC_CAPTURE_SIZE];
static size_t diagnostic_output_length;
static gateway_timing_diagnostic_queue_t timing_diagnostic_queue;
static gateway_spi_diagnostics_t test_spi_diagnostics;
typedef struct {
    uint8_t bsb;
    uint16_t address;
    size_t payload_length;
    uint8_t payload[IO_BUFFER_SIZE];
} spi_capture_t;
static spi_capture_t captures[CAPTURE_LIMIT];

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

uint32_t gateway_rtos_now_ms(void) { return 0U; }

int w5500_scheduler_capture_printf(const char *format, ...)
{
    va_list args;
    size_t available = sizeof(diagnostic_output) - diagnostic_output_length;
    int written;

    if (available == 0U) return 0;
    va_start(args, format);
    written = vsnprintf(&diagnostic_output[diagnostic_output_length],
                        available, format, args);
    va_end(args);
    if (written > 0) {
        diagnostic_output_length += (size_t)written < available
                                       ? (size_t)written : available - 1U;
    }
    return written;
}

static void clear_diagnostic_output(void)
{
    diagnostic_output[0] = '\0';
    diagnostic_output_length = 0U;
}

static void assert_timing_record_is_not_printed_in_manager(void)
{
    assert(strstr(diagnostic_output, "[W5500_TX]") == NULL);
    assert(strstr(diagnostic_output, "[GATEWAY_TIMING]") == NULL);
}

static void assert_active_failure_is_not_printed_in_manager(void)
{
    assert(strstr(diagnostic_output, "[W5500] restart") == NULL);
    assert(strstr(diagnostic_output, "[W5500] SPI stats") == NULL);
    assert(strstr(diagnostic_output, "[W5500] SPI timeout") == NULL);
    assert(strstr(diagnostic_output, "[W5500] socket") == NULL);
}

void board_w5500_set_reset(bool asserted) { reset_asserted = asserted; }
void gateway_spi_bus_tick(uint32_t now) { (void)now; }
void gateway_spi_bus_get_diagnostics(gateway_spi_diagnostics_t *diagnostics)
{ if (diagnostics != NULL) *diagnostics = test_spi_diagnostics; }
uint32_t gateway_spi_bus_clock_hz(void) { return 8000000U; }
gateway_spi_result_t gateway_spi_bus_take_result(void)
{ return GATEWAY_SPI_RESULT_NONE; }
bool gateway_spi_bus_start_transfer(uint8_t *tx, uint8_t *rx, size_t n,
                                     uint32_t now)
{
    (void)rx;
    (void)now;
    if (transfers < CAPTURE_LIMIT && tx != NULL && n >= 3U) {
        spi_capture_t *capture = &captures[transfers];
        capture->bsb = (uint8_t)(tx[2] >> 3U);
        capture->address = (uint16_t)(((uint16_t)tx[0] << 8U) | tx[1]);
        capture->payload_length = n - 3U;
        if (capture->payload_length > sizeof(capture->payload))
            capture->payload_length = sizeof(capture->payload);
        memcpy(capture->payload, &tx[3], capture->payload_length);
    }
    transfers++;
    return true;
}

static void setup(void)
{
    memset(&timing_diagnostic_queue, 0, sizeof(timing_diagnostic_queue));
    memset(&test_spi_diagnostics, 0, sizeof(test_spi_diagnostics));
    w5500_manager_init();
    reset_socket_contexts(); /* Simulate completed manager startup. */
    manager_state = M_RUN;
    transfers = 0;
    memset(captures, 0, sizeof(captures));
    phy_link = false;
    for (uint8_t i=0; i<GATEWAY_W5500_SOCKET_COUNT; ++i) {
        sockets[i].state = S_STATUS_START;
        sockets[i].next_status_ms = 100;
    }
}

static gateway_timing_diagnostic_t pop_timing_diagnostic(
    gateway_diag_event_t expected_event)
{
    gateway_timing_diagnostic_t record;
    assert(gateway_timing_diagnostic_queue_pop(&timing_diagnostic_queue,
                                                &record));
    assert(record.event == (uint8_t)expected_event);
    return record;
}

static void complete_socket_spi(uint8_t index, uint32_t now_ms)
{
    assert(operation_pending);
    operation_pending = false;
    operation_owner = OWNER_NONE;
    socket_step(index, now_ms, true);
}

static void complete_socket_read(uint8_t index, uint32_t now_ms,
                                 const uint8_t *payload, size_t length)
{
    assert(operation_pending && operation_is_read);
    assert(read_destination != NULL && operation_length == length);
    memcpy(read_destination, payload, length);
    operation_pending = false;
    operation_owner = OWNER_NONE;
    socket_step(index, now_ms, true);
}

static void drive_reply_to_cr_send(uint32_t cr_send_done_ms)
{
    static const uint8_t response[] = {
        0x12U, 0x34U, 0x00U, 0x00U, 0x00U, 0x05U,
        0x01U, 0x03U, 0x02U, 0x00U, 0x01U
    };
    socket_context_t *socket;

    setup();
    clear_diagnostic_output();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write(0U, response, sizeof(response)));
    socket = &sockets[0];
    socket->state = S_TX_BUF1_START;
    socket_step(0U, 100U, false);
    assert(socket->tx_diag_staged && socket->tx_diag_stage_start_ms == 100U);
    complete_socket_spi(0U, 101U);

    socket_step(0U, 102U, false);
    assert(socket->state == S_TX_WR_SET_WAIT);
    complete_socket_spi(0U, 103U);
    assert(socket->tx_diag_committed && socket->tx_diag_commit_ms == 103U);
    assert(socket->action == ACTION_SEND &&
           socket->state == S_COMMAND_WRITE_WAIT);
    complete_socket_spi(0U, cr_send_done_ms);
    assert(socket->tx_diag_cr_send_done &&
           socket->tx_diag_cr_send_ms == cr_send_done_ms);

    /* Complete the CR_SEND clear poll so the next operation reads Sn_IR. */
    socket_step(0U, cr_send_done_ms + 1U, false);
    assert(socket->state == S_COMMAND_POLL_WAIT);
    socket->reg[0] = 0U;
    complete_socket_spi(0U, cr_send_done_ms + 2U);
    assert(socket->state == S_TX_IR_START);
}

static void check_send_ok_diagnostic(uint32_t send_ok_ms, bool expected_log)
{
    socket_context_t *socket;

    drive_reply_to_cr_send(105U);
    socket = &sockets[0];
    socket_step(0U, 108U, false);
    assert(socket->state == S_TX_IR_WAIT);
    socket->reg[0] = IR_SEND_OK;
    clear_diagnostic_output();
    complete_socket_spi(0U, send_ok_ms);
    if (expected_log) {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_SEND_OK);
        assert(record.socket_index == 0U && record.transaction_id == 0x1234U);
        assert(record.unit_id == 1U && record.function_code == 3U);
        assert(record.observed_ms == 126U);
        assert(record.frame_complete_to_dispatch_ms == -1 &&
               record.dispatch_to_ready_ms == -1);
        assert(record.stage_to_commit_ms == 3 &&
               record.commit_to_cr_send_ms == 2 &&
               record.cr_send_to_observation_ms == 21);
        assert_timing_record_is_not_printed_in_manager();
    } else {
        assert(timing_diagnostic_queue.count == 0U);
        assert_timing_record_is_not_printed_in_manager();
    }
}

static void check_send_timeout_diagnostic(void)
{
    socket_context_t *socket;

    drive_reply_to_cr_send(105U);
    socket = &sockets[0];
    socket_step(0U, 108U, false);
    assert(socket->state == S_TX_IR_WAIT);
    socket->reg[0] = IR_TIMEOUT;
    clear_diagnostic_output();
    complete_socket_spi(0U, 126U);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_SEND_TIMEOUT);
        assert(record.socket_index == 0U && record.transaction_id == 0x1234U);
        assert(record.observed_ms == 126U &&
               record.cr_send_to_observation_ms == 21);
        assert_timing_record_is_not_printed_in_manager();
    }
}

static void check_active_failure_records_are_deferred(void)
{
    gateway_timing_diagnostic_t record;
    socket_context_t *socket;

    setup();
    clear_diagnostic_output();
    active_socket = 0U;
    socket = &sockets[0];
    socket->action = ACTION_SEND;
    socket->state = S_COMMAND_POLL_START;
    socket->deadline_ms = 100U;
    socket->command_write_done_ms = 80U;
    socket->command_poll_count = 2U;
    socket->command_last_cr = CR_SEND;
    socket->reg[0] = 0xA5U;
    socket->tx_pending = true;
    socket->tx_length = 11U;
    socket->rx_length = 2U;
    socket->rx_pending_length = 3U;
    operation_pending = true;
    operation_owner = OWNER_SOCKET;
    operation_length = 1U;
    version = 0x04U;
    spi_tx[0] = 0x00U;
    spi_tx[1] = 0x02U;
    spi_tx[2] = 0x08U;
    restart_manager(W5500_RESTART_COMMAND_TIMEOUT, 123U);

    record = pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_RESTART);
    assert(record.observed_ms == 123U && record.socket_index == 0U);
    assert(record.detail_a == W5500_RESTART_COMMAND_TIMEOUT &&
           record.detail_b == 1U && record.detail_c == 100U &&
           record.detail_d == 23U && record.detail_e == 43U);
    assert(record.detail_manager_state == M_RUN &&
           record.detail_socket_state == S_COMMAND_POLL_START &&
           record.detail_action == ACTION_SEND && record.transaction_id == 0U);
    assert(record.detail_tid == 2U && record.detail_socket == CR_SEND &&
           record.detail_unit == 0xA5U && record.detail_function == 1U);
    assert(record.detail_f == 11U && record.detail_g == 2U &&
           record.detail_h == 3U && record.detail_local_tid == 1U);
    assert(record.detail_previous_function == 1U &&
           record.detail_local_tx_valid == OWNER_SOCKET &&
           record.detail_spi_byte0 == 0U && record.detail_spi_byte1 == 2U &&
           record.detail_spi_byte2 == 8U && record.detail_local_socket == 4U);
    record = pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_SPI_STATS);
    assert(record.observed_ms == 123U);
    assert(timing_diagnostic_queue.count == 0U);
    assert_active_failure_is_not_printed_in_manager();
    assert(manager_state == M_RESET_LOW && reset_asserted);

    setup();
    clear_diagnostic_output();
    active_socket = 0U;
    socket = &sockets[0];
    socket->action = ACTION_RECEIVE;
    socket->state = S_TX_BUF1_WAIT;
    socket->tx_pending = true;
    socket->tx_length = 9U;
    spi_tx[0] = 0x00U;
    spi_tx[1] = 0x02U;
    spi_tx[2] = 0x08U;
    restart_manager(W5500_RESTART_SPI_ERROR, 150U);
    record = pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_RESTART);
    assert(record.detail_a == W5500_RESTART_SPI_ERROR &&
           record.detail_socket_state == S_TX_BUF1_WAIT &&
           record.detail_action == ACTION_RECEIVE &&
           record.detail_function == 1U && record.detail_f == 9U &&
           record.detail_spi_byte0 == 0U && record.detail_spi_byte1 == 2U &&
           record.detail_spi_byte2 == 8U);
    (void)pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_SPI_STATS);
    assert_active_failure_is_not_printed_in_manager();

    setup();
    clear_diagnostic_output();
    active_socket = 0U;
    sockets[0].action = ACTION_SEND;
    test_spi_diagnostics.last_timeout_bsb = 3U;
    test_spi_diagnostics.last_timeout_address = 0x0026U;
    test_spi_diagnostics.last_timeout_write = 0U;
    test_spi_diagnostics.last_timeout_length = 2U;
    test_spi_diagnostics.last_timeout_elapsed_ms = 17U;
    test_spi_diagnostics.last_timeout_dma = 1U;
    test_spi_diagnostics.last_timeout_transfer_event = 0x22U;
    test_spi_diagnostics.last_timeout_transfer_status = 0x33U;
    restart_manager(W5500_RESTART_SPI_TIMEOUT, 200U);
    (void)pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_RESTART);
    (void)pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_SPI_STATS);
    record = pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_SPI_TIMEOUT);
    assert(record.socket_index == 0U && record.observed_ms == 200U);
    assert(record.detail_a == 3U && record.detail_b == 0x0026U &&
           record.detail_c == 0U && record.detail_d == 2U &&
           record.detail_e == 17U && record.detail_f == 8000000U &&
           record.detail_g == 1U);
    assert(record.detail_j == 0x22U && record.detail_k == 0x33U);
    assert_active_failure_is_not_printed_in_manager();

    {
        static const char *const reasons[] = {
            "SEND_DEADLINE", "SEND_TIMEOUT", "PEER_CLOSE_WAIT",
            "MALFORMED_STREAM", "MODBUS_IDLE_TIMEOUT", "UNEXPECTED_REASON"
        };
        static const uint32_t codes[] = {
            GATEWAY_W5500_CLOSE_SEND_DEADLINE,
            GATEWAY_W5500_CLOSE_SEND_TIMEOUT,
            GATEWAY_W5500_CLOSE_PEER,
            GATEWAY_W5500_CLOSE_MALFORMED_STREAM,
            GATEWAY_W5500_CLOSE_MODBUS_IDLE_TIMEOUT,
            GATEWAY_W5500_CLOSE_OTHER
        };
        for (size_t i = 0U; i < sizeof(reasons) / sizeof(reasons[0]); ++i) {
            setup();
            clear_diagnostic_output();
            force_close(0U, reasons[i], ACTION_CLOSE_REOPEN, 300U + (uint32_t)i);
            record = pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_CLOSE);
            assert(record.socket_index == 0U &&
                   record.observed_ms == 300U + (uint32_t)i &&
                   record.detail_a == codes[i]);
            assert(operation_pending && captures[0].address == Sn_CR &&
                   captures[0].payload[0] == CR_CLOSE);
            assert_active_failure_is_not_printed_in_manager();
        }
    }

    setup();
    clear_diagnostic_output();
    {
        gateway_timing_diagnostic_t filler;
        memset(&filler, 0, sizeof(filler));
        for (uint8_t i = 0U; i < GATEWAY_TIMING_DIAG_QUEUE_CAPACITY; ++i)
            assert(gateway_timing_diagnostic_queue_push(
                &timing_diagnostic_queue, &filler));
        force_close(0U, "MODBUS_IDLE_TIMEOUT", ACTION_CLOSE_REOPEN, 400U);
        assert(timing_diagnostic_queue.count ==
               GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
        assert(gateway_rtos_timing_diagnostic_dropped() == 1U);
        assert(operation_pending && captures[0].address == Sn_CR &&
               captures[0].payload[0] == CR_CLOSE);
        assert_active_failure_is_not_printed_in_manager();
    }
}

static void check_response_ready_timing_handoff(void)
{
    static const uint8_t response[] = {
        0x00U, 0x24U, 0x00U, 0x00U, 0x00U, 0x05U,
        100U, MODBUS_FC_READ_HOLDING_REGISTERS, 0x02U, 0x00U, 0x01U
    };
    const w5500_tx_timing_t timing = {90U, 94U, 95U};
    socket_context_t *socket;

    setup();
    clear_diagnostic_output();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write_timed(0U, response, sizeof(response),
                                            &timing));
    socket = &sockets[0];
    assert(socket->tx_diag_timing_valid &&
           socket->tx_diag_frame_complete_ms == 90U &&
           socket->tx_diag_dispatch_ms == 94U &&
           socket->tx_diag_response_ready_ms == 95U);
    assert(timing_diagnostic_queue.count == 0U);
    assert_timing_record_is_not_printed_in_manager();

    socket->state = S_TX_BUF1_START;
    socket_step(0U, 100U, false);
    complete_socket_spi(0U, 101U);
    socket_step(0U, 102U, false);
    complete_socket_spi(0U, 103U);
    complete_socket_spi(0U, 105U);
    socket_step(0U, 106U, false);
    socket->reg[0] = 0U;
    complete_socket_spi(0U, 107U);
    socket_step(0U, 108U, false);
    assert(socket->state == S_TX_IR_WAIT);
    socket->reg[0] = IR_SEND_OK;
    clear_diagnostic_output();
    complete_socket_spi(0U, 126U);

    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_SEND_OK);
        assert(record.socket_index == 0U && record.transaction_id == 0x24U);
        assert(record.unit_id == 100U && record.function_code == 3U);
        assert(record.frame_complete_to_dispatch_ms == 4 &&
               record.dispatch_to_ready_ms == 1);
        assert(record.ready_to_stage_ms == 5 &&
               record.stage_to_commit_ms == 3);
        assert(record.commit_to_cr_send_ms == 2 &&
               record.cr_send_to_observation_ms == 21);
        assert(record.ready_to_observation_ms == 31 &&
               record.frame_complete_to_observation_ms == 36);
        assert((record.stage_flags & GATEWAY_TIMING_DIAG_TX_STAGE_VALID) != 0U &&
               (record.stage_flags & GATEWAY_TIMING_DIAG_TX_COMMIT_VALID) != 0U &&
               (record.stage_flags & GATEWAY_TIMING_DIAG_CR_SEND_VALID) != 0U);
        assert_timing_record_is_not_printed_in_manager();
    }

    setup();
    clear_diagnostic_output();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write(0U, response, sizeof(response)));
    assert(!sockets[0].tx_diag_timing_valid);
    log_tx_diagnostic(0U, GATEWAY_DIAG_EVENT_PEER_CLOSE, 130U);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_PEER_CLOSE);
        assert(record.frame_complete_to_dispatch_ms == -1 &&
               record.dispatch_to_ready_ms == -1);
        assert_timing_record_is_not_printed_in_manager();
    }
}

static void check_timed_trace_exact_threshold_is_quiet(void)
{
    static const uint8_t response[] = {
        0x00U, 0x24U, 0x00U, 0x00U, 0x00U, 0x05U,
        100U, MODBUS_FC_READ_INPUT_REGISTERS, 0x02U, 0x00U, 0x01U
    };
    const w5500_tx_timing_t timing = {90U, 94U, 95U};
    socket_context_t *socket;

    setup();
    clear_diagnostic_output();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write_timed(0U, response, sizeof(response),
                                            &timing));
    socket = &sockets[0];
    socket->state = S_TX_BUF1_START;
    socket_step(0U, 100U, false);
    complete_socket_spi(0U, 101U);
    socket_step(0U, 102U, false);
    complete_socket_spi(0U, 103U);
    complete_socket_spi(0U, 105U);
    socket_step(0U, 106U, false);
    socket->reg[0] = 0U;
    complete_socket_spi(0U, 107U);
    socket_step(0U, 108U, false);
    socket->reg[0] = IR_SEND_OK;
    clear_diagnostic_output();
    complete_socket_spi(0U, 110U); /* 20 ms from frame observation. */
    assert(timing_diagnostic_queue.count == 0U);
    assert_timing_record_is_not_printed_in_manager();
}

static void check_peer_close_diagnostic(void)
{
    socket_context_t *socket;

    drive_reply_to_cr_send(105U);
    socket = &sockets[0];
    socket->state = S_STATUS_WAIT;
    socket->reg[0] = SR_CLOSE_WAIT;
    clear_diagnostic_output();
    socket_step(0U, 130U, true);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_PEER_CLOSE);
        assert(record.socket_index == 0U && record.transaction_id == 0x1234U);
        assert(record.observed_ms == 130U &&
               record.cr_send_to_observation_ms == 25);
        assert_timing_record_is_not_printed_in_manager();
    }
}

static void check_timing_queue_is_bounded_and_drops_without_logging(void)
{
    gateway_timing_diagnostic_t filler;
    setup();
    memset(&filler, 0, sizeof(filler));
    for (uint8_t i = 0U; i < GATEWAY_TIMING_DIAG_QUEUE_CAPACITY; ++i) {
        filler.transaction_id = i;
        assert(gateway_timing_diagnostic_queue_push(&timing_diagnostic_queue,
                                                     &filler));
    }
    assert(timing_diagnostic_queue.count ==
           GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    assert(!gateway_timing_diagnostic_queue_push(&timing_diagnostic_queue,
                                                  &filler));
    assert(timing_diagnostic_queue.count ==
           GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    assert(timing_diagnostic_queue.dropped == 1U);
    for (uint8_t i = 0U; i < GATEWAY_TIMING_DIAG_QUEUE_CAPACITY; ++i) {
        const gateway_timing_diagnostic_t popped =
            pop_timing_diagnostic((gateway_diag_event_t)0U);
        assert(popped.transaction_id == i);
    }
    assert(timing_diagnostic_queue.count == 0U);
    assert_timing_record_is_not_printed_in_manager();
}

static void check_slow_record_drop_does_not_block_send_state(void)
{
    gateway_timing_diagnostic_t filler;
    socket_context_t *socket;

    drive_reply_to_cr_send(105U);
    socket = &sockets[0];
    socket_step(0U, 108U, false);
    assert(socket->state == S_TX_IR_WAIT);
    memset(&filler, 0, sizeof(filler));
    for (uint8_t i = 0U; i < GATEWAY_TIMING_DIAG_QUEUE_CAPACITY; ++i)
        assert(gateway_timing_diagnostic_queue_push(&timing_diagnostic_queue,
                                                    &filler));

    socket->reg[0] = IR_SEND_OK;
    clear_diagnostic_output();
    complete_socket_spi(0U, 126U);
    assert(socket->state == S_TX_IR_CLEAR_WAIT);
    assert(!socket->tx_diag_valid);
    assert(timing_diagnostic_queue.count ==
           GATEWAY_TIMING_DIAG_QUEUE_CAPACITY);
    assert(timing_diagnostic_queue.dropped == 1U);
    assert_timing_record_is_not_printed_in_manager();
}

static void check_segmented_reply(uint16_t tx_pointer, size_t reply_length,
                                  const size_t *expected_lengths,
                                  const uint16_t *expected_addresses,
                                  size_t expected_chunks)
{
    uint8_t reply[IO_BUFFER_SIZE];
    socket_context_t *socket;
    size_t offset = 0U;

    assert(reply_length <= sizeof(reply));
    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    for (size_t i = 0U; i < reply_length; ++i) reply[i] = (uint8_t)i;
    assert(w5500_manager_socket_write(0U, reply, reply_length));

    socket = &sockets[0];
    socket->state = S_TX_WR_WAIT;
    socket->reg[0] = (uint8_t)(tx_pointer >> 8U);
    socket->reg[1] = (uint8_t)tx_pointer;
    socket_step(0U, 100U, true);
    assert(socket->state == S_TX_BUF1_START && socket->tx_offset == 0U);

    for (size_t chunk_index = 0U; chunk_index < expected_chunks; ++chunk_index) {
        const size_t expected_length = expected_lengths[chunk_index];
        const size_t capture_index = transfers;
        const uint16_t expected_address = expected_addresses[chunk_index];

        socket_step(0U, (uint32_t)(101U + chunk_index * 2U), false);
        assert(operation_pending);
        assert(socket->state == (chunk_index == 0U ? S_TX_BUF1_WAIT
                                                   : S_TX_BUF2_WAIT));
        assert(transfers == capture_index + 1U);
        assert(capture_index < CAPTURE_LIMIT);
        assert(captures[capture_index].bsb == SOCK_TX_BSB(0U));
        assert(captures[capture_index].address == expected_address);
        assert(captures[capture_index].payload_length == expected_length);
        assert(captures[capture_index].payload_length + 3U <= 63U);
        assert(memcmp(captures[capture_index].payload, &reply[offset],
                      expected_length) == 0);

        offset += expected_length;
        complete_socket_spi(0U, (uint32_t)(102U + chunk_index * 2U));
        assert(socket->tx_offset == offset);
    }

    assert(offset == reply_length);
    assert(socket->state == S_TX_WR_SET_START);
    assert(transfers == expected_chunks); /* no pointer commit before all chunks */

    socket_step(0U, 200U, false);
    assert(operation_pending && socket->state == S_TX_WR_SET_WAIT);
    assert(transfers == expected_chunks + 1U);
    assert(captures[expected_chunks].bsb == SOCK_REG_BSB(0U));
    assert(captures[expected_chunks].address == Sn_TX_WR);
    assert(captures[expected_chunks].payload_length == 2U);
    assert(captures[expected_chunks].payload[0] ==
           (uint8_t)((uint16_t)(tx_pointer + reply_length) >> 8U));
    assert(captures[expected_chunks].payload[1] ==
           (uint8_t)(tx_pointer + reply_length));

    complete_socket_spi(0U, 201U);
    assert(operation_pending && socket->state == S_COMMAND_WRITE_WAIT);
    assert(socket->action == ACTION_SEND);
    assert(transfers == expected_chunks + 2U);
    assert(captures[expected_chunks + 1U].bsb == SOCK_REG_BSB(0U));
    assert(captures[expected_chunks + 1U].address == Sn_CR);
    assert(captures[expected_chunks + 1U].payload_length == 1U);
    assert(captures[expected_chunks + 1U].payload[0] == CR_SEND);
}

static void check_close_during_segmented_reply(void)
{
    uint8_t reply[100U];
    socket_context_t *socket;

    for (size_t i = 0U; i < sizeof(reply); ++i) reply[i] = (uint8_t)i;

    /* A close requested while the first chunk is in flight must wait for the
     * SPI completion, then close without committing the TX pointer or SEND. */
    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write(0U, reply, sizeof(reply)));
    socket = &sockets[0];
    socket->state = S_TX_WR_WAIT;
    socket_step(0U, 100U, true);
    socket_step(0U, 101U, false);
    assert(operation_pending && socket->state == S_TX_BUF1_WAIT);
    w5500_manager_socket_close(0U);
    complete_socket_spi(0U, 102U);
    assert(operation_pending && socket->state == S_COMMAND_WRITE_WAIT);
    assert(transfers == 2U);
    assert(captures[1U].bsb == SOCK_REG_BSB(0U));
    assert(captures[1U].address == Sn_CR);
    assert(captures[1U].payload_length == 1U);
    assert(captures[1U].payload[0] == CR_CLOSE);
    assert(socket->action == ACTION_CLOSE_REOPEN);
    assert(socket->tx_length == 0U && socket->tx_offset == 0U);

    /* A close requested between chunks must not start or commit the next
     * chunk, even when no SPI operation is currently active. */
    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    assert(w5500_manager_socket_write(0U, reply, sizeof(reply)));
    socket = &sockets[0];
    socket->state = S_TX_WR_WAIT;
    socket_step(0U, 100U, true);
    socket_step(0U, 101U, false);
    complete_socket_spi(0U, 102U);
    assert(socket->state == S_TX_BUF2_START && socket->tx_offset == 60U);
    w5500_manager_socket_close(0U);
    socket_step(0U, 103U, false);
    assert(operation_pending && socket->state == S_COMMAND_WRITE_WAIT);
    assert(transfers == 2U);
    assert(captures[1U].bsb == SOCK_REG_BSB(0U));
    assert(captures[1U].address == Sn_CR);
    assert(captures[1U].payload_length == 1U);
    assert(captures[1U].payload[0] == CR_CLOSE);
    assert(socket->action == ACTION_CLOSE_REOPEN);
}

static void check_modbus_no_delayed_ack_mode(void)
{
    const uint8_t telemetry_index = GATEWAY_W5500_TELEMETRY_SOCKET;
    const uint8_t last_modbus_index =
        (uint8_t)(GATEWAY_W5500_MODBUS_SOCKET_COUNT - 1U);

    setup();
    sockets[0].state = S_MODE_START;
    socket_step(0U, 100U, false);
    assert(operation_pending && captures[0].address == Sn_IR && captures[0].payload[0] == 0xFFU);
    complete_socket_spi(0U, 101U);
    assert(operation_pending && sockets[0].state == S_MODE_WAIT);
    assert(captures[1].bsb == SOCK_REG_BSB(0U));
    assert(captures[1].address == Sn_MR &&
           captures[1].payload[0] == (MR_TCP | MR_ND));

    setup();
    sockets[last_modbus_index].state = S_MODE_START;
    socket_step(last_modbus_index, 100U, false);
    assert(operation_pending && captures[0].address == Sn_IR);
    complete_socket_spi(last_modbus_index, 101U);
    assert(operation_pending && sockets[last_modbus_index].state == S_MODE_WAIT);
    assert(captures[1].bsb == SOCK_REG_BSB(last_modbus_index));
    assert(captures[1].address == Sn_MR &&
           captures[1].payload[0] == (MR_TCP | MR_ND));

    setup();
    sockets[telemetry_index].state = S_MODE_START;
    socket_step(telemetry_index, 100U, false);
    assert(operation_pending && captures[0].address == Sn_IR);
    complete_socket_spi(telemetry_index, 101U);
    assert(operation_pending && sockets[telemetry_index].state == S_MODE_WAIT);
    assert(captures[1].bsb == SOCK_REG_BSB(telemetry_index));
    assert(captures[1].address == Sn_MR &&
           captures[1].payload[0] == MR_TCP);
}

static void check_relay_socket_routing_and_idle_timeout_exemption(void)
{
    socket_context_t *relay;

    assert(w5500_manager_socket_count() == 5U);
    assert(w5500_manager_socket_is_modbus(0U));
    assert(w5500_manager_socket_is_modbus(1U));
    assert(w5500_manager_socket_is_modbus(2U));
    assert(!w5500_manager_socket_is_modbus(GATEWAY_W5500_TELEMETRY_SOCKET));
    assert(!w5500_manager_socket_is_modbus(GATEWAY_W5500_RELAY_SOCKET));
    assert(w5500_manager_socket_is_telemetry(
        GATEWAY_W5500_TELEMETRY_SOCKET));
    assert(!w5500_manager_socket_is_telemetry(GATEWAY_W5500_RELAY_SOCKET));
    assert(w5500_manager_socket_is_relay(GATEWAY_W5500_RELAY_SOCKET));
    assert(!w5500_manager_socket_is_relay(GATEWAY_W5500_TELEMETRY_SOCKET));
    assert(w5500_manager_socket_port(0U) == GATEWAY_W5500_TCP_PORT);
    assert(w5500_manager_socket_port(GATEWAY_W5500_TELEMETRY_SOCKET) ==
           GATEWAY_W5500_TELEMETRY_PORT);
    assert(w5500_manager_socket_port(GATEWAY_W5500_RELAY_SOCKET) ==
           GATEWAY_W5500_RELAY_PORT);

    setup();
    phy_link = true;
    relay = &sockets[GATEWAY_W5500_RELAY_SOCKET];
    relay->online = true;
    relay->established = true;
    relay->last_activity_ms = 0U;
    relay->state = S_STATUS_WAIT;
    relay->reg[0] = SR_EST;
    socket_step(GATEWAY_W5500_RELAY_SOCKET,
                GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS, true);
    assert(relay->established);
    assert(relay->state == S_RX_RSR1_START);
    assert(!operation_pending && restart_count == 0U);

    /* Modbus activity remains restricted to sockets 0..2. */
    relay->last_activity_ms = 123U;
    w5500_manager_note_modbus_activity(GATEWAY_W5500_RELAY_SOCKET, 456U);
    assert(relay->last_activity_ms == 123U);
}

static void check_relay_send_timeout_is_socket_local(void)
{
    socket_context_t *relay;

    setup();
    phy_link = true;
    relay = &sockets[GATEWAY_W5500_RELAY_SOCKET];
    relay->online = true;
    relay->established = true;
    relay->tx_pending = true;
    relay->action = ACTION_SEND;
    relay->state = S_TX_IR_START;
    relay->deadline_ms = 100U;

    socket_step(GATEWAY_W5500_RELAY_SOCKET, 100U, false);
    assert(operation_pending);
    assert(manager_state == M_RUN);
    assert(restart_count == 0U);
    assert(relay->action == ACTION_CLOSE_REOPEN);
    assert(relay->state == S_COMMAND_WRITE_WAIT);
    assert(captures[0].bsb == SOCK_REG_BSB(GATEWAY_W5500_RELAY_SOCKET));
    assert(captures[0].address == Sn_CR);
    assert(captures[0].payload[0] == CR_CLOSE);
}

/* A relay send must establish which completion flags predate this send.
 * A pending timeout is never discarded or treated as a successful send. */
static void check_relay_send_flag_preflight(void)
{
    const uint8_t index = GATEWAY_W5500_RELAY_SOCKET;
    const uint8_t clean = 0U;
    const uint8_t old_send_ok = IR_SEND_OK | 0x05U; /* RECV and CON preserved */
    const uint8_t both = IR_TIMEOUT | IR_SEND_OK | 0x05U; /* observed 0x1d */
    static const uint8_t relay_command[] = {0xA1U, 0xB2U, 0xC3U};
    socket_context_t *relay;

    setup();
    relay = &sockets[index];
    relay->online = relay->established = relay->tx_pending = true;
    relay->tx_length = 3U;
    relay->state = S_STATUS_WAIT;
    relay->reg[0] = SR_EST;
    socket_step(index, 100U, true);
    socket_step(index, 101U, false);
    assert(operation_pending && operation_is_read && captures[0].address == Sn_IR);
    complete_socket_read(index, 102U, &clean, 1U);
    assert(relay->state == S_TX_FSR1_START && relay->tx_pending);
    /* Full staging path: no SEND before the preflight read completes. */
    socket_step(index, 103U, false);
    put_be16(&relay->batch_reg[BATCH_TX_FSR_OFFSET], 1024U);
    complete_socket_spi(index, 104U);
    socket_step(index, 105U, false);
    put_be16(&relay->batch_reg[BATCH_TX_FSR_OFFSET], 1024U);
    put_be16(&relay->batch_reg[BATCH_TX_WR_OFFSET], 0U);
    complete_socket_spi(index, 106U);
    socket_step(index, 107U, false);
    complete_socket_spi(index, 108U);
    socket_step(index, 109U, false);
    complete_socket_spi(index, 110U);
    assert(relay->action == ACTION_SEND && relay->state == S_COMMAND_WRITE_WAIT);
    assert(captures[transfers - 1U].address == Sn_CR);
    assert(captures[transfers - 1U].payload[0] == CR_SEND);

    setup();
    relay = &sockets[index];
    relay->online = relay->established = relay->tx_pending = true;
    relay->state = S_STATUS_WAIT;
    relay->reg[0] = SR_EST;
    socket_step(index, 100U, true);
    socket_step(index, 101U, false);
    complete_socket_read(index, 102U, &old_send_ok, 1U);
    assert(operation_pending && captures[1].address == Sn_IR);
    assert(captures[1].payload[0] == IR_SEND_OK);
    complete_socket_spi(index, 103U);
    assert(relay->state == S_TX_FSR1_START && relay->tx_pending);

    setup();
    phy_link = true;
    relay = &sockets[index];
    relay->online = relay->established = true;
    relay->state = S_STATUS_WAIT;
    relay->reg[0] = SR_EST;
    assert(w5500_manager_socket_write(index, relay_command,
                                      sizeof(relay_command)));
    socket_step(index, 100U, true);
    socket_step(index, 101U, false);
    complete_socket_read(index, 102U, &both, 1U);
    assert(relay->action == ACTION_CLOSE_REOPEN && !relay->tx_pending);
    assert(operation_pending && captures[1].address == Sn_CR);
    assert(captures[1].payload[0] == CR_CLOSE);
    {
        gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_SEND_TIMEOUT);
        assert(record.detail_n == 1U && record.detail_o == 0x1dU);
        assert(record.cr_send_to_observation_ms == -1);
        assert(record.detail_l == 0U && record.detail_m == 0U);
        assert(record.relay_valid_flags ==
               (RELAY_DIAG_PRE_IR_VALID | RELAY_DIAG_TX_PREVIEW_VALID));
        assert(record.relay_preflight_ir == both &&
               record.relay_post_ir == 0U);
        assert(record.relay_preflight_ms == 102U &&
               record.relay_cr_send_ms == 0U &&
               record.relay_post_ir_ms == 0U);
        assert(record.relay_tx_length == sizeof(relay_command) &&
               record.relay_tx_preview_length == sizeof(relay_command));
        assert(memcmp(record.relay_tx_preview, relay_command,
                      sizeof(relay_command)) == 0);
    }
}

static void check_relay_post_send_timeout_is_correlated(void)
{
    const uint8_t index = GATEWAY_W5500_RELAY_SOCKET;
    const uint8_t clean_ir = 0U;
    const uint8_t timed_out_ir = IR_TIMEOUT;
    static const uint8_t relay_command[] = {0x31U, 0x72U, 0xA5U};
    socket_context_t *relay;

    setup();
    clear_diagnostic_output();
    phy_link = true;
    relay = &sockets[index];
    relay->online = relay->established = true;
    relay->state = S_STATUS_WAIT;
    relay->reg[0] = SR_EST;
    assert(w5500_manager_socket_write(index, relay_command,
                                      sizeof(relay_command)));

    /* Capture a clean preflight IR sample before staging this relay command. */
    socket_step(index, 100U, true);
    socket_step(index, 101U, false);
    assert(operation_pending && operation_is_read &&
           captures[0].address == Sn_IR);
    complete_socket_read(index, 102U, &clean_ir, sizeof(clean_ir));
    assert(relay->state == S_TX_FSR1_START && relay->tx_pending);

    /* Follow the normal FIFO staging and Sn_TX_WR commit through CR_SEND. */
    socket_step(index, 103U, false);
    put_be16(&relay->batch_reg[BATCH_TX_FSR_OFFSET], 1024U);
    complete_socket_spi(index, 104U);
    socket_step(index, 105U, false);
    put_be16(&relay->batch_reg[BATCH_TX_FSR_OFFSET], 1024U);
    put_be16(&relay->batch_reg[BATCH_TX_WR_OFFSET], 0U);
    complete_socket_spi(index, 106U);
    socket_step(index, 107U, false);
    complete_socket_spi(index, 108U);
    socket_step(index, 109U, false);
    complete_socket_spi(index, 110U);
    assert(relay->action == ACTION_SEND &&
           relay->state == S_COMMAND_WRITE_WAIT);
    assert(captures[transfers - 1U].address == Sn_CR &&
           captures[transfers - 1U].payload[0] == CR_SEND);

    complete_socket_spi(index, 111U); /* CR_SEND write completed. */
    socket_step(index, 112U, false);   /* Poll Sn_CR. */
    relay->reg[0] = 0U;
    complete_socket_spi(index, 113U); /* CR_SEND cleared. */
    socket_step(index, 114U, false);  /* Read Sn_IR after SEND. */
    assert(relay->state == S_TX_IR_WAIT && operation_is_read &&
           captures[transfers - 1U].address == Sn_IR);

    relay->reg[0] = timed_out_ir;
    complete_socket_spi(index, 115U);
    assert(relay->state == S_TX_IR_CLEAR_WAIT && operation_pending);
    assert(captures[transfers - 1U].address == Sn_IR &&
           captures[transfers - 1U].payload[0] == IR_TIMEOUT);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_SEND_TIMEOUT);
        assert(timing_diagnostic_queue.count == 0U);
        assert(record.socket_index == index && record.observed_ms == 115U);
        assert(record.stage_flags == GATEWAY_TIMING_DIAG_CR_SEND_VALID);
        assert(record.cr_send_to_observation_ms == 4);
        assert(record.detail_b == S_TX_IR_WAIT &&
               record.detail_c == ACTION_SEND);
        assert(record.detail_n == 1U && record.detail_o == timed_out_ir);
        assert(record.relay_valid_flags ==
               (RELAY_DIAG_PRE_IR_VALID | RELAY_DIAG_CR_SEND_VALID |
                RELAY_DIAG_POST_IR_VALID | RELAY_DIAG_TX_PREVIEW_VALID));
        assert(record.relay_preflight_ir == clean_ir &&
               record.relay_post_ir == timed_out_ir);
        assert(record.relay_preflight_ms == 102U &&
               record.relay_cr_send_ms == 111U &&
               record.relay_post_ir_ms == 115U);
        assert(record.relay_tx_length == sizeof(relay_command) &&
               record.relay_tx_preview_length == sizeof(relay_command));
        assert(memcmp(record.relay_tx_preview, relay_command,
                      sizeof(relay_command)) == 0);
        assert(record.detail_l == GATEWAY_W5500_SEND_TIMEOUT_MS - 2U &&
               record.detail_m == 0U);
        assert(record.detail_r == 0x524C5944U);
    }

    /* Timeout recovery remains local to the relay socket after IRQ clear. */
    complete_socket_spi(index, 116U);
    assert(operation_pending && captures[transfers - 1U].address == Sn_CR &&
           captures[transfers - 1U].payload[0] == CR_CLOSE);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_CLOSE);
        assert(record.socket_index == index &&
               record.detail_a == GATEWAY_W5500_CLOSE_SEND_TIMEOUT);
    }
    assert_timing_record_is_not_printed_in_manager();
}

static void check_send_ok_gate_keeps_order_and_socket_fairness(void)
{
    socket_context_t *control = &sockets[0];

    setup();
    control->online = true;
    control->established = true;
    control->tx_pending = true;
    control->state = S_STATUS_WAIT;
    control->reg[0] = SR_EST;
    socket_step(0U, 100U, true);
    assert(control->state == S_TX_FSR1_START);
    assert(control->tx_pending);

    /* A completed SEND_OK poll without the flag leaves this socket waiting
     * for its response, while round-robin service advances to the next. */
    control->state = S_TX_IR_WAIT;
    control->reg[0] = 0U;
    socket_step(0U, 101U, true);
    assert(control->state == S_TX_IR_START && control->tx_pending);
    service_cursor = 1U;
    sockets[1].online = true;
    sockets[1].established = true;
    sockets[1].next_status_ms = 0U;
    schedule_socket(102U);
    assert(active_socket == 1U && operation_pending);
    assert(captures[0].bsb == SOCK_REG_BSB(1U));
    assert(captures[0].address == Sn_SR);
    assert(control->state == S_TX_IR_START && control->tx_pending);

    /* The same socket remains TX-owned until SEND_OK is observed and its
     * interrupt is cleared; only then may status polling resume RX. */
    setup();
    control = &sockets[0];
    control->online = true;
    control->established = true;
    control->tx_pending = true;
    control->state = S_TX_IR_WAIT;
    control->reg[0] = IR_SEND_OK;
    socket_step(0U, 200U, true);
    assert(control->state == S_TX_IR_CLEAR_WAIT && control->tx_pending);
    complete_socket_spi(0U, 201U);
    assert(control->state == S_STATUS_START && !control->tx_pending);

    socket_step(0U, 202U, false);
    assert(control->state == S_STATUS_WAIT && captures[1].address == Sn_SR);
    control->reg[0] = SR_EST;
    complete_socket_spi(0U, 203U);
    assert(control->state == S_RX_RSR1_START);
}

static void report_socket_status(uint8_t index, uint8_t status,
                                 uint32_t now_ms)
{
    sockets[index].state = S_STATUS_WAIT;
    sockets[index].reg[0] = status;
    socket_step(index, now_ms, true);
}

static void check_relay_peer_is_validated_before_established(void)
{
    static const uint8_t relay_peer_ip[4] = {
        GATEWAY_W5500_RELAY_PEER_IP0,
        GATEWAY_W5500_RELAY_PEER_IP1,
        GATEWAY_W5500_RELAY_PEER_IP2,
        GATEWAY_W5500_RELAY_PEER_IP3
    };
    const uint8_t relay_index = GATEWAY_W5500_RELAY_SOCKET;
    socket_context_t *relay;
    uint32_t generation = 8U;

    setup();
    phy_link = true;
    socket_generation[relay_index] = generation;
    relay = &sockets[relay_index];
    relay->state = S_LISTEN_CHECK_WAIT;
    relay->action = ACTION_LISTEN;
    relay->reg[0] = SR_EST;
    socket_step(relay_index, 100U, true);
    assert(relay->state == S_RELAY_PEER_START && relay->online &&
           !relay->established);
    assert(w5500_manager_socket_generation(relay_index) == generation);

    socket_step(relay_index, 101U, false);
    assert(operation_pending && relay->state == S_RELAY_PEER_WAIT);
    assert(captures[0].bsb == SOCK_REG_BSB(relay_index));
    assert(captures[0].address == Sn_DIPR &&
           captures[0].payload_length == sizeof(relay->peer_ip));
    complete_socket_read(relay_index, 102U, relay_peer_ip,
                         sizeof(relay_peer_ip));
    assert(relay->relay_peer_validated && !relay->established &&
           relay->state == S_STATUS_START);
    assert(w5500_manager_socket_generation(relay_index) == generation);

    /* If the peer disappears after DIPR is read, do not accept that stale
     * address as a live generation. A later EST status must be revalidated. */
    report_socket_status(relay_index, SR_LISTEN, 103U);
    assert(!relay->relay_peer_validated && !relay->established);
    assert(w5500_manager_socket_generation(relay_index) == generation);
    report_socket_status(relay_index, SR_EST, 104U);
    assert(relay->state == S_RELAY_PEER_START && !relay->established);
    assert(w5500_manager_socket_generation(relay_index) == generation);

    socket_step(relay_index, 105U, false);
    assert(operation_pending && captures[1].address == Sn_DIPR);
    complete_socket_read(relay_index, 106U, relay_peer_ip,
                         sizeof(relay_peer_ip));
    assert(relay->relay_peer_validated && !relay->established);
    report_socket_status(relay_index, SR_EST, 107U);
    assert(relay->established && !relay->relay_peer_validated);
    assert(w5500_manager_socket_generation(relay_index) == generation + 1U);
}

static void check_wrong_relay_peer_is_closed_without_affecting_modbus(void)
{
    static const uint8_t wrong_peer_ip[4] = {192U, 168U, 1U, 201U};
    static const uint8_t tx_probe[] = {0U, 0xF1U, 0xFFU};
    const uint8_t relay_index = GATEWAY_W5500_RELAY_SOCKET;
    const uint32_t generation = 31U;
    socket_context_t *relay;
    socket_context_t *control;

    setup();
    phy_link = true;
    socket_generation[relay_index] = generation;
    relay = &sockets[relay_index];
    control = &sockets[0];
    control->online = true;
    control->established = true;
    control->tx_pending = true;

    relay->state = S_STATUS_WAIT;
    relay->online = true;
    relay->reg[0] = SR_EST;
    socket_step(relay_index, 200U, true);
    assert(relay->state == S_RELAY_PEER_START && !relay->established);
    assert(w5500_manager_socket_generation(relay_index) == generation);
    assert(!w5500_manager_socket_write(relay_index, tx_probe,
                                       sizeof(tx_probe)));

    socket_step(relay_index, 201U, false);
    assert(operation_pending && captures[0].address == Sn_DIPR);
    complete_socket_read(relay_index, 202U, wrong_peer_ip,
                         sizeof(wrong_peer_ip));
    assert(operation_pending && relay->state == S_COMMAND_WRITE_WAIT);
    assert(relay->action == ACTION_CLOSE_REOPEN);
    assert(captures[1].bsb == SOCK_REG_BSB(relay_index));
    assert(captures[1].address == Sn_CR &&
           captures[1].payload[0] == CR_CLOSE);
    assert(!relay->established && !relay->tx_pending);
    assert(w5500_manager_socket_generation(relay_index) == generation);
    assert(!w5500_manager_socket_write(relay_index, tx_probe,
                                       sizeof(tx_probe)));
    assert(control->established && control->tx_pending);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);
}

static void check_abnormal_socket_status_is_bounded(void)
{
    static const uint8_t abnormal_statuses[] = {
        0x18U, /* SOCK_FIN_WAIT */
        0x1AU, /* SOCK_CLOSING */
        0x1BU, /* SOCK_TIME_WAIT */
        0x1DU, /* SOCK_LAST_ACK */
        0x30U, /* Unsupported status value */
        SR_SYNRECV
    };
    static const uint8_t next_statuses[] = {
        0x1AU, 0x1BU, 0x1DU, 0x30U, 0x18U, SR_SYNRECV
    };

    for (size_t i = 0U;
         i < sizeof(abnormal_statuses) / sizeof(abnormal_statuses[0]); ++i) {
        socket_context_t *socket;

        setup();
        clear_diagnostic_output();
        phy_link = true;
        sockets[0].online = true;
        sockets[0].established = true;
        socket = &sockets[0];

        report_socket_status(0U, abnormal_statuses[i], 100U);
        assert(socket->state == S_STATUS_START && !operation_pending);
        assert(manager_state == M_RUN && !reset_asserted);

        /* Status changes inside an abnormal episode do not restart its budget. */
        report_socket_status(0U, next_statuses[i], 1099U);
        report_socket_status(0U, abnormal_statuses[i], 2099U);
        assert(socket->state == S_STATUS_START && !operation_pending);
        assert(timing_diagnostic_queue.count == 0U);

        report_socket_status(0U, next_statuses[i], 2100U);
        assert(operation_pending && socket->state == S_COMMAND_WRITE_WAIT);
        assert(socket->action == ACTION_CLOSE_REOPEN);
        assert(captures[0].bsb == SOCK_REG_BSB(0U));
        assert(captures[0].address == Sn_CR &&
               captures[0].payload[0] == CR_CLOSE);
        assert(manager_state == M_RUN && !reset_asserted && restart_count == 0U);
        assert(!socket->online && !socket->established && !socket->tx_pending);
        {
            const gateway_timing_diagnostic_t record =
                pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_CLOSE);
            assert(record.socket_index == 0U && record.observed_ms == 2100U);
            assert(record.detail_a == GATEWAY_W5500_CLOSE_ABNORMAL_STATUS);
            assert(record.detail_b == next_statuses[i] &&
                   record.detail_c == GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS);
        }
        assert_active_failure_is_not_printed_in_manager();
    }
}

static void check_synrecv_dwell_uses_socket_local_recovery(void)
{
    socket_context_t *socket;

    setup();
    clear_diagnostic_output();
    phy_link = true;
    socket = &sockets[0];
    socket->state = S_LISTEN_CHECK_WAIT;
    socket->action = ACTION_LISTEN;
    socket->deadline_ms = 100U; /* Expired startup deadline must not reset chip. */
    socket->reg[0] = SR_SYNRECV;
    socket_step(0U, 500U, true);
    assert(socket->state == S_STATUS_START && socket->online);
    assert(socket->abnormal_status_active &&
           socket->abnormal_status_since_ms == 500U);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);

    report_socket_status(0U, SR_SYNRECV, 2499U);
    assert(!operation_pending && socket->state == S_STATUS_START);
    report_socket_status(0U, SR_SYNRECV, 2500U);
    assert(operation_pending && socket->action == ACTION_CLOSE_REOPEN);
    assert(captures[0].address == Sn_CR && captures[0].payload[0] == CR_CLOSE);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);
}

static void check_unknown_startup_status_uses_socket_local_recovery(void)
{
    socket_context_t *socket;

    setup();
    phy_link = true;
    socket = &sockets[0];
    socket->state = S_LISTEN_CHECK_WAIT;
    socket->action = ACTION_LISTEN;
    socket->deadline_ms = 100U;
    socket->reg[0] = 0x30U;
    socket_step(0U, 500U, true);
    assert(socket->state == S_LISTEN_CHECK_START &&
           socket->abnormal_status_since_ms == 500U);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);

    socket->state = S_LISTEN_CHECK_WAIT;
    socket->reg[0] = 0x30U;
    socket_step(0U, 2499U, true);
    assert(!operation_pending && manager_state == M_RUN);
    socket->state = S_LISTEN_CHECK_WAIT;
    socket->reg[0] = 0x30U;
    socket_step(0U, 2500U, true);
    assert(operation_pending && socket->action == ACTION_CLOSE_REOPEN);
    assert(captures[0].address == Sn_CR && captures[0].payload[0] == CR_CLOSE);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);
}

static void check_abnormal_status_recovery_relistens_and_advances_generation(void)
{
    socket_context_t *socket;
    const uint32_t old_generation = 12U;
    uint32_t now_ms = 100U;

    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    socket_generation[0] = old_generation;
    socket = &sockets[0];
    report_socket_status(0U, 0x18U, now_ms++);
    report_socket_status(0U, 0x1AU, now_ms++);
    now_ms = 2100U;
    report_socket_status(0U, 0x1BU, now_ms++);

    /* Complete the existing per-socket CLOSE command and observe CLOSED. */
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* Sn_CR poll */
    socket->reg[0] = 0U;
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* Sn_SR close check */
    socket->reg[0] = SR_CLOSED;
    complete_socket_spi(0U, now_ms++);
    assert(socket->state == S_MODE_START && manager_state == M_RUN);

    /* Re-run the normal per-socket OPEN/LISTEN sequence; no chip reset occurs. */
    socket_step(0U, now_ms++, false); /* clear prior-session Sn_IR */
    complete_socket_spi(0U, now_ms++); /* starts Sn_MR */
    complete_socket_spi(0U, now_ms++); /* completes Sn_MR */
    socket_step(0U, now_ms++, false); /* Sn_PORT */
    complete_socket_spi(0U, now_ms++); /* starts OPEN */
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* Sn_CR poll */
    socket->reg[0] = 0U;
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* OPEN status */
    socket->reg[0] = SR_INIT;
    complete_socket_spi(0U, now_ms++); /* starts LISTEN */
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* Sn_CR poll */
    socket->reg[0] = 0U;
    complete_socket_spi(0U, now_ms++);
    socket_step(0U, now_ms++, false); /* LISTEN status */
    socket->reg[0] = SR_LISTEN;
    complete_socket_spi(0U, now_ms++);
    assert(socket->state == S_STATUS_START && socket->online);
    assert(manager_state == M_RUN && !reset_asserted);

    report_socket_status(0U, SR_EST, now_ms);
    assert(socket->established &&
           w5500_manager_socket_generation(0U) == old_generation + 1U);
}

static void check_telemetry_recovery_preserves_modbus_socket(void)
{
    static const uint8_t pending_modbus_tx[] = {
        0x12U, 0x34U, 0x00U, 0x00U, 0x00U
    };
    socket_context_t *telemetry;
    socket_context_t *modbus;
    socket_state_t modbus_state;
    const uint32_t modbus_generation = 41U;
    const uint32_t telemetry_generation = 17U;
    uint32_t now_ms = 100U;

    setup();
    phy_link = true;
    modbus = &sockets[0];
    telemetry = &sockets[GATEWAY_W5500_TELEMETRY_SOCKET];
    modbus_state = modbus->state;
    modbus->online = true;
    modbus->established = true;
    modbus->reg[0] = SR_EST;
    modbus->tx_pending = true;
    modbus->tx_length = sizeof(pending_modbus_tx);
    memcpy(modbus->tx, pending_modbus_tx, sizeof(pending_modbus_tx));
    telemetry->online = true;
    telemetry->established = true;
    socket_generation[0] = modbus_generation;
    socket_generation[GATEWAY_W5500_TELEMETRY_SOCKET] =
        telemetry_generation;

    report_socket_status(GATEWAY_W5500_TELEMETRY_SOCKET, 0x18U, now_ms++);
    report_socket_status(GATEWAY_W5500_TELEMETRY_SOCKET, 0x1AU, 2099U);
    report_socket_status(GATEWAY_W5500_TELEMETRY_SOCKET, 0x1BU, 2100U);
    assert(operation_pending && telemetry->action == ACTION_CLOSE_REOPEN);
    assert(captures[0].bsb == SOCK_REG_BSB(GATEWAY_W5500_TELEMETRY_SOCKET));
    assert(captures[0].address == Sn_CR &&
           captures[0].payload[0] == CR_CLOSE);
    assert(manager_state == M_RUN && !reset_asserted && restart_count == 0U);
    assert(w5500_manager_socket_generation(0U) == modbus_generation);
    assert(w5500_manager_socket_generation(GATEWAY_W5500_TELEMETRY_SOCKET) ==
           telemetry_generation);
    assert(modbus->state == modbus_state && modbus->reg[0] == SR_EST);
    assert(modbus->online && modbus->established && modbus->tx_pending);
    assert(modbus->tx_length == sizeof(pending_modbus_tx) &&
           memcmp(modbus->tx, pending_modbus_tx,
                  sizeof(pending_modbus_tx)) == 0);

    /* Finish telemetry's CLOSE, then follow its normal OPEN/LISTEN path. */
    now_ms = 2101U;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_CR */
    telemetry->reg[0] = 0U;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_SR */
    telemetry->reg[0] = SR_CLOSED;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    assert(telemetry->state == S_MODE_START && manager_state == M_RUN);

    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* clear Sn_IR */
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++); /* starts Sn_MR */
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_PORT */
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++); /* OPEN */
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_CR */
    telemetry->reg[0] = 0U;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_SR */
    telemetry->reg[0] = SR_INIT;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++); /* LISTEN */
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_CR */
    telemetry->reg[0] = 0U;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    socket_step(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++, false); /* Sn_SR */
    telemetry->reg[0] = SR_LISTEN;
    complete_socket_spi(GATEWAY_W5500_TELEMETRY_SOCKET, now_ms++);
    assert(telemetry->state == S_STATUS_START && telemetry->online);
    assert(manager_state == M_RUN && !reset_asserted && restart_count == 0U);

    report_socket_status(GATEWAY_W5500_TELEMETRY_SOCKET, SR_EST, now_ms);
    assert(telemetry->established);
    assert(w5500_manager_socket_generation(0U) == modbus_generation);
    assert(w5500_manager_socket_generation(GATEWAY_W5500_TELEMETRY_SOCKET) ==
           telemetry_generation + 1U);
    assert(modbus->state == modbus_state && modbus->reg[0] == SR_EST);
    assert(modbus->online && modbus->established && modbus->tx_pending);
    assert(modbus->tx_length == sizeof(pending_modbus_tx) &&
           memcmp(modbus->tx, pending_modbus_tx,
                  sizeof(pending_modbus_tx)) == 0);
}

static void check_abnormal_status_dwell_across_tick_wrap(void)
{
    const uint32_t start_ms = UINT32_MAX - 1000U;

    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;

    report_socket_status(0U, 0x18U, start_ms);
    report_socket_status(0U, 0x18U, 998U); /* 1999 ms elapsed across wrap. */
    assert(!operation_pending && sockets[0].state == S_STATUS_START);
    report_socket_status(0U, 0x18U, 999U); /* Exactly 2000 ms elapsed. */
    assert(operation_pending && sockets[0].action == ACTION_CLOSE_REOPEN);
    assert(captures[0].address == Sn_CR && captures[0].payload[0] == CR_CLOSE);
    assert(manager_state == M_RUN && restart_count == 0U && !reset_asserted);
    {
        const gateway_timing_diagnostic_t record =
            pop_timing_diagnostic(GATEWAY_DIAG_EVENT_W5500_CLOSE);
        assert(record.observed_ms == 999U);
        assert(record.detail_a == GATEWAY_W5500_CLOSE_ABNORMAL_STATUS);
        assert(record.detail_b == 0x18U &&
               record.detail_c == GATEWAY_W5500_SOCKET_IDLE_TIMEOUT_MS);
    }
}

static void check_transient_abnormal_status_restarts_its_dwell(void)
{
    socket_context_t *socket;
    uint32_t now_ms = 100U;

    setup();
    phy_link = true;
    sockets[0].online = true;
    sockets[0].established = true;
    socket = &sockets[0];

    report_socket_status(0U, 0x18U, now_ms);
    report_socket_status(0U, SR_EST, 2099U); /* Recover at dwell - 1 ms. */
    assert(socket->established && !operation_pending);
    report_socket_status(0U, 0x18U, 2100U); /* New episode starts here. */
    report_socket_status(0U, SR_LISTEN, 4099U); /* Still below 2 seconds. */
    assert(socket->state == S_STATUS_START && !operation_pending);

    report_socket_status(0U, 0x18U, 4100U);
    assert(!operation_pending); /* LISTEN cleared the previous dwell. */
    report_socket_status(0U, 0x18U, 6099U); /* New dwell remains below 2 s. */
    assert(!operation_pending);
    report_socket_status(0U, 0x18U, 6100U);
    assert(operation_pending && socket->action == ACTION_CLOSE_REOPEN);
}

int main(void)
{
    check_relay_send_flag_preflight();
    check_relay_socket_routing_and_idle_timeout_exemption();
    check_relay_send_timeout_is_socket_local();
    check_relay_post_send_timeout_is_correlated();
    check_modbus_no_delayed_ack_mode();
    check_send_ok_gate_keeps_order_and_socket_fairness();
    check_abnormal_socket_status_is_bounded();
    check_synrecv_dwell_uses_socket_local_recovery();
    check_unknown_startup_status_uses_socket_local_recovery();
    check_relay_peer_is_validated_before_established();
    check_wrong_relay_peer_is_closed_without_affecting_modbus();
    check_abnormal_status_recovery_relistens_and_advances_generation();
    check_telemetry_recovery_preserves_modbus_socket();
    check_abnormal_status_dwell_across_tick_wrap();
    check_transient_abnormal_status_restarts_its_dwell();

    setup();
    sockets[1].next_status_ms = 0;
    schedule_socket(0);
    assert(transfers==1 && active_socket==1 && operation_pending);

    setup(); schedule_socket(0); /* All deadlines in future: no SPI work. */
    assert(transfers==0 && !operation_pending);

    setup();
    const unsigned int control_slots = GATEWAY_W5500_MODBUS_SOCKET_COUNT *
                                       GATEWAY_TELEMETRY_CONTROL_WEIGHT;
    for (unsigned int slot=0; slot<=control_slots; ++slot) {
        operation_pending = false; operation_owner = OWNER_NONE;
        for (uint8_t i=0; i<GATEWAY_W5500_SOCKET_COUNT; ++i)
            sockets[i].state = S_MODE_START;
        schedule_socket(0);
        assert(transfers==slot+1);
        assert(active_socket == (slot<control_slots ?
            slot % GATEWAY_W5500_MODBUS_SOCKET_COUNT :
            GATEWAY_W5500_TELEMETRY_SOCKET));
    }

    operation_pending = false;
    operation_owner = OWNER_NONE;
    for (uint8_t i=0U; i<GATEWAY_W5500_SOCKET_COUNT; ++i)
        sockets[i].state = S_MODE_START;
    schedule_socket(0U);
    assert(transfers == control_slots + 2U);
    assert(active_socket == GATEWAY_W5500_RELAY_SOCKET);

    /* A delayed SPI write completion must not spend the command-clear budget.
     * This reproduces the RECEIVE timeout seen while other sockets were busy. */
    setup();
    assert(begin_command(0, CR_RECV, ACTION_RECEIVE, 100));
    assert(sockets[0].state == S_COMMAND_WRITE_WAIT);
    operation_pending = false; operation_owner = OWNER_NONE;
    socket_step(0, 130, true);
    assert(sockets[0].deadline_ms ==
           130U + GATEWAY_W5500_COMMAND_TIMEOUT_MS);
    socket_step(0, 151, false);
    assert(manager_state == M_RUN && sockets[0].state == S_COMMAND_POLL_WAIT);
    operation_pending = false; operation_owner = OWNER_NONE;
    sockets[0].reg[0] = 0U;
    socket_step(0, 152, true);
    assert(sockets[0].command_poll_count == 1U &&
           sockets[0].command_last_cr == 0U &&
           sockets[0].state == S_STATUS_START);

    setup(); sockets[0].state=S_COMMAND_POLL_START;
    sockets[0].action=ACTION_SEND;
    sockets[0].deadline_ms=100;
    schedule_socket(125);
    assert(manager_state==M_RESET_LOW && reset_asserted && transfers==0);
    assert(w5500_manager_last_restart_reason()==W5500_RESTART_COMMAND_TIMEOUT);

    /* A 251-byte Modbus FC04 reply is split into FIFO-sized W5500 VDM writes.
     * The TX pointer and SEND command must wait until every byte is staged. */
    {
        const size_t lengths[] = {60U, 60U, 60U, 60U, 11U};
        const uint16_t addresses[] = {5U, 65U, 125U, 185U, 245U};
        check_segmented_reply(5U, 251U, lengths, addresses, 5U);
    }
    /* Check a write that reaches the end of the 2 KiB socket ring mid-chunk. */
    {
        const size_t lengths[] = {16U, 60U, 24U};
        const uint16_t addresses[] = {2032U, 0U, 60U};
        check_segmented_reply(2032U, 100U, lengths, addresses, 3U);
    }

    check_close_during_segmented_reply();

    /* W5500 TX diagnostics are quiet at and below 20 ms, then correlate a
     * slow SEND_OK to its MBAP TID and retain timeout/peer-close outcomes. */
    check_send_ok_diagnostic(124U, false); /* 19 ms */
    check_send_ok_diagnostic(125U, false); /* exactly 20 ms */
    check_send_ok_diagnostic(126U, true);  /* 21 ms */
    check_send_timeout_diagnostic();
    check_active_failure_records_are_deferred();
    check_peer_close_diagnostic();
    check_response_ready_timing_handoff();
    check_timed_trace_exact_threshold_is_quiet();
    check_timing_queue_is_bounded_and_drops_without_logging();
    check_slow_record_drop_does_not_block_send_state();

    puts("PASS: W5500 fairness, timeout handling, FIFO-sized TX chunking, ring wrap, SEND ordering, correlated timing and close preemption");
    return 0;
}
#endif
