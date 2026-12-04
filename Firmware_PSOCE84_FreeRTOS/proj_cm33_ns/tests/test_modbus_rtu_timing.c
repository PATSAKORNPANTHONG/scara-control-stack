/* Host-only regression tests for RTU framing, deadlines, and STOP priority. */
#ifdef MODBUS_RTU_TIMING_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "gateway_config.h"
#include "gateway_rs485_uart.h"
#include "modbus_protocol.h"
#include "modbus_rtu_bridge.h"

static uint8_t tx_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t tx_length;
static uint32_t tx_started_ms;
static uint32_t test_now_ms;
static uint32_t fake_baud_rate = GATEWAY_RS485_BAUD_RATE;
static bool tx_active;
static unsigned int tx_count;
static unsigned int abort_count;
static uint8_t rx_bytes[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t rx_length;

void gateway_io_map_publish_rtu_diagnostics(uint16_t requests,
                                            uint16_t successes,
                                            uint16_t empty_timeouts,
                                            uint16_t invalid_frames,
                                            uint16_t last_rx_length,
                                            uint16_t last_result)
{
    (void)requests;
    (void)successes;
    (void)empty_timeouts;
    (void)invalid_frames;
    (void)last_rx_length;
    (void)last_result;
}

bool gateway_rs485_uart_init(void) { return true; }
uint32_t gateway_rs485_uart_get_baud_rate(void) { return fake_baud_rate; }

bool gateway_rs485_uart_start_tx(const uint8_t *data, size_t length)
{
    if (data == NULL || length == 0U || length > sizeof(tx_frame) || tx_active)
        return false;
    memcpy(tx_frame, data, length);
    tx_length = length;
    tx_started_ms = test_now_ms;
    tx_active = true;
    tx_count++;
    return true;
}

void gateway_rs485_uart_service_tx(void)
{
    const uint32_t wire_time_ms =
        (uint32_t)((tx_length * 10000U + fake_baud_rate - 1U) / fake_baud_rate);
    if ((uint32_t)(test_now_ms - tx_started_ms) >= wire_time_ms)
        tx_active = false;
}

bool gateway_rs485_uart_tx_complete(void) { return !tx_active; }

void gateway_rs485_uart_abort(void)
{
    abort_count++;
    tx_active = false;
    rx_length = 0U;
}

size_t gateway_rs485_uart_read_available(uint8_t *data, size_t capacity)
{
    const size_t take = rx_length < capacity ? rx_length : capacity;
    if (data == NULL || take == 0U) return 0U;
    memcpy(data, rx_bytes, take);
    rx_length -= take;
    memmove(rx_bytes, rx_bytes + take, rx_length);
    return take;
}

static void tick(uint32_t now_ms)
{
    test_now_ms = now_ms;
    modbus_rtu_bridge_tick(now_ms);
}

static void queue_rx(const uint8_t *bytes, size_t length)
{
    assert(bytes != NULL && length <= sizeof(rx_bytes) - rx_length);
    memcpy(rx_bytes + rx_length, bytes, length);
    rx_length += length;
}

static void build_fc06_response(uint8_t response[8])
{
    uint16_t crc;
    response[0] = 1U;
    response[1] = MODBUS_FC_WRITE_SINGLE_REGISTER;
    response[2] = 0x00U;
    response[3] = 0xF7U;
    response[4] = 0x00U;
    response[5] = 0x01U;
    crc = modbus_rtu_crc16(response, 6U);
    response[6] = (uint8_t)crc;
    response[7] = (uint8_t)(crc >> 8U);
}

static size_t build_fc03_response(uint8_t *response, uint8_t register_count)
{
    const size_t byte_count = (size_t)register_count * 2U;
    const size_t response_length = byte_count + 5U;
    uint16_t crc;

    response[0] = 1U;
    response[1] = MODBUS_FC_READ_HOLDING_REGISTERS;
    response[2] = (uint8_t)byte_count;
    for (size_t i = 0U; i < byte_count; ++i)
        response[3U + i] = (uint8_t)(0x40U + i);
    crc = modbus_rtu_crc16(response, response_length - 2U);
    response[response_length - 2U] = (uint8_t)crc;
    response[response_length - 1U] = (uint8_t)(crc >> 8U);
    return response_length;
}

static void finish_tx(uint32_t start_ms, uint32_t wire_time_ms);

static uint32_t run_fragmented_response_case(uint32_t start_ms,
                                             uint32_t baud,
                                             size_t response_size)
{
    const uint8_t write_pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
    };
    uint8_t read_pdu[] = {
        MODBUS_FC_READ_HOLDING_REGISTERS, 0x00U, 0x00U, 0x00U, 0x01U
    };
    uint8_t response[MODBUS_RTU_ADU_MAX_LENGTH];
    uint8_t taken[MODBUS_RTU_ADU_MAX_LENGTH];
    const uint8_t *request_pdu = write_pdu;
    size_t request_length = sizeof(write_pdu);
    size_t response_length;
    size_t first_fragment_length;
    size_t taken_length = 0U;
    uint32_t request_wire_time_ms;
    uint32_t final_rx_ms;

    if (response_size == 8U) {
        build_fc06_response(response);
        response_length = 8U;
    } else {
        const uint8_t register_count = response_size == 7U ? 1U : 19U;
        read_pdu[3] = 0U;
        read_pdu[4] = register_count;
        request_pdu = read_pdu;
        request_length = sizeof(read_pdu);
        response_length = build_fc03_response(response, register_count);
    }
    assert(response_length == response_size);

    fake_baud_rate = baud;
    test_now_ms = start_ms;
    assert(modbus_rtu_bridge_start(1U, request_pdu, request_length, start_ms));
    request_wire_time_ms = (uint32_t)((8U * 10000U + baud - 1U) / baud);
    finish_tx(start_ms, request_wire_time_ms);

    /* The first half is visible to one scheduler pass; it must remain pending
     * until the rest of the known-size frame arrives on a later pass. */
    first_fragment_length = response_length / 2U;
    queue_rx(response, first_fragment_length);
    tick(start_ms + request_wire_time_ms + 1U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);

    queue_rx(&response[first_fragment_length],
             response_length - first_fragment_length);
    final_rx_ms = start_ms + request_wire_time_ms + 2U;
    tick(final_rx_ms);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_SUCCESS);
    assert(modbus_rtu_bridge_take_response(taken, sizeof(taken), &taken_length));
    assert(taken_length == response_length);
    assert(memcmp(taken, response, response_length) == 0);

    /* A new request cannot start before the rounded 2 ms RTU quiet interval. */
    tick(final_rx_ms + 1U);
    assert(!modbus_rtu_bridge_start(1U, write_pdu, sizeof(write_pdu),
                                    final_rx_ms + 1U));
    tick(final_rx_ms + GATEWAY_RTU_INTERFRAME_TIMEOUT_MS);
    return final_rx_ms + GATEWAY_RTU_INTERFRAME_TIMEOUT_MS;
}

static void finish_tx(uint32_t start_ms, uint32_t wire_time_ms)
{
    for (uint32_t elapsed_ms = 0U; elapsed_ms <= wire_time_ms; ++elapsed_ms)
        tick(start_ms + elapsed_ms);
}

static uint32_t run_timeout_quiet_recovery_case(uint32_t start_ms)
{
    const uint8_t pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
    };
    const uint8_t late_byte = 0xA5U;
    const uint32_t tx_wire_time_ms =
        (uint32_t)((8U * 10000U + fake_baud_rate - 1U) / fake_baud_rate);
    const uint32_t tx_complete_ms = start_ms + tx_wire_time_ms;
    const uint32_t timeout_ms =
        tx_complete_ms + GATEWAY_RTU_RESPONSE_TIMEOUT_MS;

    /* A response timeout followed by TCP cleanup must start a fresh quiet
     * interval. With no RX, the first quiet tick must not release the bus
     * based on the earlier TX-complete timestamp. */
    test_now_ms = start_ms;
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), start_ms));
    finish_tx(start_ms, tx_wire_time_ms);
    tick(timeout_ms);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_FAILURE);
    modbus_rtu_bridge_cancel();
    tick(timeout_ms);
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), timeout_ms));

    /* Bytes arriving while quiet restart the silent interval. A retry must
     * remain blocked until a complete interval after the last late byte. */
    queue_rx(&late_byte, 1U);
    tick(timeout_ms + 1U);
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), timeout_ms + 1U));
    tick(timeout_ms + 2U);
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), timeout_ms + 2U));
    tick(timeout_ms + 3U);
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), timeout_ms + 3U));

    /* Leave the bridge idle for the following STOP-priority case. */
    modbus_rtu_bridge_cancel();
    tick(timeout_ms + 4U);
    tick(timeout_ms + 6U);
    return timeout_ms + 6U;
}

static uint32_t run_cancelled_broadcast_recovery_case(uint32_t start_ms,
                                                      bool cancel_after_sent)
{
    const uint8_t pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
    };
    const uint32_t tx_wire_time_ms = 3U; /* Eight bytes at 38400 baud. */
    const uint32_t tx_complete_ms = start_ms + tx_wire_time_ms;
    const uint32_t cancel_ms = tx_complete_ms +
        (cancel_after_sent ? GATEWAY_RTU_INTERFRAME_TIMEOUT_MS : 1U);
    const uint32_t retry_ms = cancel_ms +
        GATEWAY_RTU_INTERFRAME_TIMEOUT_MS + 1U;
    unsigned int tx_before_cancel;

    fake_baud_rate = 38400U;
    test_now_ms = start_ms;
    tx_before_cancel = tx_count;
    assert(modbus_rtu_bridge_start(MODBUS_RTU_BROADCAST_UNIT_ID, pdu,
                                   sizeof(pdu), start_ms));
    finish_tx(start_ms, tx_wire_time_ms);

    if (cancel_after_sent) {
        tick(cancel_ms);
        assert(modbus_rtu_bridge_result() == MODBUS_RTU_BROADCAST_SENT);
    } else {
        tick(cancel_ms);
        assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    }
    modbus_rtu_bridge_cancel();
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), cancel_ms));

    /* A cancelled broadcast must move to a new quiet interval, then release
     * the bridge instead of leaving it stranded in GUARD or SENT. */
    tick(cancel_ms + 1U);
    assert(tx_count == tx_before_cancel + 1U);
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), cancel_ms + 1U));
    tick(cancel_ms + 2U);
    assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), cancel_ms + 2U));
    tick(retry_ms);
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), retry_ms));
    assert(tx_count == tx_before_cancel + 2U);

    /* Return the fake bus to IDLE for the next case. */
    modbus_rtu_bridge_cancel();
    tick(retry_ms + 1U);
    tick(retry_ms + 3U);
    return retry_ms + 3U;
}

int main(void)
{
    const uint8_t pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
    };
    uint8_t opaque_pdu[MODBUS_PDU_MAX_LENGTH];
    uint8_t response[8];
    uint8_t damaged[8];
    uint8_t taken[MODBUS_RTU_ADU_MAX_LENGTH];
    size_t taken_length = 0U;
    uint32_t next_test_ms;

    build_fc06_response(response);

    /* A fixed-length response split across scheduler ticks remains pending
     * until all bytes arrive, then succeeds only with a valid CRC/echo. */
    fake_baud_rate = 38400U;
    test_now_ms = 100U;
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), test_now_ms));
    finish_tx(100U, 3U);
    queue_rx(response, 4U);
    tick(104U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    queue_rx(&response[4], 4U);
    tick(105U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_SUCCESS);
    assert(modbus_rtu_bridge_take_response(taken, sizeof(taken), &taken_length));
    assert(taken_length == sizeof(response));
    assert(memcmp(taken, response, sizeof(response)) == 0);

    /* A complete frame with a bad CRC is rejected, even though its length and
     * write echo match. */
    tick(107U); /* Full RTU silent interval after the successful response. */
    test_now_ms = 108U;
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), test_now_ms));
    finish_tx(108U, 3U);
    memcpy(damaged, response, sizeof(damaged));
    damaged[7] ^= 0x80U;
    queue_rx(damaged, sizeof(damaged));
    tick(112U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_FAILURE);

    /* At a scanned low rate, the maximum-size vendor PDU takes 103 ms on an
     * 8N1 wire. TX remains bounded but must not trip the 50 ms response timer;
     * the response window begins after the UART confirms the final stop bit. */
    modbus_rtu_bridge_cancel();
    tick(114U); /* Re-anchor after cancellation of the failed response. */
    tick(116U); /* One full 2 ms quiet interval has elapsed. */
    memset(opaque_pdu, 0x5AU, sizeof(opaque_pdu));
    opaque_pdu[0] = 0x41U; /* Transparent vendor-specific function. */
    fake_baud_rate = 25000U;
    test_now_ms = 117U;
    assert(modbus_rtu_bridge_start(1U, opaque_pdu, sizeof(opaque_pdu),
                                   test_now_ms));
    tick(167U); /* 50 ms; the frame is still transmitting. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    tick(219U); /* 102 ms; one wire-time millisecond remains. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    tick(220U); /* 103 ms wire time; TX complete. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    tick(269U); /* 49 ms after TX completion. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    tick(270U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_FAILURE);

    /* At explicit historical 38400 baud an eight-byte request takes 3 ms; it
     * still gets a full 50 ms response deadline measured from TX completion. */
    modbus_rtu_bridge_cancel();
    tick(271U); /* Anchor the post-timeout quiet interval. */
    tick(273U);
    fake_baud_rate = 38400U;
    test_now_ms = 274U;
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), test_now_ms));
    finish_tx(274U, 3U);
    tick(326U); /* 49 ms after TX completed at 277 ms. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    tick(327U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_FAILURE);

    /* Exercise scheduler-fragmented normal responses at all candidate rates:
     * FC03 one register (7 bytes), FC06 echo (8 bytes), and FC03 nineteen
     * registers (43 bytes). Each partial frame stays pending, and the next
     * transaction remains blocked until the rounded RTU quiet interval. */
    modbus_rtu_bridge_cancel();
    tick(328U); /* Anchor quiet after the response timeout. */
    tick(330U);
    next_test_ms = 331U;
    for (uint32_t baud_index = 0U; baud_index < 3U; ++baud_index) {
        const uint32_t baud = baud_index == 0U ? 38400U :
                              baud_index == 1U ? 57600U : 115200U;
        next_test_ms = run_fragmented_response_case(next_test_ms, baud, 7U);
        next_test_ms = run_fragmented_response_case(next_test_ms, baud, 8U);
        next_test_ms = run_fragmented_response_case(next_test_ms, baud, 43U);
    }

    fake_baud_rate = 38400U;
    next_test_ms = run_timeout_quiet_recovery_case(next_test_ms);
    next_test_ms = run_cancelled_broadcast_recovery_case(next_test_ms, false);
    next_test_ms = run_cancelled_broadcast_recovery_case(next_test_ms, true);
    /* The quiet anchor and inter-frame deadline use wrap-safe uint32_t time. */
    next_test_ms = run_cancelled_broadcast_recovery_case(UINT32_MAX - 5U,
                                                          false);

    /* STOP preempts active TX but waits a full silent interval before its
     * broadcast. Ordinary requests remain blocked while safety owns dispatch. */
    test_now_ms = next_test_ms;
    assert(modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), test_now_ms));
    assert(tx_active);
    {
        const uint32_t stop_start_ms = test_now_ms;
        const unsigned int tx_before_stop = tx_count;
        const unsigned int aborts_before_stop = abort_count;
        modbus_rtu_bridge_request_mks_emergency_stop();
        assert(!tx_active && abort_count == aborts_before_stop + 1U);
        assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu), stop_start_ms));
        queue_rx(response, 1U);
        tick(stop_start_ms + 1U);
        assert(tx_count == tx_before_stop);
        tick(stop_start_ms + 2U);
        assert(tx_count == tx_before_stop);
        queue_rx(&response[1], 1U);
        tick(stop_start_ms + 3U);
        assert(tx_count == tx_before_stop);
        tick(stop_start_ms + 4U);
        assert(tx_count == tx_before_stop);
        tick(stop_start_ms + 5U);
        assert(tx_count == tx_before_stop);
        tick(stop_start_ms + 6U);
        assert(tx_count == tx_before_stop + 1U);
        assert(tx_frame[0] == MODBUS_RTU_BROADCAST_UNIT_ID);
        assert(modbus_rtu_bridge_safety_active());

        /* After the fast broadcast, a per-unit timeout must still hold the
         * bus quiet before STOP verification proceeds to the next drive. */
        finish_tx(stop_start_ms + 6U, 3U);
        tick(stop_start_ms + 10U);
        assert(tx_count == tx_before_stop + 1U);
        tick(stop_start_ms + 11U);
        assert(tx_count == tx_before_stop + 1U);
        tick(stop_start_ms + 12U);
        assert(tx_count == tx_before_stop + 2U);
        assert(tx_frame[0] == GATEWAY_MKS_UNIT_ID_FIRST);

        finish_tx(stop_start_ms + 12U, 3U);
        tick(stop_start_ms + 65U); /* Unit 1 response deadline expires. */
        assert(tx_count == tx_before_stop + 2U);
        tick(stop_start_ms + 66U); /* Record Unit 1 failure; enter quiet. */
        assert((modbus_rtu_bridge_safety_failure_mask() & 0x01U) != 0U);
        assert(tx_count == tx_before_stop + 2U);
        tick(stop_start_ms + 67U);
        assert(tx_count == tx_before_stop + 2U);
        tick(stop_start_ms + 68U);
        assert(tx_count == tx_before_stop + 2U);
        tick(stop_start_ms + 69U);
        assert(tx_count == tx_before_stop + 2U);
        assert(modbus_rtu_bridge_safety_active());
        assert(!modbus_rtu_bridge_start(1U, pdu, sizeof(pdu),
                                        stop_start_ms + 69U));
        tick(stop_start_ms + 70U);
        assert(tx_count == tx_before_stop + 3U);
        assert(tx_frame[0] == GATEWAY_MKS_UNIT_ID_FIRST + 1U);
        assert(modbus_rtu_bridge_safety_active());
    }
    return 0;
}
#endif
