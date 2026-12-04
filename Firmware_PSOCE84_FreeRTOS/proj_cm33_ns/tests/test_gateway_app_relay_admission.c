/* Integration regression for disconnect handling before Unit-100 FC05 dispatch.
 * The application, relay service and map are production code; only the W5500,
 * Modbus TCP dispatcher, and unrelated cooperative services are mocked. */
#ifdef GATEWAY_APP_RELAY_ADMISSION_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifndef GATEWAY_W5500_DIAGNOSTICS
#define GATEWAY_W5500_DIAGNOSTICS (0U)
#endif

#include "../app/gateway_app.c"
#include "../devices/ethernet/lan_relay_service.h"
#include "../devices/ethernet/w5500_manager.h"
#include "../protocols/modbus/gateway_io_map.h"
#include "../protocols/modbus/modbus_protocol.h"

static bool manager_peer_established;
static uint32_t manager_peer_generation;
static bool manager_socket_write_ready;
static bool manager_online;
static bool manager_disconnect_on_tick;
static bool manager_disconnect_detected;
static unsigned int manager_tick_count;
static unsigned int relay_write_count;
static uint8_t relay_frames[4U][3U];
static bool dispatch_fc05;
static bool dispatch_completed;
static unsigned int write_admission_calls;

void w5500_manager_tick(uint32_t now_ms)
{
    (void)now_ms;
    manager_tick_count++;
    if (manager_disconnect_on_tick) {
        manager_peer_established = false;
        manager_peer_generation = 0U;
        manager_online = false;
        manager_disconnect_detected = true;
        manager_disconnect_on_tick = false;
    }
}

bool w5500_manager_online(void) { return manager_online; }

uint8_t w5500_manager_version(void) { return 0x04U; }

uint8_t w5500_manager_modbus_client_count(void) { return 0U; }

bool w5500_manager_socket_established_at(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return manager_peer_established;
}

uint32_t w5500_manager_socket_generation(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return manager_peer_generation;
}

bool w5500_manager_socket_write_ready(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return manager_socket_write_ready;
}

bool w5500_manager_socket_write(uint8_t socket_index, const uint8_t *data,
                                size_t length)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    assert(length == sizeof(relay_frames[0]));
    assert(relay_write_count < 4U);
    for (size_t i = 0U; i < length; ++i)
        relay_frames[relay_write_count][i] = data[i];
    relay_write_count++;
    manager_socket_write_ready = false;
    return true;
}

static bool admit_fc05_write(void)
{
    write_admission_calls++;
    return true;
}

/* Stand in for the TCP pump, but run the production FC05 map path at its
 * actual call site in gateway_app_poll_communication(). */
void modbus_tcp_server_tick(uint32_t now_ms)
{
    static const uint8_t write_do1_on[] = {
        MODBUS_FC_WRITE_SINGLE_COIL, 0U, 0U, 0xFFU, 0U
    };
    uint8_t response[8U];
    size_t response_length = 0U;

    (void)now_ms;
    if (!dispatch_fc05) return;

    assert(manager_disconnect_detected);
    assert(!manager_peer_established);
    assert(!lan_relay_service_connected());
    assert(gateway_io_map_get_coils() == 0U);
    assert((gateway_io_map_get_coils() & 1U) == 0U);

    assert(gateway_io_map_process_with_admission(
        write_do1_on, sizeof(write_do1_on), response, sizeof(response),
        &response_length, admit_fc05_write));
    assert(response_length == 2U);
    assert(response[0] == (MODBUS_FC_WRITE_SINGLE_COIL | 0x80U));
    assert(response[1] == MODBUS_EX_SERVER_DEVICE_BUSY);
    assert(write_admission_calls == 0U);
    assert(gateway_io_map_get_coils() == 0U);
    dispatch_completed = true;
    dispatch_fc05 = false;
}

void modbus_tcp_server_enter_safe_state(void) { }
void mks_motion_coordinator_apply_safe(void) { }
void mks_motion_coordinator_tick(uint32_t now_ms) { (void)now_ms; }
void modbus_rtu_bridge_request_mks_emergency_stop(void) { }
void modbus_rtu_bridge_tick(uint32_t now_ms) { (void)now_ms; }
uint8_t modbus_rtu_bridge_safety_success_mask(void) { return 0U; }
uint8_t modbus_rtu_bridge_safety_failure_mask(void) { return 0U; }
void telemetry_stream_tick(uint32_t now_ms) { (void)now_ms; }
void io_cache_set_w5500(uint8_t online) { (void)online; }

static uint16_t read_gateway_status(void)
{
    static const uint8_t read_status[] = {
        MODBUS_FC_READ_INPUT_REGISTERS, 0U, 81U, 0U, 1U
    };
    uint8_t response[8U];
    size_t response_length = 0U;

    assert(gateway_io_map_process(read_status, sizeof(read_status), response,
                                  sizeof(response), &response_length));
    assert(response_length == 4U);
    assert(response[0] == MODBUS_FC_READ_INPUT_REGISTERS);
    assert(response[1] == 2U);
    return (uint16_t)(((uint16_t)response[2] << 8U) | response[3]);
}

static void initialize_connected_relay_service(void)
{
    manager_peer_established = true;
    manager_peer_generation = 1U;
    manager_socket_write_ready = true;
    manager_online = true;
    relay_write_count = 0U;

    lan_relay_service_init();
    lan_relay_service_tick(10U);
    assert(relay_write_count == 1U);
    assert(relay_frames[0][1] == 0x09U);
    assert(!lan_relay_service_connected());

    manager_socket_write_ready = true;
    lan_relay_service_tick(11U);
    assert(relay_write_count == 1U);
    assert(relay_frames[0][0] == 0U);
    assert(relay_frames[0][2] == 0xFFU);
    assert(lan_relay_service_connected());
    assert((read_gateway_status() & GATEWAY_STATUS_LAN_RELAY_READY) != 0U);
}

static void test_disconnect_clears_do_and_rejects_fc05_before_dispatch(void)
{
    static const uint8_t write_do1_on[] = {
        MODBUS_FC_WRITE_SINGLE_COIL, 0U, 0U, 0xFFU, 0U
    };
    uint8_t response[8U];
    size_t response_length = 0U;

    gateway_io_map_init();
    initialize_connected_relay_service();

    /* Establish a requested ON image while the relay path is ready. */
    assert(gateway_io_map_process(write_do1_on, sizeof(write_do1_on), response,
                                  sizeof(response), &response_length));
    assert(response_length == sizeof(write_do1_on));
    assert(gateway_io_map_get_coils() == 1U);

    /* The manager detects cable loss first in the real app poll sequence. */
    spi_ready = true;
    last_bringup_publish_ms = 50U;
    last_network_online = 1U;
    manager_disconnect_detected = false;
    manager_disconnect_on_tick = true;
    manager_tick_count = 0U;
    dispatch_fc05 = true;
    dispatch_completed = false;
    write_admission_calls = 0U;

    gateway_app_poll_communication(51U);

    assert(manager_tick_count == 1U);
    assert(manager_disconnect_detected);
    assert(dispatch_completed);
    assert(!lan_relay_service_connected());
    assert(gateway_io_map_get_coils() == 0U);
    assert((read_gateway_status() & GATEWAY_STATUS_LAN_RELAY_READY) == 0U);
}

static void test_safe_transition_sends_close_all_even_when_desired_zero(void)
{
    const unsigned int bootstrap_writes = 1U;

    gateway_io_map_init();
    initialize_connected_relay_service();
    assert(gateway_io_map_get_coils() == 0U);

    spi_ready = true;
    manager_peer_established = true;
    manager_peer_generation = 1U;
    manager_socket_write_ready = true;
    manager_online = true;
    manager_disconnect_on_tick = false;
    manager_disconnect_detected = false;
    manager_tick_count = 0U;
    communication_safe_requested = true;

    gateway_app_poll_communication(20U);

    assert(manager_tick_count == 1U);
    assert(gateway_io_map_get_coils() == 0U);
    assert(relay_write_count == bootstrap_writes + 1U);
    assert(relay_frames[bootstrap_writes][0] == 0U);
    assert(relay_frames[bootstrap_writes][1] == 0x09U);
    assert(relay_frames[bootstrap_writes][2] == 0xFFU);
    assert(!lan_relay_service_connected());
    assert((read_gateway_status() & GATEWAY_STATUS_LAN_RELAY_READY) == 0U);

    manager_socket_write_ready = true;
    gateway_app_poll_communication(21U);
    assert(relay_write_count == bootstrap_writes + 1U);
    assert(lan_relay_service_connected());
    assert((read_gateway_status() & GATEWAY_STATUS_LAN_RELAY_READY) != 0U);
}

int main(void)
{
    test_safe_transition_sends_close_all_even_when_desired_zero();
    test_disconnect_clears_do_and_rejects_fc05_before_dispatch();
    return 0;
}
#endif
