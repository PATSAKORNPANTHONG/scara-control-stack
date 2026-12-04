/* LAN relay service tests use transport and map fakes; no hardware access. */
#ifdef LAN_RELAY_SERVICE_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "gateway_config.h"
#include "../devices/ethernet/lan_relay_service.h"
#include "../devices/ethernet/w5500_manager.h"
#include "../protocols/modbus/gateway_io_map.h"

#define CAPTURE_LIMIT (32U)

static bool peer_established;
static bool transport_ready = true;
static uint32_t peer_generation;
static uint16_t requested_coils;
static bool relay_ready;
static unsigned int clear_do_calls;
static unsigned int ready_updates;
static uint8_t captured_frames[CAPTURE_LIMIT][3U];
static size_t captured_count;

bool w5500_manager_socket_established_at(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return peer_established;
}

uint32_t w5500_manager_socket_generation(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return peer_generation;
}

bool w5500_manager_socket_write_ready(uint8_t socket_index)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    return transport_ready;
}

bool w5500_manager_socket_write(uint8_t socket_index, const uint8_t *data,
                                size_t length)
{
    assert(socket_index == GATEWAY_W5500_RELAY_SOCKET);
    assert(length == sizeof(captured_frames[0]));
    assert(captured_count < CAPTURE_LIMIT);
    for (size_t i = 0U; i < length; ++i)
        captured_frames[captured_count][i] = data[i];
    captured_count++;
    transport_ready = false;
    return true;
}

uint16_t gateway_io_map_get_coils(void)
{
    return requested_coils;
}

void gateway_io_map_clear_do(void)
{
    requested_coils = 0U;
    clear_do_calls++;
}

void gateway_io_map_set_lan_relay_ready(bool ready)
{
    relay_ready = ready;
    ready_updates++;
}

static void complete_transport(void)
{
    transport_ready = true;
}

static void assert_frame(size_t index, uint8_t command)
{
    assert(index < captured_count);
    assert(captured_frames[index][0] == 0U);
    assert(captured_frames[index][1] == command);
    assert(captured_frames[index][2] == 0xFFU);
}

static void complete_boot_sync(uint32_t *now_ms, size_t first_frame_index)
{
    complete_transport();
    lan_relay_service_tick((*now_ms)++);
    assert_frame(first_frame_index, 0x09U);
    assert(lan_relay_service_connected());
    assert(relay_ready);
}

static void test_sync_precedes_fresh_requests_and_requires_transport_completion(void)
{
    uint32_t now_ms = 10U;

    requested_coils = 0xFFFFU;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = true;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;

    lan_relay_service_init();
    assert(clear_do_calls == 1U);
    assert(requested_coils == 0U);
    assert(!relay_ready);
    assert(!lan_relay_service_connected());

    /* A write made while offline is cleared before this connection's sync. */
    requested_coils = 0xFFFFU;
    peer_established = true;
    peer_generation = 1U;
    lan_relay_service_tick(now_ms++);
    assert(requested_coils == 0U);
    assert(clear_do_calls == 2U);
    assert(!lan_relay_service_connected());
    assert(captured_count == 1U);
    assert_frame(0U, 0x09U);

    /* A queued write is not counted as complete until the manager is ready. */
    lan_relay_service_tick(now_ms++);
    assert(captured_count == 1U);
    assert(!lan_relay_service_connected());

    complete_boot_sync(&now_ms, 0U);
    assert(lan_relay_service_connected());
    assert(relay_ready);

    /* Only requests issued after synchronization are applied. */
    requested_coils = (uint16_t)((1U << 0U) | (1U << 2U));
    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0xF1U);
    assert(lan_relay_service_connected());
    complete_transport();
    lan_relay_service_tick(now_ms++);
    /* Repeat a changed channel only after its transport completion. */
    assert_frame(2U, 0xF1U);
    complete_transport();
    lan_relay_service_tick(now_ms++);
    /* The next changed channel waits for the duplicate to complete. */
    assert_frame(3U, 0xF3U);
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert_frame(4U, 0xF3U);
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert(captured_count == 5U);
    assert(relay_ready);
}

static void test_disconnect_discards_pending_command_and_new_generation_resyncs(void)
{
    uint32_t now_ms = 100U;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 7U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);
    assert(lan_relay_service_connected());

    requested_coils = 0x0001U;
    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0xF1U);
    assert(!transport_ready);

    /* Drop before SEND_OK; the ON request must be canceled, not replayed. */
    peer_established = false;
    requested_coils = 0x0001U;
    lan_relay_service_tick(now_ms++);
    assert(!relay_ready);
    assert(!lan_relay_service_connected());
    assert(requested_coils == 0U);

    /* A safe request while offline remains satisfied by the next bootstrap. */
    lan_relay_service_request_close_all();
    assert(requested_coils == 0U);
    assert(!lan_relay_service_connected());

    peer_established = true;
    peer_generation = 8U;
    transport_ready = true;
    lan_relay_service_tick(now_ms++);
    assert_frame(2U, 0x09U);
    assert(!lan_relay_service_connected());
    complete_boot_sync(&now_ms, 2U);
    assert(lan_relay_service_connected());
    assert(captured_count == 3U);
    assert_frame(2U, 0x09U);
}

static void test_zero_desired_mask_uses_close_all_after_outputs_were_on(void)
{
    uint32_t now_ms = 200U;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 9U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);

    requested_coils = 1U;
    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0xF1U);
    /* Desired state changes while ON is pending; never enqueue stale ON. */
    requested_coils = 0U;
    lan_relay_service_tick(now_ms++);
    assert(captured_count == 2U);
    /* The pending transport has not completed, so state is not yet accounted. */
    assert(lan_relay_service_connected());
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert_frame(2U, 0x09U);
    assert(!lan_relay_service_connected());
    assert(!relay_ready);
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert(lan_relay_service_connected());
    assert(relay_ready);
    assert(captured_count == 3U);
}

static void test_forced_close_all_is_sent_when_already_zero(void)
{
    uint32_t now_ms = 300U;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 10U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);
    assert(lan_relay_service_connected());

    lan_relay_service_request_close_all();
    assert(!lan_relay_service_connected());
    assert(!relay_ready);
    assert(captured_count == 1U);

    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0x09U);
    assert(!lan_relay_service_connected());
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert(lan_relay_service_connected());
    assert(relay_ready);
    assert(captured_count == 2U);
}

static void test_close_all_waits_for_pending_on_and_safe_zero(void)
{
    uint32_t now_ms = 400U;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 11U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);

    requested_coils = 1U;
    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0xF1U);
    lan_relay_service_request_close_all();
    assert(requested_coils == 0U);
    assert(!lan_relay_service_connected());
    assert(!relay_ready);

    lan_relay_service_tick(now_ms++);
    assert(captured_count == 2U);
    assert(!lan_relay_service_connected());

    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert_frame(2U, 0x09U);
    assert(!lan_relay_service_connected());
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert(lan_relay_service_connected());
    assert(relay_ready);
    assert(captured_count == 3U);
}

static void test_close_all_during_pending_duplicate_sends_no_third_on(void)
{
    uint32_t now_ms = 450U;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 13U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);

    requested_coils = 1U;
    lan_relay_service_tick(now_ms++);
    assert_frame(1U, 0xF1U);

    /* The first send completes and its one allowed duplicate becomes pending. */
    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert_frame(2U, 0xF1U);
    assert(!transport_ready);

    /* STOP arrives during that duplicate; wait for it, then send CLOSE ALL. */
    lan_relay_service_request_close_all();
    assert(requested_coils == 0U);
    assert(!lan_relay_service_connected());
    assert(!relay_ready);
    lan_relay_service_tick(now_ms++);
    assert(captured_count == 3U);

    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert_frame(3U, 0x09U);
    assert(captured_count == 4U);
    assert(!lan_relay_service_connected());
    assert(!relay_ready);

    complete_transport();
    lan_relay_service_tick(now_ms++);
    assert(lan_relay_service_connected());
    assert(relay_ready);
    assert(captured_count == 4U);
}

static void test_current_state_refresh_rotates_with_wrap_safe_deadlines(void)
{
    uint32_t now_ms = UINT32_MAX - 8U;
    uint32_t first_refresh_ms;

    requested_coils = 0U;
    peer_established = false;
    peer_generation = 0U;
    transport_ready = true;
    relay_ready = false;
    clear_do_calls = 0U;
    ready_updates = 0U;
    captured_count = 0U;
    lan_relay_service_init();

    peer_established = true;
    peer_generation = 12U;
    lan_relay_service_tick(now_ms++);
    complete_boot_sync(&now_ms, 0U);

    /* The first refresh deadline wraps uint32_t; no command is emitted early. */
    first_refresh_ms = now_ms - 1U + 1000U;
    lan_relay_service_tick(first_refresh_ms - 1U);
    assert(captured_count == 1U);
    lan_relay_service_tick(first_refresh_ms);
    assert_frame(1U, 1U);

    complete_transport();
    lan_relay_service_tick(first_refresh_ms + 1U);
    assert(captured_count == 2U);

    /* Successful refresh advances one channel and waits another 1000 ms. */
    lan_relay_service_tick(first_refresh_ms + 1000U);
    assert(captured_count == 2U);
    lan_relay_service_tick(first_refresh_ms + 1001U);
    assert_frame(2U, 2U);
    assert(captured_count == 3U);
}

int main(void)
{
    test_sync_precedes_fresh_requests_and_requires_transport_completion();
    test_disconnect_discards_pending_command_and_new_generation_resyncs();
    test_zero_desired_mask_uses_close_all_after_outputs_were_on();
    test_forced_close_all_is_sent_when_already_zero();
    test_close_all_waits_for_pending_on_and_safe_zero();
    test_close_all_during_pending_duplicate_sends_no_third_on();
    test_current_state_refresh_rotates_with_wrap_safe_deadlines();
    puts("PASS: LAN relay transport synchronization and disconnect safety");
    return 0;
}
#endif
