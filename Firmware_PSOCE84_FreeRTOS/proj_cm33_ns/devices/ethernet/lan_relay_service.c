#include "lan_relay_service.h"

#include "gateway_config.h"
#include "gateway_io_map.h"
#include "w5500_manager.h"

#if GATEWAY_W5500_DIAGNOSTICS
#include <stdio.h>
#endif

#define LAN_RELAY_CHANNEL_COUNT (4U)
#define LAN_RELAY_CHANNEL_MASK ((1U << LAN_RELAY_CHANNEL_COUNT) - 1U)
#define LAN_RELAY_REFRESH_PERIOD_MS (1000U)

typedef enum {
    RELAY_WAIT_FOR_PEER = 0,
    RELAY_SYNCING_OFF,
    RELAY_READY
} relay_phase_t;

static relay_phase_t relay_phase;
static bool peer_active;
static uint32_t peer_generation;
static uint8_t transported_mask;
static bool tx_pending;
static bool pending_close_all;
static uint8_t pending_channel;
static bool pending_on;
static bool pending_refresh;
static bool pending_duplicate;
static bool close_all_requested;
static uint8_t refresh_channel;
static uint32_t next_refresh_ms;

static void log_transport_event(const char *event, uint32_t generation)
{
#if GATEWAY_W5500_DIAGNOSTICS
    printf("[LAN-RELAY] %s generation=%lu\r\n", event,
           (unsigned long)generation);
#else
    (void)event;
    (void)generation;
#endif
}

static bool reached(uint32_t now_ms, uint32_t deadline_ms)
{
    return (int32_t)(now_ms - deadline_ms) >= 0;
}

static void mark_unavailable(void)
{
    gateway_io_map_set_lan_relay_ready(false);
}

static void reset_for_new_peer(uint32_t generation)
{
    gateway_io_map_clear_do();
    mark_unavailable();
    peer_active = true;
    peer_generation = generation;
    relay_phase = RELAY_SYNCING_OFF;
    transported_mask = 0U;
    tx_pending = false;
    pending_close_all = false;
    pending_channel = 0U;
    pending_on = false;
    pending_refresh = false;
    pending_duplicate = false;
    close_all_requested = true;
    refresh_channel = 1U;
    next_refresh_ms = 0U;
    log_transport_event("connect; CLOSE ALL OFF pending/unconfirmed",
                        generation);
}

static void reset_for_disconnect(void)
{
    if (peer_active || relay_phase != RELAY_WAIT_FOR_PEER || tx_pending) {
        if (peer_active)
            log_transport_event("disconnect; output state unknown",
                                peer_generation);
        close_all_requested = true;
        log_transport_event(
            "disconnect; CLOSE ALL OFF pending/unconfirmed; waiting for peer",
            peer_active ? peer_generation : 0U);
        gateway_io_map_clear_do();
        mark_unavailable();
    }
    peer_active = false;
    peer_generation = 0U;
    relay_phase = RELAY_WAIT_FOR_PEER;
    transported_mask = 0U;
    tx_pending = false;
    pending_close_all = false;
    pending_channel = 0U;
    pending_on = false;
    pending_refresh = false;
    pending_duplicate = false;
    refresh_channel = 1U;
    next_refresh_ms = 0U;
}

static bool stage_channel(uint8_t channel, bool on, bool refresh)
{
    const uint8_t command = on
                                ? (uint8_t)(0xF0U + channel)
                                : channel;
    const uint8_t frame[3] = {0U, command, 0xFFU};

    if (!w5500_manager_socket_write_ready(GATEWAY_W5500_RELAY_SOCKET))
        return false;
    if (!w5500_manager_socket_write(GATEWAY_W5500_RELAY_SOCKET, frame,
                                    sizeof(frame)))
        return false;

    tx_pending = true;
    pending_close_all = false;
    pending_channel = channel;
    pending_on = on;
    pending_refresh = refresh;
    pending_duplicate = false;
    return true;
}

static bool stage_close_all(void)
{
    const uint8_t frame[3] = {0U, 0x09U, 0xFFU};

    if (!w5500_manager_socket_write_ready(GATEWAY_W5500_RELAY_SOCKET))
        return false;
    if (!w5500_manager_socket_write(GATEWAY_W5500_RELAY_SOCKET, frame,
                                    sizeof(frame)))
        return false;

    tx_pending = true;
    pending_close_all = true;
    pending_channel = 0U;
    pending_on = false;
    pending_refresh = false;
    pending_duplicate = false;
    return true;
}

static void latch_close_all_request(const char *event)
{
    if (!close_all_requested)
        log_transport_event(event, peer_active ? peer_generation : 0U);
    close_all_requested = true;
    mark_unavailable();
}

static bool account_completed_transport(uint32_t now_ms)
{
    const bool completed_close_all = pending_close_all;

    if (completed_close_all) {
        transported_mask = 0U;
        close_all_requested = false;
        refresh_channel = 1U;
        next_refresh_ms = now_ms + LAN_RELAY_REFRESH_PERIOD_MS;
    } else {
        const uint8_t bit = (uint8_t)(1U << (pending_channel - 1U));

        if (pending_on)
            transported_mask |= bit;
        else
            transported_mask &= (uint8_t)~bit;

        if (pending_refresh) {
            refresh_channel = (uint8_t)(pending_channel %
                                        LAN_RELAY_CHANNEL_COUNT + 1U);
            next_refresh_ms = now_ms + LAN_RELAY_REFRESH_PERIOD_MS;
        }
    }

    tx_pending = false;
    pending_close_all = false;
    pending_channel = 0U;
    pending_on = false;
    pending_refresh = false;
    pending_duplicate = false;
    return completed_close_all;
}

void lan_relay_service_init(void)
{
    relay_phase = RELAY_WAIT_FOR_PEER;
    peer_active = false;
    peer_generation = 0U;
    transported_mask = 0U;
    tx_pending = false;
    pending_close_all = false;
    pending_channel = 0U;
    pending_on = false;
    pending_refresh = false;
    pending_duplicate = false;
    close_all_requested = false;
    refresh_channel = 1U;
    next_refresh_ms = 0U;

    /* Clear the DO request image without changing the unrelated AO commands. */
    gateway_io_map_clear_do();
    mark_unavailable();
}

void lan_relay_service_request_close_all(void)
{
    gateway_io_map_clear_do();
    latch_close_all_request("CLOSE ALL OFF pending/unconfirmed");
}

void lan_relay_service_tick(uint32_t now_ms)
{
    const bool established =
        w5500_manager_socket_established_at(GATEWAY_W5500_RELAY_SOCKET);
    const uint32_t generation = established
                                    ? w5500_manager_socket_generation(
                                          GATEWAY_W5500_RELAY_SOCKET)
                                    : 0U;

    if (!established || generation == 0U) {
        reset_for_disconnect();
        return;
    }

    if (!peer_active || generation != peer_generation)
        reset_for_new_peer(generation);

    if (tx_pending) {
        if (!w5500_manager_socket_write_ready(
                GATEWAY_W5500_RELAY_SOCKET))
            return;
        const uint8_t completed_channel = pending_channel;
        const bool completed_on = pending_on;
        const bool repeat_candidate = relay_phase == RELAY_READY &&
            !pending_close_all && !pending_refresh && !pending_duplicate;
        if (account_completed_transport(now_ms)) {
            if (relay_phase == RELAY_SYNCING_OFF)
                relay_phase = RELAY_READY;
            if (relay_phase == RELAY_READY) {
                gateway_io_map_set_lan_relay_ready(true);
                log_transport_event(
                    "CLOSE ALL transport complete; contacts unconfirmed",
                    peer_generation);
                return;
            }
        }
        if (repeat_candidate && !close_all_requested) {
            const uint8_t bit = (uint8_t)(1U << (completed_channel - 1U));
            const bool desired_on =
                (gateway_io_map_get_coils() & bit) != 0U;
            if (desired_on == completed_on &&
                stage_channel(completed_channel, completed_on, false)) {
                pending_duplicate = true;
                return;
            }
        }
    }

    if (relay_phase == RELAY_SYNCING_OFF) {
        (void)stage_close_all();
        return;
    }

    if (relay_phase == RELAY_READY) {
        const uint8_t desired_mask =
            (uint8_t)(gateway_io_map_get_coils() & LAN_RELAY_CHANNEL_MASK);

        if (desired_mask == 0U && transported_mask != 0U)
            latch_close_all_request(
                "desired all-OFF; CLOSE ALL pending/unconfirmed");

        if (close_all_requested) {
            (void)stage_close_all();
            return;
        }

        const uint8_t changed_mask = desired_mask ^ transported_mask;

        for (uint8_t bit = 0U; bit < LAN_RELAY_CHANNEL_COUNT; ++bit) {
            const uint8_t channel_bit = (uint8_t)(1U << bit);
            if ((changed_mask & channel_bit) != 0U) {
                (void)stage_channel((uint8_t)(bit + 1U),
                                    (desired_mask & channel_bit) != 0U,
                                    false);
                return;
            }
        }

        if (reached(now_ms, next_refresh_ms))
            (void)stage_channel(
                refresh_channel,
                (desired_mask & (uint8_t)(1U << (refresh_channel - 1U))) !=
                    0U,
                true);
    }
}

bool lan_relay_service_connected(void)
{
    return peer_active && relay_phase == RELAY_READY && !close_all_requested &&
           !pending_close_all &&
           w5500_manager_socket_established_at(GATEWAY_W5500_RELAY_SOCKET) &&
           w5500_manager_socket_generation(GATEWAY_W5500_RELAY_SOCKET) ==
               peer_generation;
}
