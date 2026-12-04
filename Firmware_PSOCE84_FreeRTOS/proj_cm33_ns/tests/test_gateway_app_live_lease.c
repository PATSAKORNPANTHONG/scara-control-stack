/* Host regression for the production gateway_app live-only activity gate.
 * Build this translation unit with function sections and linker GC so target
 * peripheral entry points outside the tested functions are not linked. */
#ifdef GATEWAY_APP_LIVE_LEASE_TEST
#include <assert.h>
#include <stdint.h>
#ifndef GATEWAY_W5500_DIAGNOSTICS
#define GATEWAY_W5500_DIAGNOSTICS (0U)
#endif
#include "../app/gateway_app.c"
#include "../protocols/modbus/gateway_io_map.h"
#include "../services/io_cache.h"

static bool test_field_safe_ack;
static uint32_t test_field_safe_dispatch_count;
static uint32_t test_communication_safe_dispatch_count;
static uint32_t test_mks_stop_request_count;
static uint8_t test_mks_stop_success;
static uint8_t test_mks_stop_failure;
static bool test_mks_stop_active;
static io_cache_t test_io_cache;

void io_cache_init(void) { test_io_cache = (io_cache_t){0}; }
void io_cache_set_uptime(uint32_t uptime_ms)
{
    test_io_cache.uptime_ms = uptime_ms;
}
void io_cache_set_safe(uint8_t safe) { test_io_cache.safe_state = safe; }
const io_cache_t *io_cache_get(void) { return &test_io_cache; }

void field_i2c_service_apply_safe(void)
{
    test_field_safe_dispatch_count++;
}

bool field_i2c_service_safe_applied(void) { return test_field_safe_ack; }

bool field_i2c_service_step(uint32_t now_ms)
{
    (void)now_ms;
    return false;
}

void gateway_pulse_output_apply_safe(void) { }
void lan_relay_service_request_close_all(void)
{
    test_communication_safe_dispatch_count++;
}
void lan_relay_service_tick(uint32_t now_ms) { (void)now_ms; }
bool lan_relay_service_connected(void) { return false; }
void modbus_tcp_server_enter_safe_state(void) { }
void modbus_tcp_server_tick(uint32_t now_ms) { (void)now_ms; }
void mks_motion_coordinator_apply_safe(void) { }
void mks_motion_coordinator_tick(uint32_t now_ms) { (void)now_ms; }
void modbus_rtu_bridge_request_mks_emergency_stop(void)
{
    test_mks_stop_request_count++;
}
void modbus_rtu_bridge_tick(uint32_t now_ms) { (void)now_ms; }
uint8_t modbus_rtu_bridge_safety_success_mask(void) { return test_mks_stop_success; }
uint8_t modbus_rtu_bridge_safety_failure_mask(void) { return test_mks_stop_failure; }
bool modbus_rtu_bridge_safety_active(void) { return test_mks_stop_active; }
void telemetry_stream_tick(uint32_t now_ms) { (void)now_ms; }
bool w5500_manager_online(void) { return false; }
uint8_t w5500_manager_version(void) { return 0x04U; }
uint8_t w5500_manager_modbus_client_count(void) { return 0U; }
void w5500_manager_tick(uint32_t now_ms) { (void)now_ms; }
void io_cache_set_w5500(uint8_t online)
{
    test_io_cache.w5500_online = online;
}

static uint16_t software_stop_di_mask(void);

static void reset_watchdog_state(uint32_t now_ms, uint32_t last_activity_ms)
{
    uptime_ms = now_ms;
    last_plc_activity_ms = last_activity_ms;
    safe_latched = false;
    gateway_di_stop_init(&di_stop_state);
    (void)gateway_di_stop_update(&di_stop_state, true,
                                 software_stop_di_mask());
    safe_transition_applied = false;
    field_safe_requested = false;
    field_safe_dispatched = false;
    field_safe_applied = false;
    communication_safe_requested = false;
    plc_status_publish_pending = false;
    last_emergency_status_latched = false;
}

static void reset_watchdog_state_unarmed(uint32_t now_ms,
                                         uint32_t last_activity_ms)
{
    reset_watchdog_state(now_ms, last_activity_ms);
    gateway_di_stop_init(&di_stop_state);
}

static uint16_t software_stop_di_mask(void)
{
    return (uint16_t)(1U << (GATEWAY_SOFTWARE_STOP_DI_CHANNEL - 1U));
}

static uint16_t gateway_status_word(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;

    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    return input[81U];
}

static void test_live_gate_accepts_before_timeout_and_rejects_at_timeout(void)
{
    const uint32_t timeout_ms = GATEWAY_PLC_TIMEOUT_MS;
    uint32_t next_activity_ms = UINT32_MAX - 10U;

    reset_watchdog_state(0U, next_activity_ms);
    uptime_ms = next_activity_ms + timeout_ms - 1U; /* Unsigned wrap. */
    assert(gateway_app_try_note_live_plc_activity());
    assert(last_plc_activity_ms == uptime_ms);
    assert(plc_status_publish_pending);

    next_activity_ms = uptime_ms + timeout_ms - 1U;
    uptime_ms = next_activity_ms;
    assert(gateway_app_try_note_live_plc_activity());
    assert(last_plc_activity_ms == next_activity_ms);
    uptime_ms = next_activity_ms + timeout_ms;
    assert(!gateway_app_try_note_live_plc_activity());
    assert(last_plc_activity_ms == next_activity_ms);
}

static void test_live_gate_never_recovers_safe(void)
{
    reset_watchdog_state(300U, 300U);
    safe_latched = true;
    safe_transition_applied = true;
    assert(gateway_app_safe_transition_is_applied());
    assert(!gateway_app_try_note_live_plc_activity());
    assert(safe_latched && safe_transition_applied);
    assert(last_plc_activity_ms == 300U);

    /* The pre-existing legacy admission remains the explicit recovery path. */
    assert(gateway_app_try_note_plc_activity());
    assert(!safe_latched && !safe_transition_applied);
    assert(last_plc_activity_ms == 300U);
}

static void test_live_gate_rejects_pending_safe_transition(void)
{
    reset_watchdog_state(50U, 0U);
    field_safe_requested = true;
    assert(!gateway_app_try_note_live_plc_activity());
    assert(!gateway_app_safe_transition_is_applied());
    assert(last_plc_activity_ms == 0U);
    assert(field_safe_requested);
}

static void test_recovery_waits_for_acknowledged_field_safe_image(void)
{
    reset_watchdog_state(0U, 0U);
    gateway_io_map_init();
    gateway_io_map_publish_di(UINT16_MAX, GATEWAY_PLC_TIMEOUT_MS);
    io_cache_init();
    test_field_safe_ack = false;
    test_field_safe_dispatch_count = 0U;
    test_communication_safe_dispatch_count = 0U;
    i2c_ready = true;
    spi_ready = false;
    last_bringup_publish_ms = GATEWAY_PLC_TIMEOUT_MS;
    last_network_online = 0U;
    stop_masks_published = true;

    gateway_app_run_at(GATEWAY_PLC_TIMEOUT_MS);
    assert(safe_latched);
    assert(field_safe_requested && communication_safe_requested);
    assert(!safe_transition_applied);
    assert(!gateway_app_safe_transition_is_applied());
    assert(!gateway_app_try_note_plc_activity());

    /* Field dispatch only queues the request; an incomplete DAC image keeps
     * its request and blocks the watchdog recovery admission. */
    gateway_app_poll_field_i2c(GATEWAY_PLC_TIMEOUT_MS);
    assert(test_field_safe_dispatch_count == 1U);
    assert(field_safe_requested && field_safe_dispatched);
    assert(!field_safe_applied && !safe_transition_applied);
    assert(!gateway_app_try_note_plc_activity());

    gateway_app_poll_communication(GATEWAY_PLC_TIMEOUT_MS);
    assert(test_communication_safe_dispatch_count == 1U);
    assert(!communication_safe_requested);
    assert(!safe_transition_applied);
    assert(!gateway_app_try_note_plc_activity());

    /* The status remains false through failed/absent channel completions and
     * no duplicate dispatch is issued while the field request is outstanding. */
    gateway_app_poll_field_i2c(GATEWAY_PLC_TIMEOUT_MS + 1U);
    assert(test_field_safe_dispatch_count == 1U);
    assert(field_safe_requested);
    assert(!gateway_app_safe_transition_is_applied());

    test_field_safe_ack = true;
    gateway_app_poll_field_i2c(GATEWAY_PLC_TIMEOUT_MS + 2U);
    assert(!field_safe_requested && !field_safe_dispatched);
    assert(field_safe_applied && safe_transition_applied);
    assert(gateway_app_safe_transition_is_applied());
    assert(gateway_app_try_note_plc_activity());
    assert(!safe_latched);
}

static void test_di_acknowledgement_does_not_recover_safe_or_renew_lease(void)
{
    const uint16_t normal_di_image = UINT16_MAX;
    const uint8_t ack_request[] = {0x06U, 0U, 95U, 0x4BU, 0x52U};
    uint8_t ack_response[8];
    size_t ack_response_size = 0U;

    gateway_io_map_init();
    reset_watchdog_state(100U, 25U);
    gateway_di_stop_update(&di_stop_state, true,
        (uint16_t)(normal_di_image & (uint16_t)~software_stop_di_mask()));
    gateway_di_stop_update(&di_stop_state, true, normal_di_image);
    gateway_io_map_publish_di(normal_di_image, 100U);
    safe_latched = true;
    safe_transition_applied = true;
    field_safe_applied = true;
    test_mks_stop_success = 0x07U;
    test_mks_stop_failure = 0U;
    test_mks_stop_active = false;

    /* The ACK must wait until every SAFE owner has finished applying SAFE. */
    communication_safe_requested = true;
    assert(gateway_io_map_process_with_admission(
        ack_request, sizeof(ack_request), ack_response,
        sizeof(ack_response), &ack_response_size,
        gateway_app_try_acknowledge_di_stop));
    assert(ack_response_size == 2U && ack_response[0] == 0x86U &&
           ack_response[1] == 0x06U);
    assert(gateway_di_stop_is_latched(&di_stop_state));
    assert(safe_latched && safe_transition_applied &&
           last_plc_activity_ms == 25U);

    communication_safe_requested = false;
    assert(gateway_io_map_process_with_admission(
        ack_request, sizeof(ack_request), ack_response,
        sizeof(ack_response), &ack_response_size,
        gateway_app_try_acknowledge_di_stop));
    assert(ack_response_size == 5U &&
           memcmp(ack_response, ack_request, sizeof(ack_request)) == 0);
    assert(!gateway_di_stop_is_latched(&di_stop_state));
    assert(safe_latched && safe_transition_applied &&
           last_plc_activity_ms == 25U);

    /* A duplicate ACK is inert; the next ordinary write performs recovery. */
    assert(gateway_io_map_process_with_admission(
        ack_request, sizeof(ack_request), ack_response,
        sizeof(ack_response), &ack_response_size,
        gateway_app_try_acknowledge_di_stop));
    assert(ack_response_size == 2U && ack_response[0] == 0x86U &&
           ack_response[1] == 0x06U);
    assert(safe_latched && safe_transition_applied &&
           last_plc_activity_ms == 25U);
    assert(gateway_app_try_note_plc_activity());
    assert(!safe_latched && !safe_transition_applied &&
           last_plc_activity_ms == 100U);
}

static void test_nc_software_stop_requires_safe_completion_and_explicit_arm(void)
{
    const uint16_t normal_di_image = UINT16_MAX;
    const uint8_t arm_request[] = {0x06U, 0U, 95U, 0x4BU, 0x41U};
    uint8_t arm_response[sizeof(arm_request)];
    size_t arm_response_size = 0U;

    gateway_io_map_init();
    reset_watchdog_state_unarmed(0U, 0U);
    update_gateway_status(false, false);
    assert((gateway_status_word() &
            GATEWAY_STATUS_EMERGENCY_STATUS_SUPPORTED) != 0U);
    assert((gateway_status_word() & GATEWAY_STATUS_EMERGENCY_LATCHED) == 0U);
    test_field_safe_ack = true;
    test_field_safe_dispatch_count = 0U;
    test_communication_safe_dispatch_count = 0U;
    test_mks_stop_request_count = 0U;
    i2c_ready = true;
    spi_ready = false;
    last_bringup_publish_ms = 0U;
    last_network_online = 0U;
    stop_masks_published = true;

    /* Startup data is unavailable until a real timestamped sample arrives. */
    gateway_app_run_at(0U);
    assert(!gateway_di_stop_is_ready(&di_stop_state));
    assert(!gateway_di_stop_is_latched(&di_stop_state));
    assert(!gateway_app_try_note_plc_activity());
    assert(!gateway_app_try_arm_direct());

    gateway_io_map_publish_di(normal_di_image, 10U);
    gateway_app_run_at(10U);
    assert(gateway_di_stop_is_ready(&di_stop_state));
    assert(gateway_app_try_note_plc_activity());

    /* An open NC contact latches the app SAFE transition and emergency stop. */
    gateway_io_map_publish_di(
        (uint16_t)(normal_di_image & (uint16_t)~software_stop_di_mask()), 20U);
    gateway_app_run_at(20U);
    assert(gateway_di_stop_is_latched(&di_stop_state));
    assert((gateway_status_word() & GATEWAY_STATUS_EMERGENCY_LATCHED) != 0U);
    assert(safe_latched);
    assert(field_safe_requested && communication_safe_requested);
    assert(!gateway_app_try_note_plc_activity());
    assert(!gateway_app_try_note_live_plc_activity());
    assert(!gateway_app_plc_lease_is_live());
    assert(!gateway_app_try_reserve_opaque_plc_tx());

    gateway_app_poll_communication(20U);
    assert(!communication_safe_requested);
    assert(test_communication_safe_dispatch_count == 1U);
    assert(test_mks_stop_request_count == 1U);
    gateway_app_poll_field_i2c(20U);
    assert(!field_safe_requested);
    assert(safe_transition_applied);

    test_mks_stop_success = 0x07U;
    gateway_io_map_publish_di(normal_di_image, 20U);
    assert(!gateway_app_try_arm_direct()); /* Supervisor has not observed release. */
    test_mks_stop_success = 0U;

    /* Release alone leaves the latch in place. Confirmed STOP and fresh DI
     * are required before the operator can establish a new Direct lease. */
    gateway_io_map_publish_di(normal_di_image, 30U);
    gateway_app_run_at(30U);
    assert(gateway_di_stop_is_latched(&di_stop_state));
    assert((gateway_status_word() & GATEWAY_STATUS_EMERGENCY_LATCHED) != 0U);
    assert(safe_latched && safe_transition_applied);
    assert(!gateway_app_try_note_plc_activity());
    assert(!gateway_app_try_arm_direct());
    test_mks_stop_success = 0x07U;
    test_mks_stop_failure = 0x01U;
    assert(!gateway_app_try_arm_direct());
    test_mks_stop_failure = 0U;
    test_mks_stop_active = true;
    assert(!gateway_app_try_arm_direct());
    test_mks_stop_active = false;
    uptime_ms = 30U + GATEWAY_SOFTWARE_STOP_DI_MAX_AGE_MS + 1U;
    assert(!gateway_app_try_arm_direct());
    gateway_io_map_publish_di(normal_di_image, uptime_ms);
    field_safe_requested = true;
    assert(!gateway_app_try_arm_direct());
    field_safe_requested = false;
    gateway_io_map_publish_di(
        (uint16_t)(normal_di_image & (uint16_t)~software_stop_di_mask()), uptime_ms);
    assert(!gateway_app_try_arm_direct());
    gateway_io_map_publish_di(normal_di_image, uptime_ms);
    /* Exercise ARM under the same non-recursive map lock as the TCP path. */
    assert(gateway_io_map_process_with_admission(
        arm_request, sizeof(arm_request), arm_response, sizeof(arm_response),
        &arm_response_size, gateway_app_try_arm_direct));
    assert(arm_response_size == sizeof(arm_request));
    assert(memcmp(arm_response, arm_request, sizeof(arm_request)) == 0);
    assert(!gateway_di_stop_is_latched(&di_stop_state));
    assert(!safe_latched && !safe_transition_applied);
    assert(gateway_app_plc_lease_is_live());
    gateway_app_run_at(uptime_ms + 1U);
    assert((gateway_status_word() &
            GATEWAY_STATUS_EMERGENCY_LATCHED) == 0U);
    assert((gateway_status_word() &
            GATEWAY_STATUS_EMERGENCY_STATUS_SUPPORTED) != 0U);

    /* Re-initialization models an MCU reset. It still cannot admit a normal
     * command until the new boot has acquired a fresh healthy DI sample. */
    gateway_io_map_init();
    reset_watchdog_state_unarmed(40U, 40U);
    assert(!gateway_app_try_note_plc_activity());
    gateway_io_map_publish_di(normal_di_image, 41U);
    gateway_app_run_at(41U);
    assert(gateway_di_stop_is_ready(&di_stop_state));
    assert(!gateway_di_stop_is_latched(&di_stop_state));
    assert(gateway_app_try_note_plc_activity());
}

static void test_stale_di_after_arming_latches_stop(void)
{
    gateway_io_map_init();
    reset_watchdog_state_unarmed(0U, 0U);
    test_field_safe_ack = true;
    test_field_safe_dispatch_count = 0U;
    test_communication_safe_dispatch_count = 0U;
    test_mks_stop_request_count = 0U;
    i2c_ready = false;
    spi_ready = false;
    stop_masks_published = true;

    gateway_io_map_publish_di(UINT16_MAX, 1U);
    gateway_app_run_at(1U);
    assert(gateway_di_stop_is_ready(&di_stop_state));

    gateway_app_run_at(1U + GATEWAY_SOFTWARE_STOP_DI_MAX_AGE_MS + 1U);
    assert(gateway_di_stop_is_latched(&di_stop_state));
    assert(safe_latched);
    assert(!gateway_app_try_note_plc_activity());
}

int main(void)
{
    test_live_gate_accepts_before_timeout_and_rejects_at_timeout();
    test_live_gate_never_recovers_safe();
    test_live_gate_rejects_pending_safe_transition();
    test_recovery_waits_for_acknowledged_field_safe_image();
    test_di_acknowledgement_does_not_recover_safe_or_renew_lease();
    test_nc_software_stop_requires_safe_completion_and_explicit_arm();
    test_stale_di_after_arming_latches_stop();
    return 0;
}
#endif
