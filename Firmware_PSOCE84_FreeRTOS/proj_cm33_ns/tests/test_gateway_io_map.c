/* Host/unit-test harness. Build separately with -DGATEWAY_IO_MAP_TEST. */
#ifdef GATEWAY_IO_MAP_TEST
#include <assert.h>
#include <stdint.h>
#include <string.h>
#include "gateway_io_map.h"
#include "../../shared/cm55_datalog_shared.h"

_Static_assert(GATEWAY_MOTION_FEEDBACK_MAX_AGE_MS == 700U,
               "Motion feedback freshness contract must be 700 ms");
_Static_assert(CM55_DATALOG_MKS_MAX_AGE_MS == 700U,
               "Cross-core MKS freshness contract must be 700 ms");

static void test_coil_roundtrip(void)
{
    uint8_t wr[] = {0x05U, 0x00U, 0x00U, 0xFFU, 0x00U};
    uint8_t rd[] = {0x01U, 0x00U, 0x00U, 0x00U, 0x01U};
    uint8_t out[16]; size_t n = 0U;
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(gateway_io_map_process(rd, sizeof(rd), out, sizeof(out), &n));
    assert(n == 3U && out[0] == 1U && (out[2] & 1U) != 0U);
}

static void test_do_range_is_exactly_four_coils(void)
{
    const uint8_t write_all[] = {0x0FU, 0U, 0U, 0U, 4U, 1U, 0x0FU};
    const uint8_t read_all[] = {0x01U, 0U, 0U, 0U, 4U};
    const uint8_t read_crossing[] = {0x01U, 0U, 3U, 0U, 2U};
    const uint8_t read_past_end[] = {0x01U, 0U, 0U, 0U, 5U};
    const uint8_t write_past_end[] = {0x05U, 0U, 4U, 0xFFU, 0U};
    const uint8_t write_multiple_crossing[] = {
        0x0FU, 0U, 3U, 0U, 2U, 1U, 3U
    };
    const uint8_t write_multiple_past_end[] = {
        0x0FU, 0U, 4U, 0U, 1U, 1U, 1U
    };
    const uint8_t write_multiple_over_count[] = {
        0x0FU, 0U, 0U, 0U, 5U, 1U, 0x1FU
    };
    uint8_t response[16];
    size_t response_length = 0U;

    gateway_io_map_apply_safe();
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_process(write_all, sizeof(write_all), response,
                                  sizeof(response), &response_length));
    assert(response_length == 5U && response[0] == 0x0FU);
    assert(gateway_io_map_get_coils() == 0x000FU);

    assert(gateway_io_map_process(read_all, sizeof(read_all), response,
                                  sizeof(response), &response_length));
    assert(response_length == 3U && response[0] == 0x01U &&
           response[1] == 1U && response[2] == 0x0FU);
    assert(gateway_io_map_process(read_crossing, sizeof(read_crossing),
                                  response, sizeof(response),
                                  &response_length));
    assert(response_length == 2U && response[0] == 0x81U &&
           response[1] == 0x02U);
    assert(gateway_io_map_process(read_past_end, sizeof(read_past_end),
                                  response, sizeof(response),
                                  &response_length));
    assert(response_length == 2U && response[0] == 0x81U &&
           response[1] == 0x02U);

    assert(gateway_io_map_process(write_past_end, sizeof(write_past_end),
                                  response, sizeof(response),
                                  &response_length));
    assert(response_length == 2U && response[0] == 0x85U &&
           response[1] == 0x02U);
    assert(gateway_io_map_get_coils() == 0x000FU);
    assert(gateway_io_map_process(write_multiple_crossing,
                                  sizeof(write_multiple_crossing), response,
                                  sizeof(response), &response_length));
    assert(response_length == 2U && response[0] == 0x8FU &&
           response[1] == 0x02U);
    assert(gateway_io_map_get_coils() == 0x000FU);
    assert(gateway_io_map_process(write_multiple_past_end,
                                  sizeof(write_multiple_past_end), response,
                                  sizeof(response), &response_length));
    assert(response_length == 2U && response[0] == 0x8FU &&
           response[1] == 0x02U);
    assert(gateway_io_map_get_coils() == 0x000FU);
    assert(gateway_io_map_process(write_multiple_over_count,
                                  sizeof(write_multiple_over_count), response,
                                  sizeof(response), &response_length));
    assert(response_length == 2U && response[0] == 0x8FU &&
           response[1] == 0x02U);
    assert(gateway_io_map_get_coils() == 0x000FU);
}

static void test_direct_keepalive_capability_is_always_advertised(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;

    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[81U] == (GATEWAY_STATUS_FC04_SESSION_KEEPALIVE |
                          GATEWAY_STATUS_MASKED_DO |
                          GATEWAY_STATUS_PAYLOAD_INFERENCE));

    gateway_io_map_set_gateway_status(GATEWAY_STATUS_VALID |
                                      GATEWAY_STATUS_STALE);
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[81U] == (GATEWAY_STATUS_VALID | GATEWAY_STATUS_STALE |
                          GATEWAY_STATUS_FC04_SESSION_KEEPALIVE |
                          GATEWAY_STATUS_MASKED_DO |
                          GATEWAY_STATUS_PAYLOAD_INFERENCE |
                          GATEWAY_STATUS_LAN_RELAY_READY));

    gateway_io_map_set_gateway_status(GATEWAY_STATUS_VALID);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert((input[81U] & GATEWAY_STATUS_LAN_RELAY_READY) != 0U);

    gateway_io_map_set_i2c_ready_mask(0xFFU);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[79U] == 0xFDU);

    gateway_io_map_apply_safe();
    gateway_io_map_set_gateway_status(GATEWAY_STATUS_VALID);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert((input[81U] & GATEWAY_STATUS_LAN_RELAY_READY) == 0U);
}

static unsigned masked_do_admission_calls;
static bool masked_do_admission_result;

static bool masked_do_test_admission(void)
{
    masked_do_admission_calls++;
    return masked_do_admission_result;
}

static size_t make_fc16(uint8_t *pdu, uint16_t start, uint16_t count,
                        const uint16_t *values)
{
    pdu[0] = 0x10U;
    pdu[1] = (uint8_t)(start >> 8U);
    pdu[2] = (uint8_t)start;
    pdu[3] = (uint8_t)(count >> 8U);
    pdu[4] = (uint8_t)count;
    pdu[5] = (uint8_t)(count * 2U);
    for (uint16_t index = 0U; index < count; ++index) {
        pdu[6U + index * 2U] = (uint8_t)(values[index] >> 8U);
        pdu[7U + index * 2U] = (uint8_t)values[index];
    }
    return (size_t)count * 2U + 6U;
}

static void assert_masked_do_state(uint16_t expected_coils,
                                   uint16_t expected_mask,
                                   uint16_t expected_value)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;

    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(coils == expected_coils);
    assert(input[GATEWAY_DO_MIRROR_IR] == expected_coils);
    assert(holding[GATEWAY_MASKED_DO_MASK_HR] == expected_mask);
    assert(holding[GATEWAY_MASKED_DO_VALUE_HR] == expected_value);
}

static void assert_masked_do_rejected_without_mutation(
    const uint8_t *pdu, size_t pdu_length, uint8_t exception_code,
    uint16_t expected_coils, uint16_t expected_mask, uint16_t expected_value)
{
    uint16_t holding_before[GATEWAY_IO_HOLDING_COUNT];
    uint16_t holding_after[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input_before[GATEWAY_IO_INPUT_COUNT];
    uint16_t input_after[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils_before = 0U;
    uint16_t coils_after = 0U;
    uint16_t discrete_before = 0U;
    uint16_t discrete_after = 0U;
    uint8_t response[16];
    size_t response_length = 0U;

    assert(gateway_io_map_snapshot(holding_before, GATEWAY_IO_HOLDING_COUNT,
                                   input_before, GATEWAY_IO_INPUT_COUNT,
                                   &coils_before, &discrete_before));
    masked_do_admission_calls = 0U;
    masked_do_admission_result = true;
    assert(gateway_io_map_process_with_admission(
        pdu, pdu_length, response, sizeof(response), &response_length,
        masked_do_test_admission));
    assert(response_length == 2U && response[0] == (uint8_t)(pdu[0] | 0x80U) &&
           response[1] == exception_code);
    assert(masked_do_admission_calls == 0U);
    assert(gateway_io_map_snapshot(holding_after, GATEWAY_IO_HOLDING_COUNT,
                                   input_after, GATEWAY_IO_INPUT_COUNT,
                                   &coils_after, &discrete_after));
    assert(memcmp(holding_before, holding_after, sizeof(holding_before)) == 0);
    assert(memcmp(input_before, input_after, sizeof(input_before)) == 0);
    assert(coils_before == coils_after && discrete_before == discrete_after);
    assert_masked_do_state(expected_coils, expected_mask, expected_value);
}

static void test_do_writes_are_busy_until_relay_ready(void)
{
    const uint8_t write_single[] = {0x05U, 0U, 1U, 0xFFU, 0U};
    const uint8_t write_multiple[] = {0x0FU, 0U, 0U, 0U, 4U, 1U, 0x0FU};
    const uint8_t invalid_single_address[] = {0x05U, 0U, 4U, 0xFFU, 0U};
    const uint8_t invalid_multiple_address[] = {
        0x0FU, 0U, 3U, 0U, 2U, 1U, 3U
    };
    const uint8_t read_coils[] = {0x01U, 0U, 0U, 0U, 4U};
    const uint16_t masked_values[2] = {0x000FU, 0x0005U};
    const uint16_t invalid_mask_values[2] = {0x0010U, 0x0010U};
    uint8_t request[16];
    uint8_t response[16];
    size_t request_length;
    size_t response_length = 0U;

    gateway_io_map_apply_safe();
    assert_masked_do_rejected_without_mutation(
        write_single, sizeof(write_single), 0x06U, 0U, 0U, 0U);
    assert_masked_do_rejected_without_mutation(
        write_multiple, sizeof(write_multiple), 0x06U, 0U, 0U, 0U);
    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               masked_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x06U, 0U, 0U, 0U);

    /* Offline state does not mask malformed or out-of-range request errors. */
    assert_masked_do_rejected_without_mutation(
        invalid_single_address, sizeof(invalid_single_address), 0x02U,
        0U, 0U, 0U);
    assert_masked_do_rejected_without_mutation(
        invalid_multiple_address, sizeof(invalid_multiple_address), 0x02U,
        0U, 0U, 0U);
    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               invalid_mask_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x03U, 0U, 0U, 0U);

    /* Coil reads remain available and report the requested, cleared image. */
    assert(gateway_io_map_process(read_coils, sizeof(read_coils), response,
                                  sizeof(response), &response_length));
    assert(response_length == 3U && response[0] == 0x01U &&
           response[1] == 1U && response[2] == 0U);
}

static void test_masked_do_atomic_writes(void)
{
    const uint16_t initial_coils = 0x000FU;
    const uint16_t mask = GATEWAY_MASKED_DO_ALLOWED_MASK;
    const uint16_t on_values[2] = {GATEWAY_MASKED_DO_ALLOWED_MASK,
                                   GATEWAY_MASKED_DO_ALLOWED_MASK};
    const uint16_t off_values[2] = {GATEWAY_MASKED_DO_ALLOWED_MASK, 0U};
    uint8_t seed_coils[] = {0x0FU, 0U, 0U, 0U, 4U, 1U, 0x0FU};
    uint8_t request[70];
    uint8_t response[16];
    size_t request_length;
    size_t response_length = 0U;

    gateway_io_map_apply_safe();
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_process(seed_coils, sizeof(seed_coils), response,
                                  sizeof(response), &response_length));
    assert(gateway_io_map_get_coils() == initial_coils);

    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               on_values);
    masked_do_admission_calls = 0U;
    masked_do_admission_result = true;
    assert(gateway_io_map_process_with_admission(
        request, request_length, response, sizeof(response), &response_length,
        masked_do_test_admission));
    assert(response_length == 5U && response[0] == 0x10U &&
           response[1] == 0U && response[2] == GATEWAY_MASKED_DO_MASK_HR &&
           response[3] == 0U && response[4] == 2U);
    assert(masked_do_admission_calls == 1U);
    assert_masked_do_state(0x000FU, mask, mask);

    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               off_values);
    masked_do_admission_calls = 0U;
    assert(gateway_io_map_process_with_admission(
        request, request_length, response, sizeof(response), &response_length,
        masked_do_test_admission));
    assert(response_length == 5U && response[0] == 0x10U);
    assert(masked_do_admission_calls == 1U);
    assert_masked_do_state(0U, mask, 0U);

    /* Restore a mixed coil image so the partial mask also proves that
     * unselected output bits are preserved. */
    assert(gateway_io_map_process(seed_coils, sizeof(seed_coils), response,
                                  sizeof(response), &response_length));
    assert(gateway_io_map_get_coils() == initial_coils);

    {
        const uint16_t one_output_on[2] = {0x0004U, 0x0004U};
        const uint16_t one_output_off[2] = {0x0004U, 0U};
        request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                                   one_output_on);
        assert(gateway_io_map_process(request, request_length, response,
                                      sizeof(response), &response_length));
        assert_masked_do_state(0x000FU, 0x0004U, 0x0004U);
        request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                                   one_output_off);
        assert(gateway_io_map_process(request, request_length, response,
                                      sizeof(response), &response_length));
        assert_masked_do_state(0x000BU, 0x0004U, 0U);
    }
}

static void test_masked_do_validation_admission_and_capacity(void)
{
    const uint16_t initial_coils = 0x000FU;
    const uint16_t valid_off_values[2] = {GATEWAY_MASKED_DO_ALLOWED_MASK, 0U};
    const uint16_t zero_mask_values[2] = {0U, 0U};
    const uint16_t out_of_range_mask_values[2] = {0x0010U, 0x0010U};
    const uint16_t value_outside_mask_values[2] = {0x0001U, 0x0002U};
    const uint16_t one_word_value[1] = {0U};
    const uint16_t crossing_values[3] = {0U, 0U, 0U};
    const uint8_t malformed_byte_count[] = {
        0x10U, 0U, 120U, 0U, 2U, 3U, 0U, 0U, 0U, 0U
    };
    const uint8_t truncated_request[] = {
        0x10U, 0U, 120U, 0U, 2U, 4U, 0U, 0U, 0U
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    uint8_t request[70];
    uint8_t response[16];
    size_t request_length;
    size_t response_length = 0U;

    assert(GATEWAY_IO_HOLDING_COUNT == 140U);
    assert(GATEWAY_IO_DO_COUNT == 4U);

    gateway_io_map_apply_safe();
    gateway_io_map_set_lan_relay_ready(true);
    {
        uint8_t seed_coils[] = {0x0FU, 0U, 0U, 0U, 4U, 1U, 0x0FU};
        assert(gateway_io_map_process(seed_coils, sizeof(seed_coils), response,
                                      sizeof(response), &response_length));
    }
    assert(gateway_io_map_get_coils() == initial_coils);

    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               valid_off_values);
    masked_do_admission_calls = 0U;
    masked_do_admission_result = false;
    assert(gateway_io_map_process_with_admission(
        request, request_length, response, sizeof(response), &response_length,
        masked_do_test_admission));
    assert(response_length == 2U && response[0] == 0x90U && response[1] == 0x06U);
    assert(masked_do_admission_calls == 1U);
    assert_masked_do_state(initial_coils, 0U, 0U);

    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               zero_mask_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x03U, initial_coils, 0U, 0U);

    /* Only DO1..DO4 may be selected by the masked write extension. */
    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               out_of_range_mask_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x03U, initial_coils, 0U, 0U);

    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 2U,
                               value_outside_mask_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x03U, initial_coils, 0U, 0U);
    assert_masked_do_rejected_without_mutation(
        malformed_byte_count, sizeof(malformed_byte_count), 0x03U,
        initial_coils, 0U, 0U);
    assert_masked_do_rejected_without_mutation(
        truncated_request, sizeof(truncated_request), 0x03U,
        initial_coils, 0U, 0U);

    {
        const uint8_t write_mask_single[] = {0x06U, 0U, 120U, 0U, 1U};
        const uint8_t write_value_single[] = {0x06U, 0U, 121U, 0U, 1U};
        assert_masked_do_rejected_without_mutation(
            write_mask_single, sizeof(write_mask_single), 0x02U,
            initial_coils, 0U, 0U);
        assert_masked_do_rejected_without_mutation(
            write_value_single, sizeof(write_value_single), 0x02U,
            initial_coils, 0U, 0U);
    }
    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 1U,
                               one_word_value);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x02U, initial_coils, 0U, 0U);
    request_length = make_fc16(request, GATEWAY_MASKED_DO_VALUE_HR, 1U,
                               one_word_value);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x02U, initial_coils, 0U, 0U);
    request_length = make_fc16(request, 119U, 2U, crossing_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x02U, initial_coils, 0U, 0U);
    request_length = make_fc16(request, 119U, 3U, crossing_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x02U, initial_coils, 0U, 0U);
    request_length = make_fc16(request, GATEWAY_MASKED_DO_MASK_HR, 3U,
                               crossing_values);
    assert_masked_do_rejected_without_mutation(
        request, request_length, 0x02U, initial_coils, 0U, 0U);

    assert(!gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT - 1U,
                                    input, GATEWAY_IO_INPUT_COUNT,
                                    &coils, &discrete_inputs));
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    {
        const uint8_t read_extension[] = {0x03U, 0U, 120U, 0U, 2U};
        const uint8_t read_past_end[] = {0x03U, 0U, 139U, 0U, 2U};
        assert(gateway_io_map_process(read_extension, sizeof(read_extension),
                                      response, sizeof(response),
                                      &response_length));
        assert(response_length == 6U && response[0] == 0x03U &&
               response[1] == 4U && response[2] == 0U &&
               response[3] == 0U && response[4] == 0U &&
               response[5] == 0U);
        assert(gateway_io_map_process(read_past_end, sizeof(read_past_end),
                                      response, sizeof(response),
                                      &response_length));
        assert(response_length == 2U && response[0] == 0x83U &&
               response[1] == 0x02U);
    }
}

static void test_range_rejection(void)
{
    uint8_t bad[] = {0x06U, 0x00U, 0x00U, 0x27U, 0x10U}; /* AO voltage 10000 is valid */
    uint8_t too_high[] = {0x06U, 0x00U, 0x00U, 0x27U, 0x11U};
    uint8_t out[16]; size_t n = 0U;
    assert(gateway_io_map_process(bad, sizeof(bad), out, sizeof(out), &n));
    assert(!gateway_io_map_process(too_high, sizeof(too_high), out, sizeof(out), &n) || out[0] == 0x86U);
}

static void test_bringup_command_echo(void)
{
    uint8_t wr[] = {0x06U, 0x00U, 0x3CU, 0x12U, 0x34U}; /* HR60 = 16#1234 */
    uint8_t rd[] = {0x04U, 0x00U, 0x38U, 0x00U, 0x06U}; /* IR56..61 */
    uint8_t out[32]; size_t n = 0U;

    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(gateway_io_map_take_heartbeat_event());
    gateway_io_map_set_bringup(123400U, 0x04U, true, true);
    assert(gateway_io_map_process(rd, sizeof(rd), out, sizeof(out), &n));
    assert(n == 14U && out[0] == 0x04U && out[1] == 12U);
    assert(out[2] == 0x12U && out[3] == 0x34U);
    assert(out[4] == 0xB7U && out[5] == 0x91U); /* 16#1234 XOR 16#A5A5 */
    assert(out[8] == 0x55U && out[9] == 0x00U);
    assert(out[10] == 0x00U && out[11] == 0x04U);
    assert(out[12] == 0x00U && out[13] == 0x07U);
}

static void test_home_config_readback_is_protected(void)
{
    uint8_t read[] = {0x03U, 0x00U, 0x70U, 0x00U, 0x04U}; /* HR112..115 */
    uint8_t write_single[] = {0x06U, 0x00U, 0x70U, 0x00U, 0x07U};
    uint8_t out[16];
    size_t n = 0U;

    gateway_io_map_publish_home_config(0x0002U, 0x0003U, 0x0002U, 0x0000U);
    assert(gateway_io_map_process(read, sizeof(read), out, sizeof(out), &n));
    assert(n == 10U && out[0] == 0x03U && out[1] == 8U);
    assert(out[2] == 0U && out[3] == 2U); /* Unit2 HmDir=CCW */
    assert(out[4] == 0U && out[5] == 3U); /* Units1/2 config valid */
    assert(out[6] == 0U && out[7] == 2U); /* Unit2 EndLimit enabled */
    assert(out[8] == 0U && out[9] == 0U); /* noLimit not set */
    assert(gateway_io_map_process(write_single, sizeof(write_single), out,
                                  sizeof(out), &n));
    assert(n == 2U && out[0] == 0x86U && out[1] == 0x02U);
}

static void test_baud_scan_results_are_read_only(void)
{
    uint8_t read[] = {0x03U, 0x00U, 0x74U, 0x00U, 0x04U}; /* HR116..119 */
    uint8_t write[] = {0x06U, 0x00U, 0x74U, 0x00U, 0x01U};
    uint8_t out[16];
    size_t n = 0U;
    gateway_io_map_publish_baud_scan(2U, 7U, 0x00123456U);
    assert(gateway_io_map_process(read, sizeof(read), out, sizeof(out), &n));
    assert(n == 10U && out[2] == 0U && out[3] == 2U);
    assert(out[4] == 0U && out[5] == 7U);
    assert(out[6] == 0U && out[7] == 0x12U);
    assert(out[8] == 0x34U && out[9] == 0x56U);
    assert(gateway_io_map_process(write, sizeof(write), out, sizeof(out), &n));
    assert(n == 2U && out[0] == 0x86U && out[1] == 0x02U);
}

static void test_motion_stop_feedback_registers(void)
{
    const int32_t target[3] = {101, -202, 303};
    const uint16_t axis_status[3] = {1U, 2U, 1U};
    const int16_t axis_speed[3] = {0, 12, -3};
    const uint16_t position_age[3] = {4U, 5U, 6U};
    const uint16_t speed_age[3] = {7U, 8U, 9U};
    const uint16_t status_age[3] = {12U, 34U, 56U};
    uint8_t read[] = {0x04U, 0x00U, 0x5BU, 0x00U, 0x05U}; /* IR91..95 */
    uint8_t out[16];
    size_t n = 0U;
    uint8_t read_position_age[] = {
        0x04U, 0x00U, 0x78U, 0x00U, 0x01U /* IR120 */
    };

    gateway_io_map_publish_motion(0x1234U, 0U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, position_age, speed_age, status_age,
        0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_process(read, sizeof(read), out, sizeof(out), &n));
    assert(n == 12U && out[0] == 0x04U && out[1] == 10U);
    assert(out[2] == 0U && out[3] == 12U);
    assert(out[4] == 0U && out[5] == 34U);
    assert(out[6] == 0U && out[7] == 56U);
    assert(out[8] == 0U && out[9] == 7U);
    assert(out[10] == 0U && out[11] == 0U);

    assert(gateway_io_map_process(read_position_age,
                                  sizeof(read_position_age),
                                  out, sizeof(out), &n));
    assert(n == 4U && out[0] == 0x04U && out[1] == 2U);
    assert(out[2] == 0U && out[3] == 6U); /* worst of the three axes */

    {
        const uint16_t stale_position_age[3] = {3U, UINT16_MAX, 7U};
        gateway_io_map_publish_motion(0x1235U, 0U, 4U, 0U, 0x07U, target,
            axis_status, axis_speed, stale_position_age, speed_age,
            status_age, 0x07U, 0x07U, 0U, 5U, 4U);
        assert(gateway_io_map_process(read_position_age,
                                      sizeof(read_position_age),
                                      out, sizeof(out), &n));
        assert(n == 4U && out[2] == 0xFFU && out[3] == 0xFFU);
    }
}

static void test_motion_publication_lag_preserves_encoder_freshness(void)
{
    const int32_t target[3] = {101, -202, 303};
    const uint16_t axis_status[3] = {1U, 2U, 1U};
    const int16_t axis_speed[3] = {0, 12, -3};
    const uint16_t position_age[3] = {10U, 20U, 30U};
    const uint16_t speed_age[3] = {40U, 50U, 60U};
    const uint16_t status_age[3] = {70U, 80U, 90U};
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    uint16_t online_mask = 0U;
    uint16_t speed_valid_mask = 0U;
    int32_t actual_counts[3];
    int16_t sampled_speed[3];
    uint16_t sampled_position_age[3];
    uint16_t sampled_speed_age[3];
    uint8_t full_map_read[] = {0x04U, 0U, 0U, 0U,
                               (uint8_t)GATEWAY_IO_INPUT_COUNT};
    uint8_t response[256];
    size_t response_length = 0U;

    gateway_io_map_init();
    gateway_io_map_test_set_clock(1000U);
    gateway_io_map_test_set_kernel_tick(1006U);
    assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                  response, sizeof(response),
                                  &response_length));

    /* The map tick can trail a same-boot publication by several scheduler
     * ticks. Preserve usable encoder ages and include that publication lag. */
    gateway_io_map_publish_motion(0x2001U, 1000U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, position_age, speed_age, status_age,
        0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(sampled_position_age[0] == 16U &&
           sampled_position_age[1] == 26U &&
           sampled_position_age[2] == 36U);
    assert(sampled_speed_age[0] == 46U &&
           sampled_speed_age[1] == 56U &&
           sampled_speed_age[2] == 66U);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 76U &&
           input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 86U &&
           input[GATEWAY_MOTION_STATUS_AGE_AXIS3_IR] == 96U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 36U);
    assert(speed_valid_mask == 0x07U && online_mask == 0x07U);

    {
        const uint16_t near_stale_position_age[3] = {693U, 694U, 695U};
        const uint16_t near_stale_speed_age[3] = {693U, 694U, 695U};
        const uint16_t near_stale_status_age[3] = {693U, 694U, 695U};

        /* A 6 ms lag makes 699 ms fresh and 700/701 ms unavailable. */
        gateway_io_map_publish_motion(0x2002U, 1000U, 4U, 0U, 0x07U,
            target, axis_status, axis_speed, near_stale_position_age,
            near_stale_speed_age, near_stale_status_age, 0x07U, 0x07U,
            0U, 5U, 4U);
        assert(gateway_io_map_snapshot_datalog(
            holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
            &coils, &discrete_inputs, actual_counts, sampled_speed,
            sampled_position_age, sampled_speed_age, &online_mask,
            &speed_valid_mask));
        assert(sampled_position_age[0] == 699U &&
               sampled_position_age[1] == UINT16_MAX &&
               sampled_position_age[2] == UINT16_MAX);
        assert(sampled_speed_age[0] == 699U &&
               sampled_speed_age[1] == UINT16_MAX &&
               sampled_speed_age[2] == UINT16_MAX);
        assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 699U &&
               input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == UINT16_MAX &&
               input[GATEWAY_MOTION_STATUS_AGE_AXIS3_IR] == UINT16_MAX);
        assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
        assert(speed_valid_mask == 0x01U);
    }

    /* A 6 ms valid lag straddling uint32 uptime wrap has the same result. */
    gateway_io_map_init();
    gateway_io_map_test_set_clock(4U);
    gateway_io_map_publish_motion(0x2003U, UINT32_MAX - 1U, 4U, 0U,
        0x07U, target, axis_status, axis_speed, position_age, speed_age,
        status_age, 0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(sampled_position_age[0] == 16U &&
           sampled_position_age[1] == 26U &&
           sampled_position_age[2] == 36U);
    assert(sampled_speed_age[0] == 46U &&
           sampled_speed_age[1] == 56U &&
           sampled_speed_age[2] == 66U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 36U);
    assert(speed_valid_mask == 0x07U);

    /* The age includes publication lag; 200 + 501 ms is unavailable. */
    gateway_io_map_init();
    gateway_io_map_test_set_clock(1006U);
    {
        const uint16_t age[3] = {200U, 200U, 200U};
        gateway_io_map_publish_motion(0x2004U, 505U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, age, age, age,
        0x07U, 0x07U, 0U, 5U, 4U);
    }
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(sampled_position_age[0] == UINT16_MAX &&
           sampled_speed_age[0] == UINT16_MAX);
    assert(speed_valid_mask == 0U);
}

static void test_motion_publication_lag_700ms_boundary(void)
{
    const int32_t target[3] = {1, -2, 3};
    const uint16_t axis_status[3] = {1U, 1U, 1U};
    const int16_t axis_speed[3] = {0, 0, 0};
    const uint16_t age[3] = {0U, 0U, 0U};
    const uint8_t full_map_read[] = {
        0x04U, 0U, 0U, 0U, (uint8_t)GATEWAY_IO_INPUT_COUNT
    };
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    uint16_t online_mask = 0U;
    uint16_t speed_valid_mask = 0U;
    int32_t actual_counts[3];
    int16_t sampled_speed[3];
    uint16_t sampled_position_age[3];
    uint16_t sampled_speed_age[3];
    uint8_t response[256];
    size_t response_length = 0U;

    for (uint32_t lag_ms = 699U; lag_ms <= 701U; ++lag_ms) {
        const uint16_t expected_age =
            lag_ms == 699U ? 699U : UINT16_MAX;

        gateway_io_map_init();
        gateway_io_map_test_set_clock(1000U);
        gateway_io_map_test_set_kernel_tick(1000U + lag_ms);
        assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                      response, sizeof(response),
                                      &response_length));
        gateway_io_map_publish_motion((uint16_t)lag_ms, 1000U, 4U, 0U,
            0x07U, target, axis_status, axis_speed, age, age, age,
            0x07U, 0U, 0U, 0U, 0U);
        assert(gateway_io_map_snapshot_datalog(
            holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
            &coils, &discrete_inputs, actual_counts, sampled_speed,
            sampled_position_age, sampled_speed_age, &online_mask,
            &speed_valid_mask));

        for (uint8_t axis = 0U; axis < 3U; ++axis) {
            assert(sampled_position_age[axis] == expected_age);
            assert(sampled_speed_age[axis] == expected_age);
            assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR + axis] ==
                   expected_age);
        }
        assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] ==
               expected_age);
        assert(speed_valid_mask == (lag_ms == 699U ? 0x07U : 0U));
    }
}

static void test_motion_feedback_ages_expire_without_publisher(void)
{
    const int32_t target[3] = {101, -202, 303};
    const uint16_t axis_status[3] = {1U, 2U, 1U};
    const int16_t axis_speed[3] = {0, 12, -3};
    const uint16_t position_age[3] = {699U, 699U, 20U};
    const uint16_t speed_age[3] = {699U, 100U, 20U};
    const uint16_t status_age[3] = {699U, 0U, 20U};
    const uint16_t fresh_position_age[3] = {5U, 6U, 7U};
    const uint16_t fresh_speed_age[3] = {5U, 6U, 7U};
    const uint16_t fresh_status_age[3] = {5U, 6U, 7U};
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    uint16_t online_mask = 0U;
    uint16_t speed_valid_mask = 0U;
    int32_t actual_counts[3];
    int16_t sampled_speed[3];
    uint16_t sampled_position_age[3];
    uint16_t sampled_speed_age[3];
    uint8_t full_map_read[] = {0x04U, 0U, 0U, 0U,
                               (uint8_t)GATEWAY_IO_INPUT_COUNT};
    uint8_t response[256];
    size_t response_length = 0U;

    assert(GATEWAY_IO_INPUT_COUNT == 125U);
    gateway_io_map_init();
    gateway_io_map_test_set_clock(0U);
    gateway_io_map_set_di_boot_identity(0x0123456789ABCDEFULL, true);
    gateway_io_map_publish_di(0xA55AU, 100U);
    gateway_io_map_publish_ai(0U, 0x1234U, 5678U, GATEWAY_STATUS_VALID);
    gateway_io_map_publish_ina_current(0U, -1234, GATEWAY_STATUS_VALID);
    gateway_io_map_publish_ina_aux(0U, 24000U, 123456U, 0x0005U);
    gateway_io_map_publish_motion(0x1234U, 0U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, position_age, speed_age, status_age,
        0x07U, 0x07U, 0U, 5U, 4U);

    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 699U);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 0U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 699U);
    assert(input[80U] == GATEWAY_IO_MAP_VERSION);
    assert(input[GATEWAY_DI_BOOT_NONCE_IR] == 0x0123U &&
           input[GATEWAY_DI_BOOT_NONCE_IR + 1U] == 0x4567U &&
           input[GATEWAY_DI_BOOT_NONCE_IR + 2U] == 0x89ABU &&
           input[GATEWAY_DI_BOOT_NONCE_IR + 3U] == 0xCDEFU);
    assert(sampled_position_age[0] == 699U &&
           sampled_position_age[1] == 699U &&
           sampled_position_age[2] == 20U);
    assert(sampled_speed_age[0] == 699U &&
           sampled_speed_age[1] == 100U &&
           sampled_speed_age[2] == 20U);
    assert(speed_valid_mask == 0x07U && online_mask == 0x07U);

    /* Simulate a stalled supervisor: the complete FC04 read itself ages the
     * motion image at the current kernel tick before serializing all 125 words. */
    gateway_io_map_test_set_kernel_tick(1U);
    assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                  response, sizeof(response),
                                  &response_length));
    assert(response_length == 252U && response[0] == 0x04U &&
           response[1] == 250U);
    assert(response[2U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 0xFFU);
    assert(response[3U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 0xFFU);
    assert(response[2U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 0U);
    assert(response[3U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 1U);
    assert(response[2U + 2U * GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] ==
           0xFFU);
    assert(response[3U + 2U * GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] ==
           0xFFU);
    assert(response[2U + 2U * GATEWAY_DI_SAMPLE_AGE_IR] == 0U &&
           response[3U + 2U * GATEWAY_DI_SAMPLE_AGE_IR] == 0U);

    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 1U);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS3_IR] == 21U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(sampled_position_age[0] == UINT16_MAX &&
           sampled_position_age[1] == UINT16_MAX &&
           sampled_position_age[2] == 21U);
    assert(sampled_speed_age[0] == UINT16_MAX &&
           sampled_speed_age[1] == 101U && sampled_speed_age[2] == 21U);
    assert(speed_valid_mask == 0x06U);
    assert(input[GATEWAY_DI_MIRROR_IR] == 0xA55AU);
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_VALID);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 0U);
    assert(input[0U] == 0x1234U && input[17U] == 5678U);
    assert(input[32U] == 0xFFFFU && input[33U] == (uint16_t)-1234);
    assert(input[38U] == 24000U);
    assert(input[41U] == 1U && input[42U] == (uint16_t)123456U);
    assert(input[68U] == GATEWAY_STATUS_VALID && input[76U] == 0x0005U);

    /* A late publication from tick 0 cannot revive a sample after map tick 1
     * already aged it to the 700 ms boundary. */
    gateway_io_map_publish_motion(0x1234U, 0U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, position_age, speed_age, status_age,
        0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);

    /* The supervisor catches up to the tick already applied by FC04. This
     * increments unrelated source ages but does not count motion age twice. */
    gateway_io_map_advance_time(1U, 1U);
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 1U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 1U);

    /* A genuinely newer publication is accepted. Move the map clock to just
     * before uint32 rollover, publish from that same epoch, then age across it. */
    gateway_io_map_test_set_clock(1U);
    gateway_io_map_publish_motion(0x1235U, 1U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, position_age, speed_age, status_age,
        0x07U, 0x07U, 0U, 5U, 4U);

    {
        const uint32_t before_wrap = UINT32_MAX - 10U;
        gateway_io_map_test_set_clock(before_wrap);
        gateway_io_map_publish_motion(0x1235U, before_wrap, 4U, 0U, 0x07U,
            target, axis_status, axis_speed, position_age, speed_age,
            status_age, 0x07U, 0x07U, 0U, 5U, 4U);
        gateway_io_map_test_set_kernel_tick(5U);
        assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                      response, sizeof(response),
                                      &response_length));
        const uint32_t elapsed_ms = 5U - before_wrap;
        assert(elapsed_ms == 16U);
    }
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 16U);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS3_IR] == 36U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(sampled_position_age[0] == UINT16_MAX &&
           sampled_position_age[1] == UINT16_MAX &&
           sampled_position_age[2] == 36U);
    assert(sampled_speed_age[0] == UINT16_MAX &&
           sampled_speed_age[1] == 116U &&
           sampled_speed_age[2] == 36U);
    assert(speed_valid_mask == 0x06U);

    /* The delayed supervisor reaches the already-applied snapshot tick without
     * advancing ages twice. */
    gateway_io_map_advance_time(16U, 17U);
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] == 16U);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(sampled_position_age[2] == 36U && sampled_speed_age[2] == 36U);

    /* Non-motion telemetry keeps its existing source-age behavior and values. */
    assert(input[GATEWAY_DI_MIRROR_IR] == 0xA55AU);
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_VALID);
    assert(input[0U] == 0x1234U);
    assert(input[16U] == 0U && input[17U] == 5678U);
    assert(input[32U] == 0xFFFFU && input[33U] == (uint16_t)-1234);
    assert(input[38U] == 24000U);
    assert(input[41U] == 1U && input[42U] == (uint16_t)123456U);
    assert(input[68U] == GATEWAY_STATUS_VALID);
    assert(input[76U] == 0x0005U);

    assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                  response, sizeof(response),
                                  &response_length));
    assert(response_length == 252U && response[0] == 0x04U &&
           response[1] == 250U);
    assert(response[2U + 2U * GATEWAY_DI_BOOT_NONCE_IR] == 0x01U &&
           response[3U + 2U * GATEWAY_DI_BOOT_NONCE_IR] == 0x23U);
    assert(response[2U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 1U)] == 0x45U &&
           response[3U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 1U)] == 0x67U);
    assert(response[2U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 2U)] == 0x89U &&
           response[3U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 2U)] == 0xABU);
    assert(response[2U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 3U)] == 0xCDU &&
           response[3U + 2U * (GATEWAY_DI_BOOT_NONCE_IR + 3U)] == 0xEFU);
    assert(response[2U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 0xFFU);
    assert(response[3U + 2U * GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 0xFFU);
    assert(response[2U + 2U * GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] ==
           0xFFU);
    assert(response[3U + 2U * GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] ==
           0xFFU);

    /* Aging the stale sentinel alone cannot wrap it back to a fresh number. */
    gateway_io_map_advance_time(600U, 617U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);

    /* map tick 605 vs publication tick 606 is the allowed scheduling order. */
    gateway_io_map_publish_motion(0x1236U, 606U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, fresh_position_age, fresh_speed_age,
        fresh_status_age, 0x07U, 0x07U, 0U, 5U, 4U);
    gateway_io_map_test_set_kernel_tick(606U);
    assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                  response, sizeof(response),
                                  &response_length));
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 8U);

    /* A clock offset greater than the one-tick ordering tolerance fails all
     * motion ages closed even when the supplied samples look fresh. */
    gateway_io_map_publish_motion(0x1237U, 608U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, fresh_position_age, fresh_speed_age,
        fresh_status_age, 0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);

    /* A map clock two ticks ahead is elapsed scheduling time. */
    gateway_io_map_test_set_kernel_tick(608U);
    assert(gateway_io_map_process(full_map_read, sizeof(full_map_read),
                                  response, sizeof(response),
                                  &response_length));
    gateway_io_map_publish_motion(0x1238U, 606U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, fresh_position_age, fresh_speed_age,
        fresh_status_age, 0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 9U);

    /* Re-aligned new sample publication makes the motion age available again. */
    gateway_io_map_publish_motion(0x1239U, 608U, 4U, 0U, 0x07U, target,
        axis_status, axis_speed, fresh_position_age, fresh_speed_age,
        fresh_status_age, 0x07U, 0x07U, 0U, 5U, 4U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == 7U);
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == 5U);

    gateway_io_map_init();
    assert(gateway_io_map_snapshot_datalog(
        holding, GATEWAY_IO_HOLDING_COUNT, input, GATEWAY_IO_INPUT_COUNT,
        &coils, &discrete_inputs, actual_counts, sampled_speed,
        sampled_position_age, sampled_speed_age, &online_mask,
        &speed_valid_mask));
    assert(input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] == UINT16_MAX);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(sampled_position_age[0] == UINT16_MAX &&
           sampled_speed_age[0] == UINT16_MAX);
}

static void test_ao_register_path(void)
{
    /* CODESYS-equivalent FC10: HR0=5000 mV, HR1=7500 mV. */
    uint8_t wr[] = {
        0x10U, 0x00U, 0x00U, 0x00U, 0x02U, 0x04U,
        0x13U, 0x88U, 0x1DU, 0x4CU
    };
    uint8_t rd[] = {0x04U, 0x00U, 0x30U, 0x00U, 0x04U};
    uint8_t out[16];
    size_t n = 0U;
    uint16_t ao1;
    uint16_t ao2;

    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(n == 5U && out[0] == 0x10U);
    assert(gateway_io_map_get_ao_command(0U, &ao1) && ao1 == 5000U);
    assert(gateway_io_map_get_ao_command(1U, &ao2) && ao2 == 7500U);
    assert(gateway_io_map_apply_calibration(4U, ao1) == 5000U);
    assert(gateway_io_map_apply_calibration(5U, ao2) == 7500U);

    gateway_io_map_set_ao_applied(0U, 5000U);
    gateway_io_map_set_ao_applied(1U, 7500U);
    assert(gateway_io_map_process(rd, sizeof(rd), out, sizeof(out), &n));
    assert(n == 10U && out[0] == 0x04U && out[1] == 8U);
    assert(out[2] == 0U && out[3] == 0U && out[4] == 0x13U && out[5] == 0x88U);
    assert(out[6] == 0U && out[7] == 0U && out[8] == 0x1DU && out[9] == 0x4CU);
}

static void set_register(uint8_t *request, uint16_t index, uint16_t value)
{
    request[6U + 2U * index] = (uint8_t)(value >> 8U);
    request[7U + 2U * index] = (uint8_t)value;
}

static void test_all_pulses_atomic_commit_and_safe_state(void)
{
    uint8_t wr[38] = {0x10U, 0x00U, 0x20U, 0x00U, 0x10U, 0x20U};
    uint8_t out[16];
    size_t n = 0U;
    uint16_t enable;
    uint32_t frequency;
    uint32_t count;

    /* HR32..47: all three channels enabled, 20 kHz, continuous, seq=1. */
    set_register(wr, 0U, 1U);
    set_register(wr, 1U, 1U);
    set_register(wr, 2U, 1U);
    set_register(wr, 4U, 20000U);
    set_register(wr, 6U, 20000U);
    set_register(wr, 8U, 20000U);
    set_register(wr, 15U, 1U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(n == 5U && out[0] == 0x10U);
    for (uint8_t ch = 0U; ch < 3U; ++ch) {
        assert(gateway_io_map_get_pulse(ch, &enable, &frequency, &count));
        assert(enable == 1U && frequency == 20000U && count == 0U);
    }

    /* Changing staging data without changing sequence must not re-commit. */
    set_register(wr, 0U, 0U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(gateway_io_map_get_pulse(0U, &enable, &frequency, &count));
    assert(enable == 1U);

    set_register(wr, 15U, 2U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(gateway_io_map_get_pulse(0U, &enable, &frequency, &count));
    assert(enable == 0U);
    assert(gateway_io_map_get_pulse(1U, &enable, &frequency, &count));
    assert(enable == 1U);

    /* Finite-count requests remain unsupported and must be rejected. */
    set_register(wr, 10U, 10U);
    set_register(wr, 15U, 3U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(n == 2U && out[0] == 0x90U && out[1] == 0x03U);

    gateway_io_map_apply_safe();
    for (uint8_t ch = 0U; ch < 3U; ++ch) {
        assert(gateway_io_map_get_pulse(ch, &enable, &frequency, &count));
        assert(enable == 0U && frequency == 0U && count == 0U);
    }
}

static void test_contiguous_input_image(void)
{
    const uint8_t set_do1[] = {0x05U, 0x00U, 0x00U, 0xFFU, 0x00U};
    const uint8_t read_all[] = {0x04U, 0x00U, 0x00U, 0x00U, 0x60U};
    uint8_t out[256];
    size_t n = 0U;

    gateway_io_map_set_di(0xA55AU);
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_process(set_do1, sizeof(set_do1), out,
                                  sizeof(out), &n));
    assert(gateway_io_map_process(read_all, sizeof(read_all), out,
                                  sizeof(out), &n));
    assert(n == 194U && out[0] == 0x04U && out[1] == 192U);
    assert(out[10] == 0xA5U && out[11] == 0x5AU); /* IR4 DI mirror. */
    assert(out[12] == 0x00U && out[13] == 0x01U); /* IR5 DO mirror. */
}

static void test_di_sample_quality_and_age(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;

    gateway_io_map_set_di(0xA55AU);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[80U] == GATEWAY_IO_MAP_VERSION);
    assert(input[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] == UINT16_MAX);
    assert(discrete_inputs == 0xA55AU);
    assert(input[GATEWAY_DI_MIRROR_IR] == 0xA55AU);
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_VALID);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 0U);

    gateway_io_map_advance_time(25U, 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 25U);

    /* The field-service failure path marks source 7 stale and age unknown. */
    gateway_io_map_set_source_age(7U, UINT16_MAX);
    gateway_io_map_set_status(7U, GATEWAY_STATUS_STALE);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_STALE);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == UINT16_MAX);

    /* A later good sample restores validity and restarts the age counter. */
    gateway_io_map_set_di(0x5AA5U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_VALID);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 0U);

    /* DI age stays explicit across the strict cutoff for consumers to apply. */
    gateway_io_map_advance_time(699U, 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_STATUS_IR] == GATEWAY_STATUS_VALID);
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 699U);
    gateway_io_map_advance_time(1U, 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 700U);
    gateway_io_map_advance_time(1U, 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[GATEWAY_DI_SAMPLE_AGE_IR] == 701U);
}

static void test_pulse1_servo_atomic_commit(void)
{
    uint8_t wr[44] = {0x10U, 0x00U, 0x20U, 0x00U, 0x13U, 0x26U};
    uint8_t out[16];
    size_t n = 0U;
    uint16_t enable;
    uint16_t mode;
    uint16_t width_us;
    uint32_t frequency;
    uint32_t count;

    /* HR32..50: Pulse 1 enabled, 50 Hz, continuous, sequence=10,
     * mode=servo and 1500 us field-side active-high pulse. */
    set_register(wr, 0U, 1U);
    set_register(wr, 4U, 50U);
    set_register(wr, 15U, 10U);
    set_register(wr, 17U, 1U);
    set_register(wr, 18U, 1500U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(n == 5U && out[0] == 0x10U);
    assert(gateway_io_map_get_pulse(0U, &enable, &frequency, &count));
    assert(enable == 1U && frequency == 50U && count == 0U);
    assert(gateway_io_map_get_pulse1_servo(&mode, &width_us));
    assert(mode == 1U && width_us == 1500U);

    /* Changed sequence with an out-of-range width must be rejected without
     * replacing the last committed servo command. */
    set_register(wr, 15U, 11U);
    set_register(wr, 18U, 3000U);
    assert(gateway_io_map_process(wr, sizeof(wr), out, sizeof(out), &n));
    assert(n == 2U && out[0] == 0x90U && out[1] == 0x03U);
    assert(gateway_io_map_get_pulse1_servo(&mode, &width_us));
    assert(mode == 1U && width_us == 1500U);
}

static void test_clear_do_only_preserves_ao_pulse_and_di(void)
{
    const uint8_t write_ao[] = {0x06U, 0U, 0U, 0x13U, 0x88U};
    const uint8_t write_coils[] = {0x0FU, 0U, 0U, 0U, 4U, 1U, 0x0FU};
    uint8_t write_pulse[38] = {0x10U, 0U, 0x20U, 0U, 0x10U, 0x20U};
    uint8_t response[16];
    size_t response_length = 0U;
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils = 0U;
    uint16_t discrete_inputs = 0U;
    uint16_t ao1;
    uint16_t pulse_enable;
    uint32_t pulse_frequency;
    uint32_t pulse_count;

    gateway_io_map_apply_safe();
    gateway_io_map_set_lan_relay_ready(true);
    assert(gateway_io_map_process(write_ao, sizeof(write_ao), response,
                                  sizeof(response), &response_length));
    set_register(write_pulse, 0U, 1U);
    set_register(write_pulse, 1U, 1U);
    set_register(write_pulse, 2U, 1U);
    set_register(write_pulse, 4U, 20000U);
    set_register(write_pulse, 6U, 20000U);
    set_register(write_pulse, 8U, 20000U);
    set_register(write_pulse, 15U, 1U);
    assert(gateway_io_map_process(write_pulse, sizeof(write_pulse), response,
                                  sizeof(response), &response_length));
    assert(gateway_io_map_process(write_coils, sizeof(write_coils), response,
                                  sizeof(response), &response_length));
    gateway_io_map_set_di(0xA55AU);

    gateway_io_map_clear_do();

    assert(gateway_io_map_get_coils() == 0U);
    assert(gateway_io_map_get_ao_command(0U, &ao1) && ao1 == 5000U);
    assert(gateway_io_map_get_pulse(0U, &pulse_enable, &pulse_frequency,
                                    &pulse_count));
    assert(pulse_enable == 1U && pulse_frequency == 20000U &&
           pulse_count == 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(coils == 0U && input[GATEWAY_DO_MIRROR_IR] == 0U);
    assert(discrete_inputs == 0xA55AU &&
           input[GATEWAY_DI_MIRROR_IR] == 0xA55AU);
}

int main(void)
{
    gateway_io_map_init();
    test_direct_keepalive_capability_is_always_advertised();
    test_do_range_is_exactly_four_coils();
    test_do_writes_are_busy_until_relay_ready();
    test_masked_do_atomic_writes();
    test_masked_do_validation_admission_and_capacity();
    test_coil_roundtrip();
    test_range_rejection();
    test_bringup_command_echo();
    test_home_config_readback_is_protected();
    test_baud_scan_results_are_read_only();
    test_motion_stop_feedback_registers();
    test_motion_publication_lag_preserves_encoder_freshness();
    test_motion_publication_lag_700ms_boundary();
    test_motion_feedback_ages_expire_without_publisher();
    test_ao_register_path();
    test_all_pulses_atomic_commit_and_safe_state();
    test_pulse1_servo_atomic_commit();
    test_clear_do_only_preserves_ao_pulse_and_di();
    test_contiguous_input_image();
    test_di_sample_quality_and_age();
    return 0;
}
#endif
