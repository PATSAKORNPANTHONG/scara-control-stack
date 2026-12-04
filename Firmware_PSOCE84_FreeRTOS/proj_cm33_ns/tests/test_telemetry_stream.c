/* Hardware-free contract test for the TLM1 schema-1 packet image. */
#ifdef TELEMETRY_STREAM_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "gateway_io_map.h"
#include "gateway_config.h"
#include "modbus_tcp_server.h"
#include "telemetry_stream.h"
#include "w5500_manager.h"

#define TEST_PACKET_CAPACITY (512U)
#define TEST_TLM1_LENGTH (510U)

static uint16_t holding_source[GATEWAY_IO_HOLDING_COUNT];
static uint16_t input_source[GATEWAY_IO_INPUT_COUNT];
static uint8_t written_packet[TEST_PACKET_CAPACITY];
static size_t written_length;
static size_t snapshot_calls;
static size_t write_calls;
static uint32_t last_noted_activity_ms;

static uint16_t get_be16(const uint8_t *data)
{
    return (uint16_t)(((uint16_t)data[0] << 8U) | data[1]);
}

static uint32_t get_be32(const uint8_t *data)
{
    return ((uint32_t)data[0] << 24U) |
           ((uint32_t)data[1] << 16U) |
           ((uint32_t)data[2] << 8U) |
           data[3];
}

bool gateway_io_map_snapshot(uint16_t *holding_destination,
                             size_t holding_capacity,
                             uint16_t *input_destination,
                             size_t input_capacity,
                             uint16_t *coil_bits,
                             uint16_t *discrete_input_bits)
{
    assert(holding_capacity == GATEWAY_IO_HOLDING_COUNT);
    assert(input_capacity == GATEWAY_IO_INPUT_COUNT);
    assert(holding_destination != NULL && input_destination != NULL);
    assert(coil_bits != NULL && discrete_input_bits != NULL);
    memcpy(holding_destination, holding_source, sizeof(holding_source));
    memcpy(input_destination, input_source, sizeof(input_source));
    *coil_bits = 0x1357U;
    *discrete_input_bits = 0x2468U;
    snapshot_calls++;
    return true;
}

bool modbus_tcp_server_control_pending(void)
{
    return false;
}

bool w5500_manager_socket_established_at(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_TELEMETRY_SOCKET);
    return true;
}

bool w5500_manager_socket_read(uint8_t socket_index, uint8_t *data,
                               size_t capacity, size_t *length)
{
    assert(socket_index == GATEWAY_W5500_TELEMETRY_SOCKET);
    assert(data != NULL && capacity >= 64U && length != NULL);
    *length = 0U;
    return true;
}

bool w5500_manager_socket_write_ready(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_TELEMETRY_SOCKET);
    return true;
}

bool w5500_manager_socket_write(uint8_t socket_index, const uint8_t *data,
                                size_t length)
{
    assert(socket_index == GATEWAY_W5500_TELEMETRY_SOCKET);
    assert(data != NULL && length <= sizeof(written_packet));
    memcpy(written_packet, data, length);
    written_length = length;
    write_calls++;
    return true;
}

void w5500_manager_note_socket_activity(uint8_t socket_index,
                                        uint32_t now_ms)
{
    assert(socket_index == GATEWAY_W5500_TELEMETRY_SOCKET);
    last_noted_activity_ms = now_ms;
}

static void test_tlm1_schema_1_keeps_legacy_holding_count(void)
{
    const uint32_t now_ms = 0x12345678U;
    const size_t input_offset = 28U + 2U * 120U;

    for (size_t index = 0U; index < GATEWAY_IO_HOLDING_COUNT; ++index)
        holding_source[index] = (uint16_t)(0x1000U + index);
    for (size_t index = 0U; index < GATEWAY_IO_INPUT_COUNT; ++index)
        input_source[index] = (uint16_t)(0x2000U + index);

    telemetry_stream_init();
    telemetry_stream_tick(now_ms);

    assert(snapshot_calls == 1U && write_calls == 1U);
    assert(telemetry_stream_sequence() == 1U);
    assert(telemetry_stream_dropped_frames() == 0U);
    assert(written_length == TEST_TLM1_LENGTH);
    assert(written_packet[0] == 'T' && written_packet[1] == 'L' &&
           written_packet[2] == 'M' && written_packet[3] == '1');
    assert(get_be16(&written_packet[4]) == 1U);
    assert(get_be16(&written_packet[6]) == 28U);
    assert(get_be32(&written_packet[8]) == 1U);
    assert(get_be32(&written_packet[12]) == now_ms);
    assert(get_be32(&written_packet[16]) == 0U);
    assert(get_be16(&written_packet[20]) == 0x1357U);
    assert(get_be16(&written_packet[22]) == 0x2468U);
    assert(get_be16(&written_packet[24]) == 120U);
    assert(get_be16(&written_packet[26]) == GATEWAY_IO_TELEMETRY_INPUT_COUNT);

    for (size_t index = 0U; index < 120U; ++index)
        assert(get_be16(&written_packet[28U + 2U * index]) ==
               holding_source[index]);
    /* HR120/121 are in the coherent map snapshot but absent from schema 1. */
    assert(get_be16(&written_packet[28U + 2U * 119U]) == holding_source[119U]);
    assert(get_be16(&written_packet[input_offset]) == input_source[0U]);
    for (size_t index = 0U; index < GATEWAY_IO_TELEMETRY_INPUT_COUNT; ++index)
        assert(get_be16(&written_packet[input_offset + 2U * index]) ==
               input_source[index]);
    assert(get_be16(&written_packet[written_length - 2U]) ==
           input_source[GATEWAY_IO_TELEMETRY_INPUT_COUNT - 1U]);
    assert(last_noted_activity_ms == now_ms);
}

int main(void)
{
    test_tlm1_schema_1_keeps_legacy_holding_count();
    return 0;
}
#endif
