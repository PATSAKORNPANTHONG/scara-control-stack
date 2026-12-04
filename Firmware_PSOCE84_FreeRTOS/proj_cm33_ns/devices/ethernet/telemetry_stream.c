/*
 * Read-only telemetry transport, deliberately separate from Modbus/TCP.
 *
 * A client connects to GATEWAY_W5500_TELEMETRY_PORT and receives fixed binary
 * frames.  Acquisition time is represented by the gateway timestamp and the
 * per-source age/status registers already contained in the input image.
 * Frames are dropped instead of blocking when Modbus control is busy or the
 * client applies back-pressure. Logging does not wait for transmission or
 * refresh the PLC safety heartbeat; it still consumes bounded CPU/SPI time.
 */
#include "telemetry_stream.h"
#include "gateway_config.h"
#include "gateway_io_map.h"
#include "modbus_tcp_server.h"
#include "w5500_manager.h"
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TELEMETRY_HEADER_LENGTH (28U)
#define TELEMETRY_HOLDING_WORDS (120U)
#define TELEMETRY_PACKET_LENGTH \
    (TELEMETRY_HEADER_LENGTH + \
     (2U * (TELEMETRY_HOLDING_WORDS + GATEWAY_IO_TELEMETRY_INPUT_COUNT)))

#if TELEMETRY_HOLDING_WORDS > GATEWAY_IO_HOLDING_COUNT
#error "TLM1 holding-register count exceeds the gateway map snapshot"
#endif

#if TELEMETRY_PACKET_LENGTH > 512U
#error "Telemetry frame exceeds the W5500 manager I/O buffer"
#endif

static uint16_t holding_snapshot[GATEWAY_IO_HOLDING_COUNT];
static uint16_t input_snapshot[GATEWAY_IO_INPUT_COUNT];
static uint8_t packet[TELEMETRY_PACKET_LENGTH];
static uint32_t next_publish_ms;
static uint32_t sequence;
static uint32_t dropped_frames;
static uint32_t last_service_ms;

static bool reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

static void put_be16(uint8_t *destination, uint16_t value)
{
    destination[0] = (uint8_t)(value >> 8U);
    destination[1] = (uint8_t)value;
}

static void put_be32(uint8_t *destination, uint32_t value)
{
    destination[0] = (uint8_t)(value >> 24U);
    destination[1] = (uint8_t)(value >> 16U);
    destination[2] = (uint8_t)(value >> 8U);
    destination[3] = (uint8_t)value;
}

static bool build_packet(uint32_t now_ms)
{
    uint16_t coils;
    uint16_t discrete_inputs;
    size_t offset = TELEMETRY_HEADER_LENGTH;

    if (!gateway_io_map_snapshot(holding_snapshot,
                                 GATEWAY_IO_HOLDING_COUNT,
                                 input_snapshot,
                                 GATEWAY_IO_INPUT_COUNT,
                                 &coils, &discrete_inputs))
        return false;

    packet[0] = 'T'; packet[1] = 'L'; packet[2] = 'M'; packet[3] = '1';
    /* Schema 2 retains framing while map v8 assigns DI source identity. */
    put_be16(&packet[4], 2U);
    put_be16(&packet[6], TELEMETRY_HEADER_LENGTH);
    put_be32(&packet[8], sequence);
    put_be32(&packet[12], now_ms);
    put_be32(&packet[16], dropped_frames);
    put_be16(&packet[20], coils);
    put_be16(&packet[22], discrete_inputs);
    put_be16(&packet[24], TELEMETRY_HOLDING_WORDS);
    put_be16(&packet[26], GATEWAY_IO_TELEMETRY_INPUT_COUNT);

    for (size_t i = 0U; i < TELEMETRY_HOLDING_WORDS; ++i) {
        put_be16(&packet[offset], holding_snapshot[i]);
        offset += 2U;
    }
    for (size_t i = 0U; i < GATEWAY_IO_TELEMETRY_INPUT_COUNT; ++i) {
        put_be16(&packet[offset], input_snapshot[i]);
        offset += 2U;
    }
    return offset == sizeof(packet);
}

void telemetry_stream_init(void)
{
    next_publish_ms = 0U;
    sequence = 0U;
    dropped_frames = 0U;
    last_service_ms = UINT32_MAX;
}

void telemetry_stream_tick(uint32_t now_ms)
{
    uint8_t ignored[64];
    size_t ignored_length = 0U;
    const uint8_t socket_index = GATEWAY_W5500_TELEMETRY_SOCKET;

    /* SPI completion bursts may call this dozens of times in one tick.
     * Telemetry only needs one drain/deadline check per millisecond. */
    if (last_service_ms == now_ms) return;
    last_service_ms = now_ms;

    if (!w5500_manager_socket_established_at(socket_index)) return;

    /* Protocol is server-to-client only. Drain unexpected client bytes so
     * they cannot fill the W5500 RX buffer or be mistaken for Modbus. */
    (void)w5500_manager_socket_read(socket_index, ignored, sizeof(ignored),
                                    &ignored_length);

    if (!reached(now_ms, next_publish_ms)) return;
    next_publish_ms = now_ms + GATEWAY_TELEMETRY_PERIOD_MS;

    /* Control always wins. Drop this sampling opportunity rather than queue
     * stale snapshots behind a Modbus/RTU transaction or slow TCP peer. */
    if (modbus_tcp_server_control_pending() ||
        !w5500_manager_socket_write_ready(socket_index)) {
        dropped_frames++;
        return;
    }

    sequence++;
    if (!build_packet(now_ms) ||
        !w5500_manager_socket_write(socket_index, packet, sizeof(packet))) {
        dropped_frames++;
        return;
    }
    w5500_manager_note_socket_activity(socket_index, now_ms);
}

uint32_t telemetry_stream_sequence(void) { return sequence; }
uint32_t telemetry_stream_dropped_frames(void) { return dropped_frames; }
