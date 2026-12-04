/* Host-only test of the real RTU broadcast state machine. */
#ifdef MODBUS_RTU_BROADCAST_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "gateway_rs485_uart.h"
#include "gateway_config.h"
#include "modbus_protocol.h"
#include "modbus_rtu_bridge.h"

static uint8_t captured_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t captured_length;
static bool fake_tx_active;
static unsigned int fake_rx_reads;
static uint8_t fake_rx_frame[MODBUS_RTU_ADU_MAX_LENGTH];
static size_t fake_rx_length;
static size_t fake_rx_offset;

void gateway_io_map_publish_rtu_diagnostics(uint16_t requests,
                                            uint16_t successes,
                                            uint16_t empty_timeouts,
                                            uint16_t invalid_frames,
                                            uint16_t last_rx_length,
                                            uint16_t last_result)
{
    (void)requests; (void)successes; (void)empty_timeouts;
    (void)invalid_frames; (void)last_rx_length; (void)last_result;
}

bool gateway_rs485_uart_init(void) { return true; }
uint32_t gateway_rs485_uart_get_baud_rate(void) { return GATEWAY_RS485_BAUD_RATE; }

bool gateway_rs485_uart_start_tx(const uint8_t *data, size_t length)
{
    if (!data || length == 0U || length > sizeof(captured_frame) || fake_tx_active)
        return false;
    memcpy(captured_frame, data, length);
    captured_length = length;
    fake_tx_active = true;
    return true;
}

void gateway_rs485_uart_service_tx(void) { fake_tx_active = false; }
bool gateway_rs485_uart_tx_complete(void) { return !fake_tx_active; }
void gateway_rs485_uart_abort(void) { fake_tx_active = false; }

size_t gateway_rs485_uart_read_available(uint8_t *data, size_t capacity)
{
    size_t available = fake_rx_length - fake_rx_offset;
    size_t take = available < capacity ? available : capacity;
    fake_rx_reads++;
    if (!data || take == 0U) return 0U;
    memcpy(data, &fake_rx_frame[fake_rx_offset], take);
    fake_rx_offset += take;
    return take;
}

static void set_fake_rx(const uint8_t *frame, size_t length)
{
    assert(frame && length <= sizeof(fake_rx_frame));
    memcpy(fake_rx_frame, frame, length);
    fake_rx_length = length;
    fake_rx_offset = 0U;
}

int main(void)
{
    const uint8_t pdu[] = {
        MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF7U, 0x00U, 0x01U
    };
    uint16_t crc;

    assert(modbus_rtu_bridge_start(MODBUS_RTU_BROADCAST_UNIT_ID, pdu,
                                   sizeof(pdu), 100U));
    assert(captured_length == 8U);
    assert(captured_frame[0] == MODBUS_RTU_BROADCAST_UNIT_ID);
    assert(memcmp(&captured_frame[1], pdu, sizeof(pdu)) == 0);
    crc = modbus_rtu_crc16(captured_frame, captured_length - 2U);
    assert(captured_frame[6] == (uint8_t)crc);
    assert(captured_frame[7] == (uint8_t)(crc >> 8U));

    modbus_rtu_bridge_tick(100U); /* UART drains; enter silent guard. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    modbus_rtu_bridge_tick(101U);
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_PENDING);
    modbus_rtu_bridge_tick(102U); /* 1.75 ms margin rounded to 2 ms. */
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_BROADCAST_SENT);
    assert(fake_rx_reads == 0U);
    assert(modbus_rtu_bridge_take_broadcast_sent());
    assert(modbus_rtu_bridge_result() == MODBUS_RTU_IDLE);

    /* MKS-specific FC06 failure (data=0xFFFF) is a valid response for the TCP
     * bridge to forward, not a damaged write echo. */
    {
        const uint8_t failed_pdu[] = {
            MODBUS_FC_WRITE_SINGLE_REGISTER, 0x00U, 0xF3U, 0x00U, 0x02U
        };
        uint8_t failed_response[] = {1U, MODBUS_FC_WRITE_SINGLE_REGISTER,
                                     0x00U, 0xF3U, 0xFFU, 0xFFU, 0U, 0U};
        uint8_t taken[MODBUS_RTU_ADU_MAX_LENGTH];
        size_t taken_length = 0U;
        crc = modbus_rtu_crc16(failed_response, 6U);
        failed_response[6] = (uint8_t)crc;
        failed_response[7] = (uint8_t)(crc >> 8U);
        assert(modbus_rtu_bridge_start(1U, failed_pdu, sizeof(failed_pdu), 200U));
        modbus_rtu_bridge_tick(200U);
        set_fake_rx(failed_response, sizeof(failed_response));
        modbus_rtu_bridge_tick(201U);
        assert(modbus_rtu_bridge_result() == MODBUS_RTU_SUCCESS);
        assert(modbus_rtu_bridge_take_response(taken, sizeof(taken), &taken_length));
        assert(taken_length == sizeof(failed_response));
        assert(memcmp(taken, failed_response, taken_length) == 0);

        /* A complete fixed-length reply must still be followed by a full
         * silent interval before the next unit is allowed to transmit. */
        assert(!modbus_rtu_bridge_start(2U, failed_pdu,
                                        sizeof(failed_pdu), 201U));
        modbus_rtu_bridge_tick(202U);
        assert(!modbus_rtu_bridge_start(2U, failed_pdu,
                                        sizeof(failed_pdu), 202U));
        modbus_rtu_bridge_tick(203U);
        assert(modbus_rtu_bridge_start(2U, failed_pdu,
                                       sizeof(failed_pdu), 203U));
    }

    /* A PLC timeout first broadcasts the stop before per-unit verification. */
    captured_length = 0U;
    modbus_rtu_bridge_request_mks_emergency_stop();
    modbus_rtu_bridge_tick(203U);
    assert(captured_length == 0U);
    modbus_rtu_bridge_tick(204U);
    assert(captured_length == 0U);
    modbus_rtu_bridge_tick(205U);
    assert(captured_length == 0U);
    modbus_rtu_bridge_tick(206U);
    assert(captured_length == 8U);
    assert(captured_frame[0] == MODBUS_RTU_BROADCAST_UNIT_ID);
    assert(memcmp(&captured_frame[1], pdu, sizeof(pdu)) == 0);
    return 0;
}
#endif
