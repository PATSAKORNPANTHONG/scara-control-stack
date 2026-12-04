/* Hardware-free contract tests for the Unit-100 metadata tag mailbox. */
#ifdef GATEWAY_PAYLOAD_TAG_TEST
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>

#include "gateway_io_map.h"
#include "modbus_protocol.h"

static unsigned int admission_calls;

static bool deny_admission(void)
{
    admission_calls++;
    return false;
}

static void put_word(uint8_t *pdu, uint16_t index, uint16_t value)
{
    modbus_put_be16(&pdu[6U + 2U * index], value);
}

static void put_u32(uint8_t *pdu, uint16_t index, uint32_t value)
{
    put_word(pdu, index, (uint16_t)(value >> 16U));
    put_word(pdu, index + 1U, (uint16_t)value);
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
    put_word(pdu, 0U, GATEWAY_TAG_SCHEMA_VERSION);
    put_word(pdu, 1U, revision);
    put_u32(pdu, 2U, session_id);
    put_u32(pdu, 4U, trial_id);
    put_word(pdu, 6U, phase);
    put_word(pdu, 7U, flags);
    put_u32(pdu, 8U, mass_mg);
}

static bool process(const uint8_t *pdu, size_t pdu_length,
                    uint8_t response[64], size_t *response_length)
{
    return gateway_io_map_process(pdu, pdu_length, response, 64U,
                                  response_length);
}

static void snapshot_holding(uint16_t holding[GATEWAY_IO_HOLDING_COUNT])
{
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
}

static void write_motion_command(uint16_t sequence, uint16_t command,
                                 uint16_t axis_mask)
{
    uint8_t pdu[32] = {0U};
    uint8_t response[64];
    size_t response_length = 0U;

    pdu[0] = MODBUS_FC_WRITE_MULTIPLE_REGISTERS;
    modbus_put_be16(&pdu[1], GATEWAY_MOTION_COMMAND_BASE_HR);
    modbus_put_be16(&pdu[3], 13U); /* HR96..HR108, including axis mask. */
    pdu[5] = 26U;
    put_word(pdu, 0U, sequence);
    put_word(pdu, 1U, command);
    put_word(pdu, 12U, axis_mask);
    assert(process(pdu, sizeof(pdu), response, &response_length));
    assert(response_length == 5U &&
           response[0] == MODBUS_FC_WRITE_MULTIPLE_REGISTERS);
}

static void publish_motion(uint16_t accepted_sequence, uint16_t state,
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

static gateway_io_map_tag_snapshot_t snapshot_datalog_tag(
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT])
{
    gateway_io_map_tag_snapshot_t tag;
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    int32_t positions[3];
    int16_t speeds[3];
    uint16_t position_ages[3];
    uint16_t speed_ages[3];
    uint16_t online_mask = 0U;
    uint16_t speed_valid_mask = 0U;

    assert(gateway_io_map_snapshot_datalog_with_tags(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, positions, speeds, position_ages,
        speed_ages, &online_mask, &speed_valid_mask, &tag));
    return tag;
}

static gateway_io_map_tag_snapshot_t snapshot_tag(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    return snapshot_datalog_tag(holding);
}

static void test_inference_survives_codesys_mailbox_retirement(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    gateway_io_map_init();
    publish_motion(10U, 3U, 1U);
    make_tag_write(write, 1U, 1U, 2U, GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z | GATEWAY_TAG_FLAG_INFERENCE,
                   0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(11U, 1U, 4U);
    publish_motion(11U, 2U, 1U);
    write_motion_command(0U, 0U, 0U);
    assert(snapshot_datalog_tag(holding).phase == GATEWAY_TAG_PHASE_LIFTING);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 11U);
    assert(holding[GATEWAY_MOTION_AXIS_MASK_HR] == 4U);
    snapshot_holding(holding);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 0U);
    publish_motion(11U, 2U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);
    publish_motion(11U, 3U, 1U);
    assert(snapshot_datalog_tag(holding).phase == GATEWAY_TAG_PHASE_FINISHED);
    assert(holding[GATEWAY_MOTION_COMMAND_CODE_HR] == 1U);
    publish_motion(12U, 2U, 1U);
    assert(snapshot_datalog_tag(holding).phase == GATEWAY_TAG_PHASE_FINISHED);
    assert(holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] == 0U);
}

static void test_exact_fc16_commit_and_coherent_datalog_snapshot(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    int32_t positions[3];
    int16_t speeds[3];
    uint16_t position_ages[3];
    uint16_t speed_ages[3];
    uint16_t online_mask = 0U;
    uint16_t speed_valid_mask = 0U;
    gateway_io_map_tag_snapshot_t tag;

    gateway_io_map_init();
    gateway_io_map_advance_time(123U, 0U);
    make_tag_write(write, 1U, 0x12345678U, 0x9ABCDEF0U,
                   GATEWAY_TAG_PHASE_PICKING, GATEWAY_TAG_FLAG_MASS_KNOWN,
                   2500000U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response_length == 5U && response[0] == write[0]);
    assert(modbus_get_be16(&response[1]) == GATEWAY_TAG_BASE_HR);
    assert(modbus_get_be16(&response[3]) == GATEWAY_TAG_WORDS);

    assert(gateway_io_map_snapshot_datalog_with_tags(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, positions, speeds, position_ages,
        speed_ages, &online_mask, &speed_valid_mask, &tag));
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 1U);
    assert(((uint32_t)holding[GATEWAY_TAG_SESSION_HR] << 16U |
            holding[GATEWAY_TAG_SESSION_HR + 1U]) == 0x12345678U);
    assert(((uint32_t)holding[GATEWAY_TAG_TRIAL_HR] << 16U |
            holding[GATEWAY_TAG_TRIAL_HR + 1U]) == 0x9ABCDEF0U);
    assert(holding[GATEWAY_TAG_PHASE_HR] == GATEWAY_TAG_PHASE_PICKING);
    assert(holding[GATEWAY_TAG_FLAGS_HR] == GATEWAY_TAG_FLAG_MASS_KNOWN);
    assert(((uint32_t)holding[GATEWAY_TAG_MASS_MG_HR] << 16U |
            holding[GATEWAY_TAG_MASS_MG_HR + 1U]) == 2500000U);
    assert(holding[GATEWAY_TAG_RESERVED0_HR] == 0U);
    assert(holding[GATEWAY_TAG_RESERVED1_HR] == 0U);
    assert(tag.revision == 1U && tag.session_id == 0x12345678U &&
           tag.trial_id == 0x9ABCDEF0U &&
           tag.phase == GATEWAY_TAG_PHASE_PICKING &&
           tag.flags == GATEWAY_TAG_FLAG_MASS_KNOWN &&
           tag.mass_mg == 2500000U && tag.timestamp_ms == 123U);

    gateway_io_map_advance_time(333U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(gateway_io_map_snapshot_datalog_with_tags(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, positions, speeds, position_ages,
        speed_ages, &online_mask, &speed_valid_mask, &tag));
    assert(tag.timestamp_ms == 123U); /* Exact duplicate is a no-op. */
}

static void test_atomic_range_and_admission_rejection(void)
{
    uint8_t write[30];
    uint8_t partial[10] = {
        MODBUS_FC_WRITE_MULTIPLE_REGISTERS,
        0U, (uint8_t)(GATEWAY_TAG_BASE_HR - 1U),
        0U, 2U, 4U, 0U, 1U, 0U, 2U
    };
    const uint8_t single_write[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER,
        (uint8_t)(GATEWAY_TAG_BASE_HR >> 8U),
        (uint8_t)GATEWAY_TAG_BASE_HR, 0U, 1U
    };
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t before[GATEWAY_IO_HOLDING_COUNT];
    uint16_t after[GATEWAY_IO_HOLDING_COUNT];

    gateway_io_map_init();
    make_tag_write(write, 1U, 1U, 2U, GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    snapshot_holding(before);

    assert(process(partial, sizeof(partial), response, &response_length));
    assert(response[0] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_ADDRESS);
    assert(process(single_write, sizeof(single_write), response,
                   &response_length));
    assert(response[0] ==
           (uint8_t)(MODBUS_FC_WRITE_SINGLE_REGISTER | 0x80U));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_ADDRESS);

    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    admission_calls = 0U;
    assert(gateway_io_map_process_with_admission(
        write, sizeof(write), response, sizeof(response), &response_length,
        deny_admission));
    assert(admission_calls == 1U);
    assert(response[0] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(response[1] == MODBUS_EX_SERVER_DEVICE_BUSY);
    snapshot_holding(after);
    assert(memcmp(before, after, sizeof(before)) == 0);
}

static void test_invalid_schema_flags_mass_and_clear_payloads_are_rejected(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t before[GATEWAY_IO_HOLDING_COUNT];
    uint16_t after[GATEWAY_IO_HOLDING_COUNT];

    gateway_io_map_init();
    make_tag_write(write, 1U, 1U, 2U, GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    snapshot_holding(before);

    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    put_word(write, 0U, 2U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING, 4U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING,
                   GATEWAY_TAG_FLAG_MASS_KNOWN,
                   GATEWAY_TAG_MAX_MASS_MG + 1U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 0U, 2U, GATEWAY_TAG_PHASE_PICKING, 0U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_CLEAR, 0U, 0U);
    put_word(write, 4U, 1U); /* Clear must zero session and trial IDs. */
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);
    make_tag_write(write, 2U, 1U, 2U, GATEWAY_TAG_PHASE_LIFTING, 0U, 0U);
    put_word(write, 10U, 1U); /* Reserved words remain zero. */
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[1] == MODBUS_EX_ILLEGAL_DATA_VALUE);

    snapshot_holding(after);
    assert(memcmp(before, after, sizeof(before)) == 0);
}

static void test_clear_preserves_only_schema_and_revision(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    gateway_io_map_init();
    gateway_io_map_advance_time(456U, 0U);
    make_tag_write(write, 1U, 0U, 0U, GATEWAY_TAG_PHASE_CLEAR, 0U, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 1U);
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);
}

static void test_apply_safe_preserves_tag_capability_and_clears_payload(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];

    gateway_io_map_init();
    make_tag_write(write, 7U, 0x12345678U, 0x9ABCDEF0U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_MASS_KNOWN |
                       GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z,
                   123400U);
    assert(process(write, sizeof(write), response, &response_length));
    gateway_io_map_advance_time(20U, 0U);

    gateway_io_map_apply_safe();
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_SCHEMA_HR] == GATEWAY_TAG_SCHEMA_VERSION);
    assert(holding[GATEWAY_TAG_REVISION_HR] == 7U);
    {
        const gateway_io_map_tag_snapshot_t tag = snapshot_tag();
        assert(tag.phase == GATEWAY_TAG_PHASE_CLEAR &&
               tag.timestamp_ms == 20U);
    }
    for (uint16_t i = GATEWAY_TAG_SESSION_HR;
         i <= GATEWAY_TAG_RESERVED1_HR; ++i)
        assert(holding[i] == 0U);
}

static void test_capture_next_z_uses_new_correlated_movej_and_keeps_request_image(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    gateway_io_map_tag_snapshot_t tag;
    const uint32_t session_id = 0x11223344U;
    const uint32_t trial_id = 0x00000021U;

    gateway_io_map_init();
    publish_motion(0x1234U, 3U, 1U); /* A pre-arm DONE is not this trial. */
    gateway_io_map_advance_time(100U, 0U);
    make_tag_write(write, 1U, session_id, trial_id,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    tag = snapshot_tag();
    assert(tag.phase == GATEWAY_TAG_PHASE_PICKING &&
           tag.timestamp_ms == 100U &&
           tag.flags == GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z);

    publish_motion(0x1234U, 3U, 1U); /* Old accepted sequence remains ignored. */
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_PICKING);

    write_motion_command(0x1235U, 1U, 0x0004U);
    gateway_io_map_advance_time(10U, 0U);
    publish_motion(0x1235U, 1U, 1U); /* Accepted before terminal ACK. */
    tag = snapshot_tag();
    assert(tag.phase == GATEWAY_TAG_PHASE_LIFTING &&
           tag.timestamp_ms == 100U);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_PHASE_HR] == GATEWAY_TAG_PHASE_PICKING &&
           holding[GATEWAY_TAG_FLAGS_HR] ==
               GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z);

    /* Replaying the original request is idempotent and cannot rearm. */
    assert(process(write, sizeof(write), response, &response_length));
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);

    /* A different trial cannot replace the active correlation window. */
    make_tag_write(write, 2U, session_id, trial_id + 1U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[0] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(response[1] == MODBUS_EX_SERVER_DEVICE_BUSY);

    publish_motion(0x1235U, 3U, 1U);
    tag = snapshot_tag();
    assert(tag.phase == GATEWAY_TAG_PHASE_FINISHED &&
           tag.timestamp_ms == 100U);

    /* A new revision for the finished trial cannot rearm that same trial. */
    make_tag_write(write, 2U, session_id, trial_id,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(response[0] ==
           (uint8_t)(MODBUS_FC_WRITE_MULTIPLE_REGISTERS | 0x80U));
    assert(response[1] == MODBUS_EX_SERVER_DEVICE_BUSY);

    /* Exact replay remains idempotent after auto completion. */
    make_tag_write(write, 1U, session_id, trial_id,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_FINISHED);
    snapshot_holding(holding);
    assert(holding[GATEWAY_TAG_PHASE_HR] == GATEWAY_TAG_PHASE_PICKING &&
           holding[GATEWAY_TAG_REVISION_HR] == 1U);

    /* A fresh trial snapshots current accepted sequence. The old DONE cannot
     * finish it; only a later accepted MoveJ on J3 can bind and finish. */
    make_tag_write(write, 2U, session_id, trial_id + 1U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_PICKING);
    publish_motion(0x1235U, 3U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_PICKING);
    write_motion_command(0x1236U, 1U, 0x0004U);
    publish_motion(0x1236U, 1U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);
    publish_motion(0x1236U, 3U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_FINISHED);
}

static void test_capture_next_z_aborts_on_wrong_axis_stop_changed_command_and_fault(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;
    const uint32_t session_id = 0x55667788U;

    gateway_io_map_init();
    publish_motion(10U, 3U, 1U);
    make_tag_write(write, 1U, session_id, 1U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(11U, 1U, 0x0002U); /* J2 is not Move Z. */
    publish_motion(11U, 1U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_ABORTED);

    gateway_io_map_init();
    publish_motion(20U, 3U, 1U);
    make_tag_write(write, 1U, session_id, 2U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(21U, 1U, 0x0004U);
    publish_motion(21U, 2U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);
    write_motion_command(22U, 1U, 0x0004U);
    publish_motion(22U, 2U, 1U); /* A different accepted sequence aborts. */
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_ABORTED);

    gateway_io_map_init();
    publish_motion(30U, 3U, 1U);
    make_tag_write(write, 1U, session_id, 3U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(31U, 1U, 0x0004U);
    publish_motion(31U, 2U, 1U);
    write_motion_command(32U, 4U, 0x0007U); /* STOP supersedes MoveJ. */
    publish_motion(32U, 5U, 4U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_ABORTED);

    gateway_io_map_init();
    publish_motion(40U, 3U, 1U);
    make_tag_write(write, 1U, session_id, 4U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(41U, 1U, 0x0004U);
    publish_motion(41U, 2U, 1U);
    publish_motion(41U, 4U, 1U); /* Fault after binding aborts. */
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_ABORTED);
}

static void test_capture_next_z_handles_sequence_wrap_and_manual_phase(void)
{
    uint8_t write[30];
    uint8_t response[64];
    size_t response_length = 0U;

    gateway_io_map_init();
    publish_motion(0xFFFFU, 3U, 1U);
    make_tag_write(write, 1U, 0xAABBCCDDU, 4U,
                   GATEWAY_TAG_PHASE_PICKING,
                   GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z, 0U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(0U, 1U, 0x0004U);
    publish_motion(0U, 1U, 1U); /* uint16 sequence wrap is valid. */
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);
    publish_motion(0U, 3U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_FINISHED);

    gateway_io_map_init();
    publish_motion(5U, 3U, 1U);
    make_tag_write(write, 1U, 0x01020304U, 1U,
                   GATEWAY_TAG_PHASE_LIFTING,
                   GATEWAY_TAG_FLAG_MASS_KNOWN, 120000U);
    assert(process(write, sizeof(write), response, &response_length));
    write_motion_command(6U, 1U, 0x0004U);
    publish_motion(6U, 2U, 1U);
    publish_motion(6U, 3U, 1U);
    assert(snapshot_tag().phase == GATEWAY_TAG_PHASE_LIFTING);
}

int main(void)
{
    test_exact_fc16_commit_and_coherent_datalog_snapshot();
    test_atomic_range_and_admission_rejection();
    test_invalid_schema_flags_mass_and_clear_payloads_are_rejected();
    test_clear_preserves_only_schema_and_revision();
    test_apply_safe_preserves_tag_capability_and_clears_payload();
    test_capture_next_z_uses_new_correlated_movej_and_keeps_request_image();
    test_inference_survives_codesys_mailbox_retirement();
    test_capture_next_z_aborts_on_wrong_axis_stop_changed_command_and_fault();
    test_capture_next_z_handles_sequence_wrap_and_manual_phase();
    puts("PASS: atomic FC16 payload tags, coherent CM55 metadata snapshot, validation and clear semantics");
    return 0;
}
#endif
