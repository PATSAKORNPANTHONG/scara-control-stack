/* Hardware-free regression for intermittent telemetry during an MKS move. */
#ifdef MKS_MOTION_COORDINATOR_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "../protocols/modbus/mks_motion_coordinator.c"

static gateway_motion_command_t mailbox;
static modbus_rtu_result_t mock_result;
static uint8_t mock_response[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t mock_response_length;
static unsigned int emergency_stops;
static bool mock_safety_active;
static uint8_t mock_safety_success_mask;
static uint8_t mock_safety_failure_mask;
static unsigned int uart_recoveries;
static uint16_t published_state;
static uint16_t published_mask;
static uint16_t published_sequence;
static uint16_t published_stop_success_mask;
static uint16_t published_stop_failure_mask;
static uint16_t published_position_age_ms[3];
static uint16_t published_status_age_ms[3];
static uint8_t last_pdu[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t last_pdu_length;
static uint8_t last_unit;
static uint32_t mock_baud_rate;
static bool mock_uart_recovery_success;

bool gateway_io_map_get_motion_command(gateway_motion_command_t *command)
{
    *command = mailbox;
    return true;
}

void gateway_io_map_publish_motion(uint16_t sequence, uint32_t now_ms,
                                   uint16_t state,
                                   uint16_t fault, uint16_t online_mask,
                                   const int32_t actual[3],
                                   const uint16_t status[3],
                                   const int16_t speed[3],
                                   const uint16_t position_age[3],
                                   const uint16_t speed_age[3],
                                   const uint16_t status_age[3],
                                   uint16_t speed_valid_mask,
                                   uint16_t stop_success_mask,
                                   uint16_t stop_failure_mask,
                                   uint16_t age,
                                   uint16_t active_command)
{
    (void)sequence; (void)now_ms; (void)fault; (void)actual; (void)status;
    (void)speed; (void)speed_age;
    (void)speed_valid_mask; (void)age; (void)active_command;
    published_state = state;
    published_mask = online_mask;
    published_sequence = sequence;
    published_stop_success_mask = stop_success_mask;
    published_stop_failure_mask = stop_failure_mask;
    memcpy(published_position_age_ms, position_age,
           sizeof(published_position_age_ms));
    memcpy(published_status_age_ms, status_age,
           sizeof(published_status_age_ms));
}

bool modbus_tcp_bridge_busy(void) { return false; }
bool gateway_rs485_uart_recover(void)
{
    uart_recoveries++;
    return mock_uart_recovery_success;
}
bool gateway_rs485_uart_set_baud_rate(uint32_t baud_rate)
{
    mock_baud_rate = baud_rate;
    return true;
}
bool modbus_rtu_bridge_safety_active(void) { return mock_safety_active; }
uint8_t modbus_rtu_bridge_safety_success_mask(void)
{
    return mock_safety_success_mask;
}
uint8_t modbus_rtu_bridge_safety_failure_mask(void)
{
    return mock_safety_failure_mask;
}
bool modbus_rtu_bridge_get_last_trace(modbus_rtu_trace_t *trace)
{
    (void)trace;
    return false;
}
modbus_rtu_result_t modbus_rtu_bridge_result(void) { return mock_result; }
bool modbus_rtu_bridge_start(uint8_t unit, const uint8_t *pdu,
                             size_t length, uint32_t now_ms)
{
    (void)now_ms;
    assert(length <= sizeof(last_pdu));
    memcpy(last_pdu, pdu, length);
    last_pdu_length = length;
    last_unit = unit;
    mock_result = MODBUS_RTU_PENDING;
    return true;
}
bool modbus_rtu_bridge_take_response(uint8_t *response, size_t capacity,
                                     size_t *length)
{
    if (mock_result != MODBUS_RTU_SUCCESS ||
        capacity < mock_response_length) return false;
    memcpy(response, mock_response, mock_response_length);
    *length = mock_response_length;
    mock_result = MODBUS_RTU_IDLE;
    return true;
}
void modbus_rtu_bridge_cancel(void) { mock_result = MODBUS_RTU_IDLE; }
void modbus_rtu_bridge_request_mks_emergency_stop(void)
{
    emergency_stops++;
    mock_safety_active = true;
    mock_safety_success_mask = 0U;
    mock_safety_failure_mask = 0U;
    mock_result = MODBUS_RTU_IDLE;
}

void gateway_io_map_publish_home_config(uint16_t direction_mask,
                                        uint16_t valid_mask,
                                        uint16_t end_limit_mask,
                                        uint16_t no_limit_mask)
{
    (void)direction_mask; (void)valid_mask; (void)end_limit_mask;
    (void)no_limit_mask;
}

void gateway_io_map_publish_baud_scan(uint16_t state, uint16_t baud_index,
                                      uint32_t result_bits)
{
    (void)state; (void)baud_index; (void)result_bits;
}

static void reset_fixture(void)
{
    memset(&mailbox, 0, sizeof(mailbox));
    mock_result = MODBUS_RTU_IDLE;
    mock_response_length = 0U;
    last_pdu_length = 0U;
    last_unit = 0U;
    mock_baud_rate = GATEWAY_RS485_BAUD_RATE;
    emergency_stops = 0U;
    mock_uart_recovery_success = true;
    mock_safety_active = false;
    mock_safety_success_mask = 0U;
    mock_safety_failure_mask = 0U;
    uart_recoveries = 0U;
    published_sequence = 0U;
    published_stop_success_mask = 0U;
    published_stop_failure_mask = 0U;
    memset(published_position_age_ms, 0, sizeof(published_position_age_ms));
    memset(published_status_age_ms, 0, sizeof(published_status_age_ms));
    mks_motion_coordinator_init();
}

static void test_multi_axis_home_offset_command_validation(void)
{
    gateway_motion_command_t command;
    memset(&command, 0, sizeof(command));
    command.axis_mask = 0x0007U;
    command.acceleration = 100U;
    command.speed_rpm = 60U;
    command.timeout_ms = 60000U;
    command.axis_speed_rpm[0] = 60U;
    command.axis_speed_rpm[1] = 60U;
    command.axis_speed_rpm[2] = 60U;

    command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    assert(command_is_valid(&command));

    /* Plain HOME and configuration reads intentionally remain single-axis. */
    command.command = MKS_MOTION_COMMAND_GO_HOME;
    assert(!command_is_valid(&command));
    command.command = MKS_MOTION_COMMAND_READ_HOME_CONFIG;
    assert(!command_is_valid(&command));

    command.command = MKS_MOTION_COMMAND_SET_HOME_SPEED;
    command.axis_speed_rpm[0] = 30U;
    command.axis_speed_rpm[1] = 60U;
    command.axis_speed_rpm[2] = 90U;
    assert(command_is_valid(&command));
    command.axis_speed_rpm[1] = 0U;
    assert(!command_is_valid(&command));
    command.axis_speed_rpm[1] = 3001U;
    assert(!command_is_valid(&command));
}

static void test_home_speed_writes_mks_register_and_preserves_config(void)
{
    reset_fixture();
    context.command.sequence = 1U;
    context.command.command = MKS_MOTION_COMMAND_SET_HOME_SPEED;
    context.command.axis_mask = 0x0001U;
    context.command.axis_speed_rpm[0] = 30U;
    context.home_trigger_high_mask = 0U; /* active-low trigger */
    context.home_direction_mask = 0x0001U; /* CCW */
    context.home_end_limit_mask = 0x0001U; /* preserve enabled */

    assert(command_is_valid(&context.command));
    assert(start_axis_command(0U, 100U));
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(last_pdu_length == 11U);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == 0x0090U);
    assert(modbus_get_be16(&last_pdu[3]) == 3U);
    assert(last_pdu[5] == 5U);
    assert(last_pdu[6] == 0U); /* HmTrig remains active low */
    assert(last_pdu[7] == 1U); /* HmDir remains CCW */
    assert(last_pdu[8] == 0U && last_pdu[9] == 30U); /* HmSpeed = 30 RPM */
    assert(last_pdu[10] == 1U); /* EndLimit remains enabled */

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], 0x0090U);
    modbus_put_be16(&mock_response[4], 3U);
    mock_response_length = 8U;
    assert(command_response_ok(mock_response, mock_response_length));

    /* Trigger polarity is also preserved when it is active-high. */
    reset_fixture();
    context.command.command = MKS_MOTION_COMMAND_SET_HOME_SPEED;
    context.command.axis_mask = 1U;
    context.command.axis_speed_rpm[0] = 45U;
    context.home_trigger_high_mask = 1U;
    assert(start_axis_command(0U, 101U));
    assert(last_pdu[6] == 1U);
}

static void mock_enable_ack(uint8_t unit)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = unit;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_ENABLE);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
}

static void set_feedback(uint8_t axis, uint32_t now_ms, int32_t counts);

static void test_multi_axis_home_offset_enables_all_before_move(void)
{
    reset_fixture();
    for (uint8_t axis = 0U; axis < 3U; ++axis)
        set_feedback(axis, 100U, 0);
    context.command.sequence = 1U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 0x0007U;
    context.command.acceleration = 100U;
    context.command.speed_rpm = 60U;
    context.command.timeout_ms = 60000U;
    context.command.axis_speed_rpm[0] = 60U;
    context.command.axis_speed_rpm[1] = 60U;
    context.command.axis_speed_rpm[2] = 60U;
    context.command.target_counts[0] = -54000;
    context.command.target_counts[1] = 197000;
    context.command.target_counts[2] = 700000;
    context.home_offset_phase = HOME_OFFSET_ENABLING;
    context.state = MKS_MOTION_STATE_DISPATCHING;

    mks_motion_coordinator_tick(100U);
    assert(context.rtu_pending);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);

    mock_enable_ack(GATEWAY_MKS_UNIT_ID_FIRST);
    mks_motion_coordinator_tick(101U);
    assert(context.home_offset_phase == HOME_OFFSET_ENABLING);
    assert(context.rtu_pending && last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);

    mock_enable_ack(GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    mks_motion_coordinator_tick(102U);
    assert(context.home_offset_phase == HOME_OFFSET_ENABLING);
    assert(context.rtu_pending && last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 2U);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);

    mock_enable_ack(GATEWAY_MKS_UNIT_ID_FIRST + 2U);
    mks_motion_coordinator_tick(103U);
    assert(context.home_offset_phase == HOME_OFFSET_PRIMING);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert(!context.rtu_pending || context.transaction != TRANSACTION_COMMAND);
    if (context.rtu_pending) {
        modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
    }

    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        set_feedback(axis, 203U, 0);
        context.fresh_position_mask |= (uint8_t)(1U << axis);
    }
    context.last_poll_ms = 203U;
    mks_motion_coordinator_tick(203U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == 0);
}

static void set_feedback(uint8_t axis, uint32_t now_ms, int32_t counts)
{
    context.poll_valid_mask[axis] = 0x03U;
    context.last_status_ms[axis] = now_ms;
    context.last_position_ms[axis] = now_ms;
    context.axis_status[axis] = MKS_STATUS_STOPPED;
    context.fresh_status_mask |= (uint8_t)(1U << axis);
    context.actual_counts[axis] = counts;
}

static bool trace_contains(uint8_t event)
{
    uint8_t index = motion_trace_tail;
    for (uint8_t count = 0U; count < motion_trace_count; ++count) {
        if (motion_trace[index].event == event) return true;
        index = (uint8_t)((index + 1U) % MKS_MOTION_TRACE_CAPACITY);
    }
    return false;
}

static void test_malformed_home_offset_ack_finishes_trace_for_each_phase(void)
{
    static const uint8_t phases[] = {
        HOME_OFFSET_SEEKING,
        HOME_OFFSET_ENABLING,
        HOME_OFFSET_PRIMING,
        HOME_OFFSET_MOVING
    };

    for (size_t i = 0U; i < sizeof(phases) / sizeof(phases[0]); ++i) {
        const uint8_t phase = phases[i];
        const uint8_t fault_event = phase == HOME_OFFSET_MOVING ?
                                    TRACE_MOVE_FAULT : TRACE_HOME_FAULT;
        reset_fixture();
        context.command.sequence = 77U;
        context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
        context.command.axis_mask = 1U;
        context.command.timeout_ms = 60000U;
        context.home_offset_phase = phase;
        context.state = MKS_MOTION_STATE_DISPATCHING;
        context.rtu_pending = true;
        context.transaction = TRANSACTION_COMMAND;
        context.command_axis = 0U;
        motion_trace_capture = true;
        motion_trace_start_ms = 100U;
        motion_trace_last_record_ms = 100U;
        motion_trace_axis = 0U;
        motion_trace_add(TRACE_HOME_REQUEST, 0U, 100U, 1U);
        mock_result = MODBUS_RTU_SUCCESS;
        mock_response_length = 0U;

        mks_motion_coordinator_tick(101U);

        assert(context.state == MKS_MOTION_STATE_FAULT);
        assert((context.fault & MKS_MOTION_FAULT_RTU) != 0U);
        assert(!motion_trace_capture);
        assert(motion_trace_report_pending);
        assert(trace_contains(TRACE_RTU_MALFORMED));
        assert(trace_contains(fault_event));
        bool malformed_identity_found = false;
        for (uint8_t count = 0U, index = motion_trace_tail;
             count < motion_trace_count;
             ++count, index = (uint8_t)((index + 1U) % MKS_MOTION_TRACE_CAPACITY)) {
            if (motion_trace[index].event == TRACE_RTU_MALFORMED) {
                assert(motion_trace[index].sequence == 77U);
                assert(motion_trace[index].command ==
                       MKS_MOTION_COMMAND_HOME_OFFSET);
                assert(motion_trace[index].home_phase == phase);
                malformed_identity_found = true;
                break;
            }
        }
        assert(malformed_identity_found);
        assert(emergency_stops == 1U);
    }

    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_MOVE_J;
    context.command.axis_mask = 1U;
    context.state = MKS_MOTION_STATE_DISPATCHING;
    context.rtu_pending = true;
    context.transaction = TRANSACTION_COMMAND;
    motion_trace_capture = true;
    motion_trace_start_ms = 100U;
    motion_trace_last_record_ms = 100U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_MOVE_REQUEST, 0U, 100U, 1U);
    mock_result = MODBUS_RTU_SUCCESS;
    mock_response_length = 0U;
    mks_motion_coordinator_tick(101U);
    assert(!motion_trace_capture);
    assert(motion_trace_report_pending);
    assert(trace_contains(TRACE_RTU_MALFORMED));
    assert(trace_contains(TRACE_MOVE_FAULT));
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert(emergency_stops == 1U);
}

static void test_malformed_go_home_ack_finishes_trace(void)
{
    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_GO_HOME;
    context.command.axis_mask = 1U;
    context.command.timeout_ms = 60000U;
    context.state = MKS_MOTION_STATE_DISPATCHING;
    context.rtu_pending = true;
    context.transaction = TRANSACTION_COMMAND;
    motion_trace_capture = true;
    motion_trace_start_ms = 100U;
    motion_trace_last_record_ms = 100U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_HOME_REQUEST, 0U, 100U, 1U);
    mock_result = MODBUS_RTU_SUCCESS;
    mock_response_length = 0U;

    mks_motion_coordinator_tick(101U);

    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_RTU) != 0U);
    assert(!motion_trace_capture);
    assert(motion_trace_report_pending);
    assert(trace_contains(TRACE_RTU_MALFORMED));
    assert(trace_contains(TRACE_HOME_FAULT));
    assert(!trace_contains(TRACE_MOVE_FAULT));
    assert(motion_trace[motion_trace_tail].sequence == 77U);
    assert(motion_trace[motion_trace_tail].command == MKS_MOTION_COMMAND_GO_HOME);
    assert(emergency_stops == 1U);
}

static void test_stop_finishes_active_home_trace_before_overwriting_identity(void)
{
    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 1U;
    context.home_offset_phase = HOME_OFFSET_ENABLING;
    context.state = MKS_MOTION_STATE_DISPATCHING;
    context.rtu_pending = true;
    context.transaction = TRANSACTION_COMMAND;
    motion_trace_capture = true;
    motion_trace_start_ms = 100U;
    motion_trace_last_record_ms = 100U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_HOME_REQUEST, 0U, 100U, 1U);

    mailbox.sequence = 78U;
    mailbox.command = MKS_MOTION_COMMAND_STOP;
    mailbox.axis_mask = 0x07U;
    mks_motion_coordinator_tick(200U);

    assert(context.command.command == MKS_MOTION_COMMAND_STOP);
    assert(context.accepted_sequence == 78U);
    assert(context.state == MKS_MOTION_STATE_STOPPING);
    assert(mock_safety_active);
    assert(emergency_stops == 1U);
    assert(!motion_trace_capture);
    assert(motion_trace_report_pending);
    assert(motion_trace_count >= 1U);
    assert(trace_contains(TRACE_HOME_INTERRUPTED));
    for (uint8_t count = 0U, index = motion_trace_tail;
         count < motion_trace_count;
         ++count, index = (uint8_t)((index + 1U) % MKS_MOTION_TRACE_CAPACITY)) {
        if (motion_trace[index].event == TRACE_HOME_INTERRUPTED) {
            assert(motion_trace[index].sequence == 77U);
            assert(motion_trace[index].command ==
                   MKS_MOTION_COMMAND_HOME_OFFSET);
            assert(motion_trace[index].home_phase == HOME_OFFSET_ENABLING);
            assert(motion_trace[index].auxiliary == 78U);
            break;
        }
    }

    reset_fixture();
    context.command.sequence = 88U;
    context.command.command = MKS_MOTION_COMMAND_GO_HOME;
    context.command.axis_mask = 1U;
    context.state = MKS_MOTION_STATE_EXECUTING;
    motion_trace_capture = true;
    motion_trace_start_ms = 100U;
    motion_trace_last_record_ms = 100U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_HOME_REQUEST, 0U, 100U, 1U);
    mailbox.sequence = 89U;
    mailbox.command = MKS_MOTION_COMMAND_STOP;
    mailbox.axis_mask = 0x07U;
    mks_motion_coordinator_tick(200U);
    assert(!motion_trace_capture);
    assert(motion_trace_report_pending);
    assert(trace_contains(TRACE_HOME_INTERRUPTED));
    bool interrupted_identity_found = false;
    for (uint8_t count = 0U, index = motion_trace_tail;
         count < motion_trace_count;
         ++count, index = (uint8_t)((index + 1U) % MKS_MOTION_TRACE_CAPACITY)) {
        if (motion_trace[index].event == TRACE_HOME_INTERRUPTED) {
            assert(motion_trace[index].sequence == 88U);
            assert(motion_trace[index].command == MKS_MOTION_COMMAND_GO_HOME);
            interrupted_identity_found = true;
            break;
        }
    }
    assert(interrupted_identity_found);
}

static void test_terminal_home_trace_drains_before_background_poll(void)
{
    const uint32_t now_ms = 1000U;

    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 1U;
    context.state = MKS_MOTION_STATE_DONE;
    motion_trace_capture = true;
    motion_trace_start_ms = now_ms - 20U;
    motion_trace_last_record_ms = now_ms - 20U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_HOME_REQUEST, 0U, now_ms - 20U, 1U);
    motion_trace_add(TRACE_HOME_SAMPLE, 0U, now_ms - 10U, 0U);
    motion_trace_finish();
    motion_trace_last_drain_ms = now_ms - MKS_MOTION_TRACE_DRAIN_MS;
    context.last_poll_ms = now_ms - MKS_BACKGROUND_POLL_MS;

    mks_motion_coordinator_tick(now_ms);

    assert(motion_trace_count == 1U);
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_STATUS ||
           context.transaction == TRANSACTION_POSITION ||
           context.transaction == TRANSACTION_IO_STATUS ||
           context.transaction == TRANSACTION_SPEED);
    mks_motion_coordinator_tick(now_ms);
    assert(motion_trace_count == 1U);
}

static void test_home_trace_drain_waits_for_terminal_and_safety_idle(void)
{
    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 1U;
    motion_trace_capture = true;
    motion_trace_start_ms = 100U;
    motion_trace_last_record_ms = 100U;
    motion_trace_axis = 0U;
    motion_trace_add(TRACE_HOME_REQUEST, 0U, 100U, 1U);
    motion_trace_finish();
    motion_trace_last_drain_ms = 100U;

    context.state = MKS_MOTION_STATE_EXECUTING;
    motion_trace_drain(100U + MKS_MOTION_TRACE_DRAIN_MS);
    assert(motion_trace_count == 1U);

    context.state = MKS_MOTION_STATE_DONE;
    mock_safety_active = true;
    motion_trace_drain(100U + MKS_MOTION_TRACE_DRAIN_MS);
    assert(motion_trace_count == 1U);

    mock_safety_active = false;
    context.rtu_pending = true;
    motion_trace_drain(100U + MKS_MOTION_TRACE_DRAIN_MS);
    assert(motion_trace_count == 1U);
}

static void begin_move(uint32_t now_ms)
{
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = 1000;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(now_ms);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);
    assert(context.rtu_pending);

    mock_response[0] = 1U;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(now_ms + 1U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
}

static void test_home_offset_sequence(void)
{
    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.fresh_position_mask |= 1U;
    context.home_config_valid_mask = 1U;
    context.home_config_ms[0] = 100U;

    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -55000;
    /* Simulate a slow HOME that uses almost the full timeout. The offset
     * stage must receive a fresh timeout after HOME + enable are complete. */
    mailbox.timeout_ms = 1000U;
    mks_motion_coordinator_tick(100U);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_GO_HOME);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_GO_HOME);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(101U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    /* Simulate the already-tested confirmation condition: fresh stopped
     * feedback, an observed limit assertion and a post-limit position read. */
    context.home_limit_seen_mask = 1U;
    context.home_post_limit_position_mask = 1U;
    context.home_stopped_samples[0] = MKS_HOME_STOP_CONFIRM_POLLS;
    context.fresh_status_mask |= 1U;
    context.last_status_ms[0] = 999U;
    context.axis_status[0] = MKS_STATUS_STOPPED;
    context.last_position_ms[0] = 999U;
    context.last_poll_ms = 999U;
    mks_motion_coordinator_tick(999U);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);
    assert(context.home_offset_phase == HOME_OFFSET_ENABLING);

    mks_motion_coordinator_tick(1000U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);
    assert(modbus_get_be16(&last_pdu[3]) == 1U);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_ENABLE);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    /* Faster background telemetry must not occupy the bus while this test
     * advances the immediate HOME+OFFSET command phase. */
    context.last_poll_ms = 1001U;
    mks_motion_coordinator_tick(1001U);
    assert(context.home_offset_phase == HOME_OFFSET_PRIMING);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert(context.timeout_started_ms == 1001U);
    assert(context.started_ms == 100U); /* HMI command age stays continuous. */

    set_feedback(0U, 1200U, 0);
    context.fresh_position_mask |= 1U;
    context.last_poll_ms = 1200U;
    mks_motion_coordinator_tick(1200U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == 0);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(1201U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert((context.home_prime_active_mask & 1U) != 0U);

    set_feedback(0U, 1301U, 0);
    context.fresh_position_mask |= 1U;
    context.home_prime_position_mask |= 1U;
    context.home_stopped_samples[0] = MKS_HOME_STOP_CONFIRM_POLLS;
    context.last_poll_ms = 1301U;
    mks_motion_coordinator_tick(1301U);
    assert(context.home_offset_phase == HOME_OFFSET_MOVING);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);

    mks_motion_coordinator_tick(1302U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert(modbus_get_be16(&last_pdu[3]) == 4U);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == -55000);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(1303U);

    set_feedback(0U, 1403U, -55000);
    context.fresh_position_mask |= 1U;
    context.last_poll_ms = 1403U;
    /* Overall elapsed time exceeds 1 s, but the final FC10 phase has its own budget. */
    mks_motion_coordinator_tick(1403U);
    assert(context.state == MKS_MOTION_STATE_DONE);
    assert(trace_contains(TRACE_HOME_OFFSET_DONE));
}

static void ack_home_prime(uint8_t axis, uint32_t now_ms)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = (uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis);
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    context.last_poll_ms = now_ms;
    mks_motion_coordinator_tick(now_ms);
    assert((context.home_prime_active_mask & (uint16_t)(1U << axis)) != 0U);
}

static void test_multi_axis_home_offset_prime_does_not_require_synchronous_freshness(void)
{
    reset_fixture();
    context.command.sequence = 1U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 0x0007U;
    context.command.acceleration = 100U;
    context.command.speed_rpm = 60U;
    context.command.timeout_ms = 60000U;
    context.command.target_counts[0] = -54000;
    context.command.target_counts[1] = 187000;
    context.command.target_counts[2] = 650000;
    context.command.axis_speed_rpm[0] = 60U;
    context.command.axis_speed_rpm[1] = 60U;
    context.command.axis_speed_rpm[2] = 60U;
    context.home_offset_phase = HOME_OFFSET_PRIMING;
    context.state = MKS_MOTION_STATE_EXECUTING;

    /* Only J1 is fresh initially. A multi-axis all-fresh gate would never
     * issue its prime until J2/J3 happen to refresh in the same scan window. */
    set_feedback(0U, 100U, 0);
    context.fresh_position_mask |= 0x01U;
    context.last_poll_ms = 100U;
    mks_motion_coordinator_tick(100U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    ack_home_prime(0U, 101U);

    /* Before J1's feedback is refreshed again, it ages out. J2's fresh
     * feedback must still let the sequencer prime J2 independently. */
    set_feedback(1U, 700U, 0);
    context.fresh_position_mask |= 0x02U;
    context.last_poll_ms = 700U;
    mks_motion_coordinator_tick(700U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    ack_home_prime(1U, 701U);

    set_feedback(2U, 1300U, 0);
    context.fresh_position_mask |= 0x04U;
    context.last_poll_ms = 1300U;
    mks_motion_coordinator_tick(1300U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 2U);
    ack_home_prime(2U, 1301U);
    assert(context.home_prime_issued_mask == 0x0007U);
    assert(context.home_prime_active_mask == 0x0007U);

    /* Offset is still interlocked on fresh post-prime position plus multiple
     * stopped status samples for every selected axis. */
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint8_t bit = (uint8_t)(1U << axis);
        set_feedback(axis, 1400U, 0);
        context.fresh_position_mask |= bit;
        context.home_prime_position_mask |= bit;
        context.home_stopped_samples[axis] = MKS_HOME_STOP_CONFIRM_POLLS;
    }
    context.last_poll_ms = 1402U;
    mks_motion_coordinator_tick(1402U);
    assert(context.home_offset_phase == HOME_OFFSET_MOVING);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);

    mks_motion_coordinator_tick(1403U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == -54000);
}

static void test_new_home_command_starts_a_fresh_motion_trace(void)
{
    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 1U;
    motion_trace_capture = true;
    motion_trace_start_ms = 10U;
    motion_trace_last_record_ms = 10U;
    motion_trace_add(TRACE_HOME_SAMPLE, 0U, 10U, 0U);
    motion_trace_report_pending = true;
    assert(motion_trace_count == 1U);

    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -54000;
    mailbox.timeout_ms = 60000U;
    mks_motion_coordinator_tick(200U);

    assert(motion_trace_count >= 1U);
    assert(motion_trace[motion_trace_tail].sequence == 1U);
    assert(motion_trace[motion_trace_tail].event == TRACE_HOME_REQUEST);
    assert(motion_trace_start_ms == 200U);
}

static void test_home_offset_retries_acknowledged_but_unstarted_target_once(void)
{
    reset_fixture();
    context.command.sequence = 1U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 0x0002U;
    context.command.acceleration = 100U;
    context.command.speed_rpm = 60U;
    context.command.axis_speed_rpm[1] = 60U;
    context.command.timeout_ms = 60000U;
    context.command.target_counts[1] = 197000;
    context.home_offset_phase = HOME_OFFSET_MOVING;
    context.home_offset_retry_monitor_mask = 0x0002U;
    context.home_offset_retry_start_counts[1] = 0;
    context.home_offset_retry_ack_ms[1] = 100U;
    context.state = MKS_MOTION_STATE_EXECUTING;
    context.timeout_started_ms = 100U;
    context.last_poll_ms = 850U;
    set_feedback(1U, 850U, 5);
    context.fresh_position_mask |= 0x02U;

    mks_motion_coordinator_tick(850U);
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_HOME_OFFSET_RETRY);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == 197000);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST + 1U;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(851U);
    assert(context.home_offset_retry_count[1] == 1U);
    assert((context.home_offset_retry_pending_mask & 0x0002U) == 0U);

    set_feedback(1U, 1601U, 5);
    context.last_poll_ms = 1601U;
    mks_motion_coordinator_tick(1601U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_TIMEOUT) != 0U);
    assert(emergency_stops == 1U);
}

static void test_first_move_after_home_enables_drive(void)
{
    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.home_move_enable_pending = true; /* Standalone HOME completed. */

    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -55000;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);

    assert(context.move_enable_phase);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);
    assert(modbus_get_be16(&last_pdu[3]) == 1U);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_ENABLE);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(101U);

    assert(!context.move_enable_phase);
    assert(!context.home_move_enable_pending);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == -55000);

    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(102U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
}

static void ack_single_enable(uint32_t now_ms)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_ENABLE);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(now_ms);
}

static void ack_absolute_move(uint32_t now_ms)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(now_ms);
}

static void test_reset_fault_reenables_unreferenced_jog(void)
{
    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.last_poll_ms = 100U;
    context.state = MKS_MOTION_STATE_FAULT;
    context.fault = MKS_MOTION_FAULT_TIMEOUT;

    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_RESET_FAULT;
    mailbox.axis_mask = 0x0007U;
    mks_motion_coordinator_tick(100U);
    assert(context.state == MKS_MOTION_STATE_IDLE);
    assert(context.home_move_enable_pending);

    /* Manual count jogs do not require HOME+OFFSET. After clearing a fault,
     * the coordinator must enable the drive before its absolute target. */
    mailbox.sequence = 2U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -1000;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(101U);

    assert(context.move_enable_phase && context.rtu_pending);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);
    ack_single_enable(102U);
    assert(context.rtu_pending && last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == -1000);
    ack_absolute_move(103U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
}

static void test_j1_home_offset_does_not_consume_backoff_retry_during_prime(void)
{
    reset_fixture();
    context.command.sequence = 1U;
    context.command.command = MKS_MOTION_COMMAND_HOME_OFFSET;
    context.command.axis_mask = 1U;
    context.command.acceleration = 100U;
    context.command.speed_rpm = 60U;
    context.command.axis_speed_rpm[0] = 60U;
    context.command.target_counts[0] = -54000;
    context.command.timeout_ms = 60000U;
    context.home_offset_phase = HOME_OFFSET_PRIMING;
    context.home_backoff_required_mask = 1U;
    context.home_backoff_monitor_mask = 1U;
    context.home_backoff_start_counts[0] = 0;
    context.home_backoff_ack_ms[0] = 100U;
    context.state = MKS_MOTION_STATE_EXECUTING;
    context.timeout_started_ms = 100U;
    context.last_poll_ms = 900U;
    set_feedback(0U, 900U, 0);
    context.fresh_position_mask = 1U;
    context.fresh_io_mask = 1U;
    context.last_io_ms[0] = 900U;
    context.axis_io_status[0] = 0U; /* Endstop remains asserted after HOME. */

    mks_motion_coordinator_tick(900U);

    /* During PRIME, the coordinator may send its intentional no-op prime,
     * but must not send the final offset as a J1-backoff retry. */
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_HOME_PRIME);
    assert(context.home_backoff_retry_count[0] == 0U);
    assert((context.home_backoff_retry_pending_mask & 1U) == 0U);

    /* Once the actual offset phase is active, the same stopped-at-limit
     * condition remains eligible for one direction-safe retry. */
    modbus_rtu_bridge_cancel();
    context.rtu_pending = false;
    context.transaction = TRANSACTION_NONE;
    context.home_offset_phase = HOME_OFFSET_MOVING;
    context.home_backoff_start_counts[0] = 0;
    context.home_backoff_ack_ms[0] = 100U;
    set_feedback(0U, 900U, 0);
    context.fresh_position_mask = 1U;
    context.fresh_io_mask = 1U;
    context.last_io_ms[0] = 900U;
    context.axis_io_status[0] = 0U;
    context.last_poll_ms = 900U;
    mks_motion_coordinator_tick(900U);
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_BACKOFF_RETRY);
    assert(context.home_backoff_retry_count[0] == 1U);
}

static void test_j1_post_home_limit_interlock_and_same_target_retry(void)
{
    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.home_backoff_required_mask = 1U;
    context.home_move_enable_pending = true;
    context.fresh_io_mask = 1U;
    context.last_io_ms[0] = 100U;
    context.axis_io_status[0] = 0U; /* Active-low IN_1 is still asserted. */

    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = 1000; /* Towards the limit: must be rejected. */
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert(context.fault == MKS_MOTION_FAULT_INVALID_COMMAND);
    /* A read-only background status poll may start in FAULT; the safety
     * property is that no motor write was issued for the rejected target. */
    assert(last_pdu_length == 0U ||
           last_pdu[0] == MODBUS_FC_READ_INPUT_REGISTERS);

    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.home_backoff_required_mask = 1U;
    context.home_move_enable_pending = true;
    context.fresh_io_mask = 1U;
    context.last_io_ms[0] = 100U;
    context.axis_io_status[0] = 0U;
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -1000; /* User-confirmed safe retract sign. */
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);
    assert(context.move_enable_phase && context.rtu_pending);
    ack_single_enable(101U);
    assert(context.rtu_pending && last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    ack_absolute_move(102U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert((context.home_backoff_monitor_mask & 1U) != 0U);
    /* The regular background poll can be scheduled immediately after the ACK;
     * drain it so this assertion covers the monitor's retry, not telemetry. */
    if (context.rtu_pending) {
        modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
    }

    /* Small encoder drift while the drive remains STOPPED is not proof that
     * the retract started; the bounded retry must resend the same target. */
    set_feedback(0U, 900U, -10);
    context.fresh_position_mask |= 1U;
    context.fresh_io_mask |= 1U;
    context.last_io_ms[0] = 900U;
    context.axis_io_status[0] = 0U;
    context.last_poll_ms = 900U;
    mks_motion_coordinator_tick(900U);
    assert((context.home_backoff_progress_mask & 1U) == 0U);
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_BACKOFF_RETRY);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) == -1000);
    ack_absolute_move(901U);
    assert(context.home_backoff_retry_count[0] == 1U);
    assert((context.home_backoff_retry_pending_mask & 1U) == 0U);

    /* Encoder movement away from the switch counts as progress; a fresh IN_1
     * release then removes the post-home interlock. */
    set_feedback(0U, 950U, -22);
    context.axis_status[0] = 2U; /* MKS reports that the drive is moving. */
    context.fresh_io_mask |= 1U;
    context.last_io_ms[0] = 950U;
    context.axis_io_status[0] = 0U;
    context.last_poll_ms = 950U;
    mks_motion_coordinator_tick(950U);
    assert((context.home_backoff_progress_mask & 1U) != 0U);

    context.rtu_pending = true;
    context.transaction = TRANSACTION_IO_STATUS;
    context.poll_axis = 0U;
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = 1U; /* active-low switch released */
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(951U);
    assert((context.home_backoff_required_mask & 1U) == 0U);
    assert((context.home_backoff_monitor_mask & 1U) == 0U);

    set_feedback(0U, 1001U, -1000);
    context.last_poll_ms = 1001U;
    mks_motion_coordinator_tick(1101U);
    assert(context.state == MKS_MOTION_STATE_DONE);
}

static void test_j1_post_home_backoff_faults_if_retry_still_stalls(void)
{
    reset_fixture();
    set_feedback(0U, 100U, 0);
    context.home_backoff_required_mask = 1U;
    context.home_move_enable_pending = true;
    context.fresh_io_mask = 1U;
    context.last_io_ms[0] = 100U;
    context.axis_io_status[0] = 0U;
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -1000;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);
    ack_single_enable(101U);
    ack_absolute_move(102U);
    if (context.rtu_pending) {
        modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
    }

    set_feedback(0U, 900U, 0);
    context.fresh_position_mask |= 1U;
    context.fresh_io_mask |= 1U;
    context.last_io_ms[0] = 900U;
    context.axis_io_status[0] = 0U;
    context.last_poll_ms = 900U;
    mks_motion_coordinator_tick(900U);
    assert(context.transaction == TRANSACTION_BACKOFF_RETRY);
    ack_absolute_move(901U);
    if (context.rtu_pending) {
        modbus_rtu_bridge_cancel();
        context.rtu_pending = false;
        context.transaction = TRANSACTION_NONE;
    }

    set_feedback(0U, 1652U, 0);
    context.fresh_position_mask |= 1U;
    context.fresh_io_mask |= 1U;
    context.last_io_ms[0] = 1652U;
    context.axis_io_status[0] = 0U;
    context.last_poll_ms = 1652U;
    mks_motion_coordinator_tick(1652U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_TIMEOUT) != 0U);
    assert(emergency_stops == 1U);
}

static void set_stop_status_response(uint8_t axis, uint8_t status)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = (uint8_t)(GATEWAY_MKS_UNIT_ID_FIRST + axis);
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = status;
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
}

static void test_stop_requires_all_drive_acks_and_fresh_stopped_status(void)
{
    reset_fixture();
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_STOP;
    mailbox.axis_mask = 0x07U;
    mks_motion_coordinator_tick(100U);
    assert(context.state == MKS_MOTION_STATE_STOPPING);
    assert(context.stop_feedback_verification_pending);
    assert(mock_safety_active);
    assert(emergency_stops == 1U);

    /* An incomplete per-drive ACK mask must never be published as DONE. */
    mock_safety_active = false;
    mock_safety_success_mask = 0x03U;
    mock_safety_failure_mask = 0x04U;
    mks_motion_coordinator_tick(120U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_RTU) != 0U);
    assert(!context.stop_feedback_verification_pending);
    assert(published_sequence == 1U);
    assert(published_stop_success_mask == 0x03U);
    assert(published_stop_failure_mask == 0x04U);

    /* Successful writes still are not terminal until each drive independently
     * returns a fresh STOPPED sample after the safety command. */
    reset_fixture();
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_STOP;
    mailbox.axis_mask = 0x07U;
    mks_motion_coordinator_tick(100U);
    mock_safety_active = false;
    mock_safety_success_mask = 0x07U;
    mks_motion_coordinator_tick(200U);
    assert(published_stop_success_mask == 0x07U);
    assert(published_stop_failure_mask == 0U);
    assert(published_status_age_ms[0] == UINT16_MAX);
    assert(context.stop_feedback_verification_started);
    assert(context.rtu_pending);
    assert(context.transaction == TRANSACTION_STATUS);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);

    set_stop_status_response(0U, MKS_STATUS_STOPPED);
    mks_motion_coordinator_tick(201U);
    assert((context.stop_confirmed_mask & 0x01U) != 0U);
    assert(context.state == MKS_MOTION_STATE_STOPPING);

    mks_motion_coordinator_tick(203U);
    assert(context.rtu_pending && last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    set_stop_status_response(1U, 2U); /* Still moving. */
    mks_motion_coordinator_tick(204U);
    assert((context.stop_confirmed_mask & 0x02U) == 0U);
    assert(context.state == MKS_MOTION_STATE_STOPPING);

    mks_motion_coordinator_tick(206U);
    assert(context.rtu_pending && last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 2U);
    set_stop_status_response(2U, MKS_STATUS_STOPPED);
    mks_motion_coordinator_tick(207U);
    assert(context.state == MKS_MOTION_STATE_STOPPING);
    mks_motion_coordinator_tick(209U);
    assert(context.rtu_pending && last_unit == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
    set_stop_status_response(1U, MKS_STATUS_STOPPED);
    mks_motion_coordinator_tick(210U);
    assert(context.stop_confirmed_mask == 0x07U);
    assert(context.state == MKS_MOTION_STATE_DONE);
    assert(!context.stop_feedback_verification_pending);
    assert(published_sequence == 1U);
    assert(published_stop_success_mask == 0x07U);
    assert(published_stop_failure_mask == 0U);
    assert(published_status_age_ms[0] != UINT16_MAX);
    assert(published_status_age_ms[1] != UINT16_MAX);
    assert(published_status_age_ms[2] != UINT16_MAX);
    assert(published_status_age_ms[1] == 0U);
}

static void test_stop_verification_timeout_is_fault_not_done(void)
{
    reset_fixture();
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_STOP;
    mailbox.axis_mask = 0x07U;
    mks_motion_coordinator_tick(100U);
    mock_safety_active = false;
    mock_safety_success_mask = 0x07U;
    mks_motion_coordinator_tick(200U);
    assert(context.stop_feedback_verification_started);

    mks_motion_coordinator_tick(200U + MKS_STOP_VERIFY_TIMEOUT_MS);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_TIMEOUT) != 0U);
    assert(!context.stop_feedback_verification_pending);
    assert(!context.rtu_pending);
}

static void test_position_age_publication_freshness_and_worst_axis(void)
{
    const uint32_t now_ms = 1000U;

    reset_fixture();
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint8_t bit = (uint8_t)(1U << axis);
        context.poll_valid_mask[axis] = 0x03U;
        context.fresh_status_mask |= bit;
        context.fresh_position_mask |= bit;
        context.last_status_ms[axis] = now_ms;
    }
    context.last_position_ms[0] = now_ms - 100U;
    context.last_position_ms[1] = now_ms - 250U;
    context.last_position_ms[2] = now_ms - 699U;

    publish(now_ms);
    assert(published_position_age_ms[0] == 100U);
    assert(published_position_age_ms[1] == 250U);
    assert(published_position_age_ms[2] == 699U);
    /* The map's IR120 aggregation chooses this largest fresh axis age. */
    assert(published_position_age_ms[2] > published_position_age_ms[1]);
    assert(published_position_age_ms[1] > published_position_age_ms[0]);

    /* Freshness is strict: the 700 ms sample is no longer publishable. */
    publish(now_ms + 1U);
    assert(published_position_age_ms[0] == 101U);
    assert(published_position_age_ms[1] == 251U);
    assert(published_position_age_ms[2] == UINT16_MAX);
    publish(now_ms + 2U);
    assert(published_position_age_ms[2] == UINT16_MAX);

    /* An encoder axis with no valid position sample is unavailable even when
     * its last-position timestamp happens to be new. */
    context.poll_valid_mask[1] &= 0xFDU;
    context.last_position_ms[1] = now_ms + 2U;
    publish(now_ms + 2U);
    assert(published_position_age_ms[1] == UINT16_MAX);

    /* Position age remains useful when status feedback alone is missing. */
    context.fresh_position_mask |= (uint8_t)(1U << 2U);
    context.last_position_ms[2] = now_ms + 2U;
    context.fresh_status_mask &= (uint8_t)~(1U << 2U);
    context.poll_valid_mask[2] = 0x02U; /* position valid, status unavailable */
    publish(now_ms + 3U);
    assert((context.online_mask & (uint16_t)(1U << 2U)) == 0U);
    assert(published_position_age_ms[2] == 1U);
}

static void test_xy_command_does_not_invalidate_recent_position_ages(void)
{
    const uint32_t now_ms = 2000U;
    gateway_motion_command_t command;

    reset_fixture();
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        context.poll_valid_mask[axis] = 0x03U;
        context.fresh_status_mask |= (uint8_t)(1U << axis);
        context.last_status_ms[axis] = now_ms;
    }
    context.last_position_ms[0] = now_ms - 36U;
    context.last_position_ms[1] = now_ms - 13U;
    context.last_position_ms[2] = now_ms - 20U;
    context.fresh_position_mask = 0x03U; /* XY refreshed; unselected J3 is not. */

    publish(now_ms);
    assert(context.online_mask == 0x07U);
    assert(published_position_age_ms[0] == 36U);
    assert(published_position_age_ms[1] == 13U);
    assert(published_position_age_ms[2] == 20U);

    memset(&command, 0, sizeof(command));
    command.sequence = 9U;
    command.command = MKS_MOTION_COMMAND_MOVE_J;
    command.axis_mask = 0x03U;
    command.acceleration = 100U;
    command.speed_rpm = 60U;
    command.axis_speed_rpm[0] = 60U;
    command.axis_speed_rpm[1] = 60U;
    command.timeout_ms = 5000U;
    accept_new_command(&command, now_ms + 1U);
    assert(context.fresh_position_mask == 0U);
    assert(context.fresh_status_mask == 0U);

    /* Command-phase freshness is reset, but the last known measurements still
     * have meaningful ages for telemetry until they age out or become invalid. */
    publish(now_ms + 2U);
    assert(context.online_mask == 0x07U);
    assert(published_position_age_ms[0] == 38U);
    assert(published_position_age_ms[1] == 15U);
    assert(published_position_age_ms[2] == 22U);
    for (uint8_t axis = 0U; axis < 3U; ++axis)
        assert(published_status_age_ms[axis] == 2U);

    /* Status validity is independent of the post-command completion mask too. */
    context.poll_valid_mask[1] &= 0xFEU;
    publish(now_ms + 2U);
    assert(published_status_age_ms[1] == UINT16_MAX);
    context.poll_valid_mask[1] |= 0x01U;
    context.last_status_ms[1] = now_ms - 698U;
    publish(now_ms + 2U);
    assert(published_status_age_ms[1] == UINT16_MAX);
    context.last_status_ms[1] = now_ms;

    /* An axis with no successful encoder sample remains unavailable. */
    context.poll_valid_mask[2] &= 0xFDU;
    publish(now_ms + 3U);
    assert(published_position_age_ms[2] == UINT16_MAX);
    assert((context.online_mask & 0x04U) == 0U);

    /* A formerly valid sample also becomes unavailable at the 700 ms bound. */
    context.poll_valid_mask[2] |= 0x02U;
    context.last_position_ms[2] = now_ms - 698U;
    publish(now_ms + 2U);
    assert(published_position_age_ms[2] == UINT16_MAX);
    assert((context.online_mask & 0x04U) == 0U);
}

static void test_feedback_stale_trace_preserves_per_axis_samples(void)
{
    const motion_trace_record_t *record;
    gateway_motion_command_t command;

    reset_fixture();
    memset(&command, 0, sizeof(command));
    command.sequence = 42U;
    command.command = MKS_MOTION_COMMAND_MOVE_J;
    command.axis_mask = 0x05U;
    command.acceleration = 80U;
    command.speed_rpm = 100U;
    command.axis_speed_rpm[0] = 100U;
    command.axis_speed_rpm[2] = 100U;
    command.target_counts[0] = 12345;
    command.target_counts[2] = -6789;
    command.timeout_ms = 5000U;

    /* J1 had both samples, but the public fresh bits aged out. J3 only ever
     * returned status. J2 is unselected and must not be blamed. */
    context.poll_valid_mask[0] = 0x03U;
    context.last_status_ms[0] = 300U;
    context.last_position_ms[0] = 299U;
    context.axis_status[0] = MKS_STATUS_STOPPED;
    context.actual_counts[0] = 1234;
    context.poll_valid_mask[2] = 0x01U;
    context.last_status_ms[2] = 995U;
    context.axis_status[2] = 2U;
    context.actual_counts[2] = -123;
    context.fresh_status_mask = 0x04U;
    context.last_rtu_unit = 3U;
    context.last_rtu_function = MODBUS_FC_READ_INPUT_REGISTERS;
    context.last_rtu_register = 0x0031U;
    context.last_rtu_quantity = 3U;
    context.last_rtu_result = MODBUS_RTU_FAILURE;
    context.last_rtu_elapsed_ms = 50U;

    accept_new_command(&command, 1000U);

    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert(context.fault == MKS_MOTION_FAULT_RTU);
    assert(context.accepted_sequence == 42U);
    assert(emergency_stops == 0U); /* stale command was rejected pre-dispatch */
    assert(last_pdu_length == 0U);
    assert(!motion_trace_capture && motion_trace_report_pending);
    assert(motion_trace_count == 2U);

    record = &motion_trace[motion_trace_tail];
    assert(record->event == TRACE_FEEDBACK_STALE && record->axis == 0U);
    assert(record->sequence == 42U && record->axis_mask == 0x05U);
    assert(record->auxiliary == 0x0AU); /* stale status and position */
    assert(strcmp(motion_trace_fault_reason(record->event,
                                            record->auxiliary),
                  "status+position-stale") == 0);
    assert(record->feedback_valid_mask == 0x03U);
    assert(record->feedback_fresh_mask == 0U);
    assert(record->status_age_ms == 700U && record->position_age_ms == 701U);
    assert(record->actual == 1234 && record->status == MKS_STATUS_STOPPED);
    assert(record->rtu_unit == 3U && record->rtu_register == 0x0031U);
    assert(record->rtu_result == MODBUS_RTU_FAILURE &&
           record->rtu_pending == 0U);
    assert(strcmp(motion_trace_rtu_result_name(record->rtu_result),
                  "failure") == 0);

    record = &motion_trace[(motion_trace_tail + 1U) %
                           MKS_MOTION_TRACE_CAPACITY];
    assert(record->event == TRACE_FEEDBACK_STALE && record->axis == 2U);
    assert(record->sequence == 42U && record->axis_mask == 0x05U);
    assert(record->auxiliary == FEEDBACK_STALE_POSITION_UNAVAILABLE);
    assert(strcmp(motion_trace_fault_reason(record->event,
                                            record->auxiliary),
                  "position-unavailable") == 0);
    assert(record->feedback_valid_mask == 0x01U);
    assert(record->feedback_fresh_mask == 0x01U);
    assert(record->status_age_ms == 5U && record->position_age_ms == UINT16_MAX);
    assert(record->actual == -123 && record->status == 2U);
}

static void test_execution_stale_trace_still_requests_safety_stop(void)
{
    const motion_trace_record_t *record;
    const uint32_t now_ms = 801U;

    reset_fixture();
    context.command.sequence = 77U;
    context.command.command = MKS_MOTION_COMMAND_MOVE_J;
    context.command.axis_mask = 0x02U;
    context.command.speed_rpm = 100U;
    context.command.axis_speed_rpm[1] = 100U;
    context.command.target_counts[1] = 9000;
    context.command.timeout_ms = 5000U;
    context.accepted_sequence = 77U;
    context.state = MKS_MOTION_STATE_EXECUTING;
    context.timeout_started_ms = 0U;
    context.last_poll_ms = now_ms;
    context.poll_valid_mask[1] = 0x03U;
    context.last_status_ms[1] = 100U;
    context.last_position_ms[1] = 100U;
    context.axis_status[1] = 3U;
    context.actual_counts[1] = -456;

    mks_motion_coordinator_tick(now_ms);

    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert((context.fault & MKS_MOTION_FAULT_RTU) != 0U);
    assert(emergency_stops == 1U);
    assert(motion_trace_count == 1U && motion_trace_report_pending);
    record = &motion_trace[motion_trace_tail];
    assert(record->event == TRACE_FEEDBACK_STALE && record->axis == 1U);
    assert(record->sequence == 77U && record->axis_mask == 0x02U);
    assert(record->auxiliary == 0x0AU);
    assert(record->feedback_valid_mask == 0x03U);
    assert(record->feedback_fresh_mask == 0U);
    assert(record->status_age_ms == 701U && record->position_age_ms == 701U);
    assert(record->actual == -456 && record->status == 3U);
}

typedef struct {
    unsigned int total;
    unsigned int status;
    unsigned int position;
    unsigned int speed[3];
    unsigned int io_status;
    unsigned int virtual_slots;
} poll_window_counts_t;

static void mock_poll_success_response(void)
{
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = last_unit;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    if (context.transaction == TRANSACTION_POSITION) {
        mock_response[2] = 6U;
        mock_response_length = 11U;
    } else {
        mock_response[2] = 2U;
        if (context.transaction == TRANSACTION_STATUS)
            mock_response[4] = context.state == MKS_MOTION_STATE_EXECUTING ?
                               0U : MKS_STATUS_STOPPED;
        mock_response_length = 7U;
    }
    mock_result = MODBUS_RTU_SUCCESS;
}

static poll_window_counts_t simulate_poll_window(bool moving,
                                                  bool trace_capture,
                                                  bool home_seek,
                                                  uint32_t duration_ms)
{
    poll_window_counts_t counts;
    memset(&counts, 0, sizeof(counts));
    reset_fixture();

    if (moving || home_seek) {
        context.state = MKS_MOTION_STATE_EXECUTING;
        context.command.command = home_seek ? MKS_MOTION_COMMAND_GO_HOME :
                                              MKS_MOTION_COMMAND_MOVE_J;
        context.command.axis_mask = 0x07U;
        context.command.timeout_ms = duration_ms + 10000U;
        context.timeout_started_ms = 0U;
        context.home_end_limit_mask = 0x07U;
        for (uint8_t axis = 0U; axis < 3U; ++axis) {
            set_feedback(axis, 0U, 0);
            context.axis_status[axis] = 0U;
            context.command.target_counts[axis] = 100000;
            context.command.axis_speed_rpm[axis] = 60U;
        }
        motion_trace_capture = trace_capture;
        motion_trace_last_sample_ms = 0U;
    }

    for (uint32_t now_ms = 0U; now_ms < duration_ms; ++now_ms) {
        const bool pending_before = context.rtu_pending;
        const uint8_t axis_before = context.poll_axis;
        const uint8_t field_before = context.poll_field;
        const uint32_t last_poll_before = context.last_poll_ms;

        if (pending_before &&
            elapsed(now_ms, context.rtu_started_ms, 5U))
            mock_poll_success_response();

        mks_motion_coordinator_tick(now_ms);

        if (!pending_before && context.rtu_pending) {
            counts.total++;
            switch (context.transaction) {
            case TRANSACTION_STATUS:
                counts.status++;
                break;
            case TRANSACTION_POSITION:
                counts.position++;
                break;
            case TRANSACTION_SPEED:
                counts.speed[context.poll_axis]++;
                break;
            case TRANSACTION_IO_STATUS:
                counts.io_status++;
                break;
            default:
                assert(false);
                break;
            }
        } else if (!pending_before && !context.rtu_pending &&
                   field_before == 2U && context.poll_field == 0U &&
                   context.poll_axis == (uint8_t)((axis_before + 1U) % 3U) &&
                   context.last_poll_ms != last_poll_before) {
            counts.virtual_slots++;
        }
    }
    return counts;
}

static void set_feedback_online_mask(uint8_t mask, uint32_t now_ms)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis)
        if ((mask & (uint8_t)(1U << axis)) != 0U)
            set_feedback(axis, now_ms, 0);
}

static void tick_without_poll(uint32_t now_ms)
{
    context.last_poll_ms = now_ms;
    mks_motion_coordinator_tick(now_ms);
}

static void begin_partial_feedback_outage(uint8_t survivor_axis)
{
    reset_fixture();
    for (uint8_t axis = 0U; axis < 3U; ++axis)
        set_feedback(axis, 100U, 0);
    tick_without_poll(100U);
    assert(context.ever_online_mask == 0x07U);

    set_feedback(survivor_axis, 801U, 0);
    tick_without_poll(801U);
    assert(context.ever_online_mask == 0x07U);
    assert(context.online_mask == (uint16_t)(1U << survivor_axis));
}

static void test_speed_poll_cap_reduces_requests_and_ignores_trace_override(void)
{
    const poll_window_counts_t idle =
        simulate_poll_window(false, false, false, 2500U);
    assert(idle.speed[0] <= 10U && idle.speed[1] <= 10U &&
           idle.speed[2] <= 10U);
    assert(idle.virtual_slots > 0U);
    assert(idle.total < 350U);

    const poll_window_counts_t moving =
        simulate_poll_window(true, false, false, 2500U);
    const poll_window_counts_t traced =
        simulate_poll_window(true, true, false, 2500U);
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        assert(moving.speed[axis] <= 10U);
        assert(traced.speed[axis] <= 10U);
        assert(moving.speed[axis] == traced.speed[axis]);
    }
    assert(moving.total < 160U);
    assert(traced.total < 160U);
}

static void test_speed_throttle_keeps_home_io_and_stop_status_polls(void)
{
    const poll_window_counts_t home =
        simulate_poll_window(false, true, true, 500U);
    assert(home.io_status >= 8U);
    assert(home.speed[0] == 0U && home.speed[1] == 0U &&
           home.speed[2] == 0U);

    reset_fixture();
    context.state = MKS_MOTION_STATE_STOPPING;
    context.stop_feedback_verification_pending = true;
    context.stop_feedback_verification_started = true;
    context.stop_confirmed_mask = 0x03U;
    context.poll_axis = 2U;
    context.poll_field = 2U;
    assert(start_poll(100U));
    assert(context.transaction == TRANSACTION_STATUS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_STATUS);
}

static void test_partial_outage_recovery_is_bounded_and_resets_after_full_restore(void)
{
    motion_trace_output_t output;

    /* Axis 3 survives to prove the partial-outage path is not unit-1-specific. */
    begin_partial_feedback_outage(2U);
    mock_uart_recovery_success = false;
    set_feedback_online_mask(0x04U, 1800U);
    tick_without_poll(1800U);
    assert(uart_recoveries == 0U);
    set_feedback_online_mask(0x04U, 1801U);
    tick_without_poll(1801U);
    assert(uart_recoveries == 1U);
    assert(emergency_stops == 0U);
    assert(mock_baud_rate == GATEWAY_RS485_BAUD_RATE);
    assert(motion_trace_output_pop(&output));
    assert(output.record.event == TRACE_BUS_RECOVERY_ATTEMPT);
    assert(output.record.feedback_valid_mask == 0x04U);
    assert(output.record.feedback_fresh_mask == 0x07U);
    assert(output.record.flags == 1U);
    assert(output.record.auxiliary == 0U); /* UART reinit failed. */

    /* A returning axis does not clear the continuous outage attempt budget. */
    set_feedback_online_mask(0x05U, 2000U);
    tick_without_poll(2000U);
    assert(context.online_mask == 0x05U);
    set_feedback_online_mask(0x05U, 6800U);
    tick_without_poll(6800U);
    assert(uart_recoveries == 1U);
    set_feedback_online_mask(0x05U, 6801U);
    tick_without_poll(6801U);
    assert(uart_recoveries == 2U);
    set_feedback_online_mask(0x05U, 11801U);
    tick_without_poll(11801U);
    assert(uart_recoveries == 3U);
    set_feedback_online_mask(0x05U, 16801U);
    tick_without_poll(16801U);
    assert(uart_recoveries == 3U);

    /* Only restoration of every previously seen axis resets the three-attempt cap. */
    set_feedback_online_mask(0x06U, 20000U);
    tick_without_poll(20000U);
    assert(context.online_mask == 0x06U);
    set_feedback_online_mask(0x07U, 21000U);
    tick_without_poll(21000U);
    assert(context.online_mask == 0x07U);
    set_feedback_online_mask(0x02U, 21901U);
    tick_without_poll(21901U);
    set_feedback_online_mask(0x02U, 22901U);
    tick_without_poll(22901U);
    assert(uart_recoveries == 4U);
    assert(emergency_stops == 0U);
}

static void test_partial_outage_recovery_waits_for_terminal_and_idle_transport(void)
{
    motion_trace_output_t output;

    begin_partial_feedback_outage(2U);
    context.state = MKS_MOTION_STATE_EXECUTING;
    context.command.command = MKS_MOTION_COMMAND_MOVE_J;
    context.command.axis_mask = 0x04U;
    context.command.timeout_ms = 60000U;
    context.timeout_started_ms = 801U;
    set_feedback_online_mask(0x04U, 1801U);
    context.axis_status[2] = 0U;
    tick_without_poll(1801U);
    assert(uart_recoveries == 0U);
    assert(emergency_stops == 0U);
    assert(motion_trace_output_count == 1U);
    tick_without_poll(1802U);
    assert(motion_trace_output_count == 1U); /* repeated active-state skip is rate limited */

    context.state = MKS_MOTION_STATE_IDLE;
    context.rtu_pending = true;
    context.transaction = TRANSACTION_STATUS;
    mock_result = MODBUS_RTU_PENDING;
    set_feedback_online_mask(0x04U, 1803U);
    tick_without_poll(1803U);
    assert(uart_recoveries == 0U);

    context.rtu_pending = false;
    context.transaction = TRANSACTION_NONE;
    mock_result = MODBUS_RTU_IDLE;
    set_feedback_online_mask(0x04U, 1804U);
    tick_without_poll(1804U);
    assert(uart_recoveries == 1U);
    assert(motion_trace_output_count == 2U);
    assert(motion_trace_output_pop(&output));
    assert(output.record.event == TRACE_BUS_RECOVERY_SKIPPED);
    assert(output.record.auxiliary == 1U); /* NOT_TERMINAL */
    assert(context.bus_recovery_skip_reason == 2U); /* RTU_BUSY is current. */
    assert(motion_trace_output_pop(&output));
    assert(output.record.event == TRACE_BUS_RECOVERY_ATTEMPT);

    begin_partial_feedback_outage(1U);
    context.state = MKS_MOTION_STATE_STOPPING;
    context.stop_feedback_verification_pending = true;
    context.stop_feedback_verification_started = true;
    context.stop_feedback_verification_started_ms = 1801U;
    set_feedback_online_mask(0x02U, 1801U);
    tick_without_poll(1801U);
    assert(uart_recoveries == 0U);
    assert(emergency_stops == 0U);
    assert(last_pdu_length == 0U);
}

static void test_partial_outage_skip_diagnostics_have_global_rate_limit(void)
{
    motion_trace_output_t output;

    begin_partial_feedback_outage(2U);
    set_feedback_online_mask(0x04U, 1801U);
    tick_without_poll(1801U);
    assert(uart_recoveries == 1U);
    assert(motion_trace_output_pop(&output));
    assert(output.record.event == TRACE_BUS_RECOVERY_ATTEMPT);

    for (uint32_t now_ms = 1802U; now_ms < 2802U; ++now_ms) {
        const bool transport_busy = (now_ms & 1U) == 0U;
        context.rtu_pending = transport_busy;
        context.transaction = transport_busy ? TRANSACTION_STATUS :
                                               TRANSACTION_NONE;
        mock_result = transport_busy ? MODBUS_RTU_PENDING : MODBUS_RTU_IDLE;
        set_feedback_online_mask(0x04U, now_ms);
        tick_without_poll(now_ms);
    }

    /* RTU_BUSY and COOLDOWN alternate every millisecond, but only one global
     * skip diagnostic is queued during this one-second window. */
    assert(motion_trace_output_count == 1U);
    assert(context.bus_recovery_skip_reason == 3U); /* COOLDOWN is current. */
    assert(motion_trace_output_pop(&output));
    assert(output.record.event == TRACE_BUS_RECOVERY_SKIPPED);
    assert(output.record.auxiliary == 2U); /* First reason was RTU_BUSY. */
}

int main(void)
{
    test_multi_axis_home_offset_command_validation();
    test_home_speed_writes_mks_register_and_preserves_config();
    test_multi_axis_home_offset_enables_all_before_move();
    test_home_offset_sequence();
    test_multi_axis_home_offset_prime_does_not_require_synchronous_freshness();
    test_new_home_command_starts_a_fresh_motion_trace();
    test_malformed_home_offset_ack_finishes_trace_for_each_phase();
    test_malformed_go_home_ack_finishes_trace();
    test_stop_finishes_active_home_trace_before_overwriting_identity();
    test_terminal_home_trace_drains_before_background_poll();
    test_home_trace_drain_waits_for_terminal_and_safety_idle();
    test_home_offset_retries_acknowledged_but_unstarted_target_once();
    test_first_move_after_home_enables_drive();
    test_reset_fault_reenables_unreferenced_jog();
    test_j1_home_offset_does_not_consume_backoff_retry_during_prime();
    test_j1_post_home_limit_interlock_and_same_target_retry();
    test_j1_post_home_backoff_faults_if_retry_still_stalls();
    test_stop_requires_all_drive_acks_and_fresh_stopped_status();
    test_stop_verification_timeout_is_fault_not_done();
    test_position_age_publication_freshness_and_worst_axis();
    test_xy_command_does_not_invalidate_recent_position_ages();
    test_feedback_stale_trace_preserves_per_axis_samples();
    test_execution_stale_trace_still_requests_safety_stop();
    test_speed_poll_cap_reduces_requests_and_ignores_trace_override();
    test_speed_throttle_keeps_home_io_and_stop_status_polls();
    test_partial_outage_recovery_is_bounded_and_resets_after_full_restore();
    test_partial_outage_recovery_waits_for_terminal_and_idle_transport();
    test_partial_outage_skip_diagnostics_have_global_rate_limit();

    /* A prior all-axis bus outage reinitializes only the local PSoC UART once
     * after a quiet interval; it does not emit motor commands. */
    reset_fixture();
    context.ever_online_mask = 0x07U;
    context.online_mask = 0U;
    context.bus_offline_timing = true;
    context.bus_offline_since_ms = 100U;
    mks_motion_coordinator_tick(1100U);
    assert(uart_recoveries == 1U);
    assert(emergency_stops == 0U);

    /* A transient status timeout retries the exact Unit/register once, then
     * a valid response restores feedback without resetting the drive. */
    reset_fixture();
    mks_motion_coordinator_tick(10U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_STATUS);
    const uint8_t first_poll_unit = last_unit;
    const uint8_t first_poll_pdu[5] = {
        last_pdu[0], last_pdu[1], last_pdu[2], last_pdu[3], last_pdu[4]
    };
    mock_result = MODBUS_RTU_FAILURE;
    mks_motion_coordinator_tick(11U);
    assert(!context.rtu_pending && context.poll_retry_count == 1U);
    mks_motion_coordinator_tick(30U);
    assert(!context.rtu_pending);
    mks_motion_coordinator_tick(31U);
    assert(context.rtu_pending && last_unit == first_poll_unit);
    assert(last_pdu_length == sizeof(first_poll_pdu));
    assert(memcmp(last_pdu, first_poll_pdu, sizeof(first_poll_pdu)) == 0);
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = first_poll_unit;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(32U);
    assert((context.poll_valid_mask[0] & 1U) != 0U);
    assert(context.poll_retry_count == 0U);

    reset_fixture();
    set_feedback(0U, 90U, 0);
    begin_move(100U);

    /* One missing reply on an active axis and another on an unrelated axis
     * must leave the move running while verified feedback is still fresh. */
    context.rtu_pending = true;
    context.transaction = TRANSACTION_STATUS;
    context.poll_axis = 0U;
    context.last_poll_ms = 101U;
    mock_result = MODBUS_RTU_FAILURE;
    mks_motion_coordinator_tick(102U);
    assert(published_state == MKS_MOTION_STATE_EXECUTING);
    assert((published_mask & 1U) != 0U);
    assert(emergency_stops == 0U);

    context.rtu_pending = true;
    context.transaction = TRANSACTION_POSITION;
    context.poll_axis = 1U;
    context.last_poll_ms = 102U;
    mock_result = MODBUS_RTU_FAILURE;
    mks_motion_coordinator_tick(103U);
    assert(published_state == MKS_MOTION_STATE_EXECUTING);
    assert(emergency_stops == 0U);

    /* A stopped status alone cannot complete a move without encoder target. */
    context.fresh_status_mask = 1U;
    context.last_status_ms[0] = 190U;
    context.axis_status[0] = MKS_STATUS_STOPPED;
    context.last_poll_ms = 200U;
    mks_motion_coordinator_tick(201U);
    assert(published_state == MKS_MOTION_STATE_EXECUTING);
    context.fresh_position_mask = 1U;
    context.last_position_ms[0] = 202U;
    context.actual_counts[0] = 990;
    context.last_poll_ms = 202U;
    mks_motion_coordinator_tick(203U);
    assert(published_state == MKS_MOTION_STATE_DONE);
    assert(emergency_stops == 0U);

    /* If selected-axis feedback really disappears, the bounded stop remains. */
    reset_fixture();
    set_feedback(0U, 90U, 0);
    begin_move(100U);
    context.last_poll_ms = 789U;
    mks_motion_coordinator_tick(790U);
    assert(published_state == MKS_MOTION_STATE_FAULT);
    assert((published_mask & 1U) == 0U);
    assert(emergency_stops == 1U);

    /* An uncertain absolute-write acknowledgement gets exactly one repeat
     * of the same target, then stops if the bus still cannot confirm it. */
    reset_fixture();
    set_feedback(0U, 90U, 0);
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = 1000;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);
    mock_result = MODBUS_RTU_FAILURE;
    mks_motion_coordinator_tick(101U);
    assert(published_state == MKS_MOTION_STATE_DISPATCHING);
    assert(!context.rtu_pending);
    assert(emergency_stops == 0U);
    mks_motion_coordinator_tick(120U);
    assert(!context.rtu_pending);
    mks_motion_coordinator_tick(121U);
    assert(context.rtu_pending);
    mock_result = MODBUS_RTU_FAILURE;
    mks_motion_coordinator_tick(122U);
    assert(published_state == MKS_MOTION_STATE_FAULT);
    assert(emergency_stops == 1U);

    /* Do not send a new move before any status/encoder evidence exists. */
    reset_fixture();
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(1000U);
    assert(published_state == MKS_MOTION_STATE_FAULT);
    assert(context.transaction != TRANSACTION_COMMAND);
    assert(emergency_stops == 0U);

    /* Read MKS homing config on demand, then verify HOME uses its cached,
     * valid direction/limit configuration and the MKS 0x0091 command. */
    reset_fixture();
    set_feedback(0U, 90U, 1234);
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_READ_HOME_CONFIG;
    mailbox.axis_mask = 1U;
    mks_motion_coordinator_tick(100U);
    assert(context.rtu_pending);
    assert(last_unit == GATEWAY_MKS_UNIT_ID_FIRST);
    assert(last_pdu_length == 5U && last_pdu[0] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_READ_CONFIG);
    assert(modbus_get_be16(&last_pdu[3]) == MKS_CONFIG_READ_REGISTERS);
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = last_unit;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 38U;
    mock_response[21] = 0U; /* HmTrig = active low */
    mock_response[22] = 1U; /* HmDir = CCW */
    mock_response[26] = 1U; /* EndLimit enabled */
    mock_response[32] = 0U; /* Hm_Mode = limit switch */
    mock_response[36] = 0U; /* limit-port remapping disabled */
    mock_response_length = 43U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(101U);
    assert(context.state == MKS_MOTION_STATE_DONE);
    assert((context.home_config_valid_mask & 1U) != 0U);
    assert((context.home_direction_mask & 1U) != 0U);
    assert((context.home_end_limit_mask & 1U) != 0U);
    assert((context.home_no_limit_mask & 1U) == 0U);

    mailbox.sequence = 2U;
    mailbox.command = MKS_MOTION_COMMAND_GO_HOME;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(102U);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);
    assert(last_pdu_length == 5U && last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_GO_HOME);
    assert(modbus_get_be16(&last_pdu[3]) == 1U);

    /* The FC06 echo only acknowledges the HOME request. Completion must
     * instead observe the configured active-low IN_1 limit, then two fresh
     * stopped samples. A stopped status with no limit must stay EXECUTING. */
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    modbus_put_be16(&mock_response[2], MKS_REG_GO_HOME);
    modbus_put_be16(&mock_response[4], 1U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(103U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    context.poll_axis = 0U;
    context.poll_field = 2U;
    context.last_poll_ms = 103U;
    mks_motion_coordinator_tick(113U);
    assert(context.transaction == TRANSACTION_IO_STATUS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_IO_STATUS);
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = 0U; /* already-active at HOME start */
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(114U);
    assert((context.home_limit_seen_mask & 1U) == 0U);
    assert((context.home_limit_released_mask & 1U) == 0U);

    context.poll_field = 0U;
    context.poll_axis = 0U;
    context.last_poll_ms = 114U;
    mks_motion_coordinator_tick(124U);
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(125U);
    assert(context.home_stopped_samples[0] == 0U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    context.poll_field = 2U;
    context.poll_axis = 0U;
    context.last_poll_ms = 125U;
    mks_motion_coordinator_tick(135U);
    mock_response[4] = 1U; /* switch released while MKS backs off */
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(136U);
    assert((context.home_limit_released_mask & 1U) != 0U);
    assert((context.home_limit_seen_mask & 1U) == 0U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    context.poll_field = 2U;
    context.poll_axis = 0U;
    context.last_poll_ms = 136U;
    mks_motion_coordinator_tick(146U);
    mock_response[4] = 0U; /* switch reasserts on the return to home */
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(147U);
    assert((context.home_limit_seen_mask & 1U) != 0U);
    assert(context.home_stopped_samples[0] == 0U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    context.poll_field = 1U;
    context.poll_axis = 0U;
    context.last_poll_ms = 147U;
    mks_motion_coordinator_tick(157U);
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 6U;
    memset(&mock_response[3], 0, 6U);
    mock_response_length = 11U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(158U);
    assert((context.home_post_limit_position_mask & 1U) != 0U);

    context.poll_field = 0U;
    context.poll_axis = 0U;
    context.last_poll_ms = 158U;
    mks_motion_coordinator_tick(168U);
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(169U);
    assert(context.home_stopped_samples[0] == 1U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);

    context.poll_field = 0U;
    context.poll_axis = 0U;
    context.last_poll_ms = 169U;
    mks_motion_coordinator_tick(179U);
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(180U);
    assert(context.home_stopped_samples[0] >= MKS_HOME_STOP_CONFIRM_POLLS);
    mks_motion_coordinator_tick(203U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert(context.rtu_pending && context.transaction == TRANSACTION_POSITION);

    /* HOME completion now primes the first post-home absolute move path with
     * the current encoder count. It must be acknowledged and then observed
     * at rest before HOME is reported complete. */
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 6U;
    mock_response_length = 11U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(204U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_HOME_PRIME);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert(modbus_get_be16(&last_pdu[3]) == 4U);
    assert((int32_t)(((uint32_t)last_pdu[10] << 24U) |
                     ((uint32_t)last_pdu[11] << 16U) |
                     ((uint32_t)last_pdu[12] << 8U) | last_pdu[13]) ==
           context.actual_counts[0]);
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(205U);
    assert(context.state == MKS_MOTION_STATE_EXECUTING);
    assert((context.home_prime_active_mask & 1U) != 0U);

    context.poll_axis = 0U;
    context.poll_field = 1U;
    context.last_poll_ms = 205U;
    mks_motion_coordinator_tick(215U);
    assert(context.transaction == TRANSACTION_POSITION);
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 6U;
    memset(&mock_response[3], 0, 6U);
    mock_response_length = 11U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(216U);
    assert((context.home_prime_position_mask & 1U) != 0U);

    context.poll_axis = 0U;
    context.poll_field = 0U;
    context.last_poll_ms = 216U;
    mks_motion_coordinator_tick(226U);
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 2U;
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_response_length = 7U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(227U);
    assert(context.home_stopped_samples[0] == 1U);
    context.poll_axis = 0U;
    context.poll_field = 0U;
    context.last_poll_ms = 227U;
    mks_motion_coordinator_tick(237U);
    mock_response[4] = MKS_STATUS_STOPPED;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(238U);
    assert(context.home_stopped_samples[0] >= MKS_HOME_STOP_CONFIRM_POLLS);
    context.poll_field = 1U;
    context.last_poll_ms = 238U;
    mks_motion_coordinator_tick(306U);
    assert(context.state == MKS_MOTION_STATE_DONE);
    assert(trace_contains(TRACE_HOME_REQUEST));
    assert(trace_contains(TRACE_HOME_ACK));
    assert(trace_contains(TRACE_HOME_PRIME_ACK));
    assert(trace_contains(TRACE_HOME_DONE));

    /* Reproduce the first-command-after-HOME case: a background position
     * read can still be in flight when HOME publishes DONE. The next Move
     * must wait for that read, then dispatch rather than being lost. */
    mailbox.sequence = 3U;
    mailbox.command = MKS_MOTION_COMMAND_MOVE_J;
    mailbox.axis_mask = 1U;
    mailbox.acceleration = 100U;
    mailbox.speed_rpm = 60U;
    mailbox.axis_speed_rpm[0] = 60U;
    mailbox.target_counts[0] = -1000; /* Retract from the active-low J1 home switch. */
    mailbox.timeout_ms = 5000U;
    if (context.rtu_pending) {
        assert(context.transaction == TRANSACTION_POSITION);
        memset(mock_response, 0, sizeof(mock_response));
        mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
        mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
        mock_response[2] = 6U;
        mock_response_length = 11U;
        mock_result = MODBUS_RTU_SUCCESS;
        mks_motion_coordinator_tick(307U);
    }
    mks_motion_coordinator_tick(308U);
    assert(context.state == MKS_MOTION_STATE_DISPATCHING);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_SINGLE_REGISTER);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ENABLE);
    ack_single_enable(309U);
    assert(context.rtu_pending && context.transaction == TRANSACTION_COMMAND);
    assert(last_pdu[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_ABSOLUTE_COORDINATE);
    assert(trace_contains(TRACE_MOVE_REQUEST));
    assert(trace_contains(TRACE_MOVE_TX));
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = GATEWAY_MKS_UNIT_ID_FIRST;
    mock_response[1] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&mock_response[2], MKS_REG_ABSOLUTE_COORDINATE);
    modbus_put_be16(&mock_response[4], 4U);
    mock_response_length = 8U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(310U);
    assert(trace_contains(TRACE_MOVE_ACK));

    /* noLimit mode is decoded and blocks homing because it seeks an obstacle. */
    reset_fixture();
    set_feedback(0U, 90U, 0);
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_READ_HOME_CONFIG;
    mailbox.axis_mask = 1U;
    mks_motion_coordinator_tick(100U);
    memset(mock_response, 0, sizeof(mock_response));
    mock_response[0] = last_unit;
    mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
    mock_response[2] = 38U;
    mock_response[32] = 1U;
    mock_response_length = 43U;
    mock_result = MODBUS_RTU_SUCCESS;
    mks_motion_coordinator_tick(101U);
    assert((context.home_no_limit_mask & 1U) != 0U);
    mailbox.sequence = 2U;
    mailbox.command = MKS_MOTION_COMMAND_GO_HOME;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(102U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert(context.fault == MKS_MOTION_FAULT_INVALID_COMMAND);

    /* HOME is denied unless a fresh config read confirmed EndLimit enabled. */
    reset_fixture();
    set_feedback(0U, 90U, 0);
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_GO_HOME;
    mailbox.axis_mask = 1U;
    mailbox.timeout_ms = 5000U;
    mks_motion_coordinator_tick(100U);
    assert(context.state == MKS_MOTION_STATE_FAULT);
    assert(context.fault == MKS_MOTION_FAULT_INVALID_COMMAND);
    assert(last_pdu_length != 0U &&
           modbus_get_be16(&last_pdu[1]) != MKS_REG_GO_HOME);

    /* Baud commissioning probes the rates supported by the dedicated SCB10
     * divider and restores the production rate after all 3 Unit IDs. */
    reset_fixture();
    /* Only Unit 1 has recent feedback: Units 2/3 may be offline at the
     * currently configured rate and still need to be discoverable. */
    set_feedback(0U, 100U, 0);
    mailbox.sequence = 1U;
    mailbox.command = MKS_MOTION_COMMAND_SCAN_BAUD;
    mailbox.axis_mask = 0x0007U;
    mks_motion_coordinator_tick(100U);
    assert(context.baud_scan_active && context.rtu_pending);
    assert(mock_baud_rate == 25000U);
    assert(last_unit == 1U && last_pdu[0] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(modbus_get_be16(&last_pdu[1]) == MKS_REG_STATUS);
    for (uint8_t probe = 0U; probe < 15U; ++probe) {
        assert(context.rtu_pending);
        memset(mock_response, 0, sizeof(mock_response));
        mock_response[0] = last_unit;
        mock_response[1] = MODBUS_FC_READ_INPUT_REGISTERS;
        mock_response[2] = 2U;
        mock_response[4] = MKS_STATUS_STOPPED;
        mock_response_length = 7U;
        mock_result = MODBUS_RTU_SUCCESS;
        mks_motion_coordinator_tick(101U + (uint32_t)probe * 2U);
        if (probe < 14U && !context.rtu_pending)
            mks_motion_coordinator_tick(102U + (uint32_t)probe * 2U);
    }
    assert(!context.baud_scan_active);
    assert(context.state == MKS_MOTION_STATE_DONE);
    assert(context.accepted_sequence == 1U);
    assert(mock_baud_rate == GATEWAY_RS485_BAUD_RATE);

    return 0;
}
#endif
