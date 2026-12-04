/* Host-only protocol tests; excluded from the embedded build by default. */
#ifdef MODBUS_PROTOCOL_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "gateway_io_map.h"
#include "modbus_protocol.h"
#include "modbus_rtu_bridge.h"
#include "modbus_tcp_bridge.h"

/* Replace the UART-backed state machine so router behavior is testable on PC. */
static modbus_rtu_result_t fake_rtu_result;
static uint8_t fake_rtu_unit;
bool modbus_rtu_bridge_start(uint8_t unit_id, const uint8_t *pdu, size_t pdu_len,
                             uint32_t now_ms)
{
    fake_rtu_unit = unit_id; (void)pdu; (void)pdu_len; (void)now_ms;
    fake_rtu_result = MODBUS_RTU_PENDING;
    return true;
}
void modbus_rtu_bridge_tick(uint32_t now_ms)
{ (void)now_ms; fake_rtu_result = (fake_rtu_unit == 0U) ? MODBUS_RTU_BROADCAST_SENT : MODBUS_RTU_FAILURE; }
modbus_rtu_result_t modbus_rtu_bridge_result(void) { return fake_rtu_result; }
bool modbus_rtu_bridge_take_response(uint8_t *response, size_t cap, size_t *len)
{ (void)response; (void)cap; (void)len; return false; }
bool modbus_rtu_bridge_take_broadcast_sent(void)
{
    if (fake_rtu_result != MODBUS_RTU_BROADCAST_SENT) return false;
    fake_rtu_result = MODBUS_RTU_IDLE;
    return true;
}
void modbus_rtu_bridge_cancel(void) { fake_rtu_result = MODBUS_RTU_IDLE; }
void modbus_rtu_bridge_request_mks_emergency_stop(void) { }
bool modbus_rtu_bridge_safety_active(void) { return false; }
uint8_t modbus_rtu_bridge_safety_success_mask(void) { return 0U; }
uint8_t modbus_rtu_bridge_safety_failure_mask(void) { return 0U; }

static bool start_and_take(const uint8_t *request, size_t request_length,
                           uint8_t *response, size_t response_capacity,
                           size_t *response_length)
{
    if (!modbus_tcp_bridge_start(request, request_length, 0U)) return false;
    modbus_rtu_bridge_tick(1U);
    modbus_tcp_bridge_tick(1U);
    return modbus_tcp_bridge_take_response(response, response_capacity, response_length);
}

static void test_local_unit(void)
{
    const uint8_t request[] = {0x12U,0x34U,0U,0U,0U,6U,100U,3U,0U,0U,0U,1U};
    uint8_t response[MODBUS_TCP_ADU_MAX_LENGTH]; size_t length = 0U;
    assert(start_and_take(request, sizeof(request), response,
                          sizeof(response), &length));
    assert(length == 11U && response[0] == 0x12U && response[1] == 0x34U);
    assert(response[6] == 100U && response[7] == MODBUS_FC_READ_HOLDING_REGISTERS);
}

static void test_broadcast_unrouted_and_timeout_units(void)
{
    uint8_t request[] = {0U,1U,0U,0U,0U,6U,0U,3U,0U,0U,0U,1U};
    uint8_t response[16]; size_t length = 0U;
    assert(start_and_take(request, sizeof(request), response,
                          sizeof(response), &length));
    assert(length == 9U && response[8] == MODBUS_EX_ILLEGAL_FUNCTION);
    request[6] = 4U;
    assert(start_and_take(request, sizeof(request), response,
                          sizeof(response), &length));
    assert(length == 9U && response[8] == MODBUS_EX_GATEWAY_PATH_UNAVAILABLE);
    request[6] = 1U;
    assert(start_and_take(request, sizeof(request), response,
                          sizeof(response), &length));
    assert(response[8] == MODBUS_EX_GATEWAY_TARGET_NO_RESPONSE);
}

static void test_mks_broadcast_write_ack(void)
{
    const uint8_t fc06[] = {0x12U,0x34U,0U,0U,0U,6U,0U,6U,0U,0xF7U,0U,1U};
    const uint8_t fc10[] = {0U,2U,0U,0U,0U,11U,0U,16U,0U,0x98U,0U,2U,
                            4U,0U,0U,0x03U,0xE8U};
    uint8_t malformed[sizeof(fc10)];
    uint8_t response[16];
    size_t length = 0U;

    assert(start_and_take(fc06, sizeof(fc06), response, sizeof(response), &length));
    assert(length == 12U && response[0] == 0x12U && response[1] == 0x34U);
    assert(response[6] == 0U && memcmp(&response[7], &fc06[7], 5U) == 0);

    assert(start_and_take(fc10, sizeof(fc10), response, sizeof(response), &length));
    assert(length == 12U && response[6] == 0U);
    assert(memcmp(&response[7], &fc10[7], 5U) == 0);

    memcpy(malformed, fc10, sizeof(fc10));
    malformed[12] = 3U; /* FC10 byte count must be quantity * 2. */
    assert(start_and_take(malformed, sizeof(malformed), response,
                          sizeof(response), &length));
    assert(length == 9U && response[8] == MODBUS_EX_ILLEGAL_DATA_VALUE);
}

static void test_malformed_mbap(void)
{
    uint8_t request[] = {0U,1U,0U,1U,0U,6U,100U,3U,0U,0U,0U,1U};
    assert(!modbus_tcp_bridge_start(request, sizeof(request), 0U));
}

int main(void)
{
    gateway_io_map_init();
    test_local_unit();
    test_broadcast_unrouted_and_timeout_units();
    test_mks_broadcast_write_ack();
    test_malformed_mbap();
    return 0;
}
#endif
