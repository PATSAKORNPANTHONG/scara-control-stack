/*
 * USB-RS485 <-> isolated transceiver <-> PSoC echo test.
 *
 * Request:  A5 5A sequence length payload... CRC16-low CRC16-high
 * Response: 5A A5 sequence length payload... CRC16-low CRC16-high
 *
 * CRC-16/Modbus covers every byte except the two CRC bytes. The distinct
 * request/response start bytes let the PC tool ignore local echo produced by
 * some low-cost USB-RS485 adapters.
 *
 * No loop waits for UART data or transmission. Each poll consumes at most one
 * small RX slice, and gateway_rs485_uart_service_tx() advances TX only as far
 * as the hardware FIFO permits.
 */
#include "rs485_echo_test.h"

#include <stddef.h>
#include "board_safe_state.h"
#include "gateway_rs485_uart.h"

#define TEST_REQUEST_SOF_0       (0xA5U)
#define TEST_REQUEST_SOF_1       (0x5AU)
#define TEST_RESPONSE_SOF_0      (0x5AU)
#define TEST_RESPONSE_SOF_1      (0xA5U)
#define TEST_MAX_PAYLOAD         (64U)
#define TEST_FRAME_OVERHEAD      (6U)
#define TEST_MAX_FRAME           (TEST_MAX_PAYLOAD + TEST_FRAME_OVERHEAD)
#define TEST_RX_SLICE            (32U)
#define TEST_PARTIAL_TIMEOUT_MS  (20U)

static uint8_t rx_frame[TEST_MAX_FRAME];
static uint8_t tx_frame[TEST_MAX_FRAME];
static size_t rx_length;
static uint32_t last_rx_ms;
static bool response_active;

static uint16_t crc16_modbus(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xFFFFU;
    size_t index;

    for (index = 0U; index < length; index++) {
        uint8_t bit;
        crc ^= data[index];
        for (bit = 0U; bit < 8U; bit++) {
            crc = (crc & 1U) != 0U
                      ? (uint16_t)((crc >> 1U) ^ 0xA001U)
                      : (uint16_t)(crc >> 1U);
        }
    }
    return crc;
}

static void parser_reset(void)
{
    rx_length = 0U;
}

static void start_response(void)
{
    const uint8_t payload_length = rx_frame[3];
    const size_t frame_length = (size_t)payload_length + TEST_FRAME_OVERHEAD;
    uint16_t crc;
    size_t index;

    tx_frame[0] = TEST_RESPONSE_SOF_0;
    tx_frame[1] = TEST_RESPONSE_SOF_1;
    tx_frame[2] = rx_frame[2];
    tx_frame[3] = payload_length;
    for (index = 0U; index < (size_t)payload_length; index++) {
        tx_frame[4U + index] = rx_frame[4U + index];
    }
    crc = crc16_modbus(tx_frame, frame_length - 2U);
    tx_frame[frame_length - 2U] = (uint8_t)(crc & 0xFFU);
    tx_frame[frame_length - 1U] = (uint8_t)(crc >> 8U);

    response_active = gateway_rs485_uart_start_tx(tx_frame, frame_length);
    parser_reset();
}

static void accept_byte(uint8_t value, uint32_t now_ms)
{
    size_t expected_length;
    uint16_t expected_crc;
    uint16_t received_crc;

    /* Resynchronize without buffering arbitrary line noise indefinitely. */
    if (rx_length == 0U) {
        if (value != TEST_REQUEST_SOF_0) return;
        rx_frame[rx_length++] = value;
        last_rx_ms = now_ms;
        return;
    }
    if (rx_length == 1U && value != TEST_REQUEST_SOF_1) {
        rx_length = (value == TEST_REQUEST_SOF_0) ? 1U : 0U;
        rx_frame[0] = TEST_REQUEST_SOF_0;
        last_rx_ms = now_ms;
        return;
    }

    if (rx_length >= sizeof(rx_frame)) {
        parser_reset();
        return;
    }
    rx_frame[rx_length++] = value;
    last_rx_ms = now_ms;

    if (rx_length < 4U) return;
    if (rx_frame[3] > TEST_MAX_PAYLOAD) {
        parser_reset();
        return;
    }

    expected_length = (size_t)rx_frame[3] + TEST_FRAME_OVERHEAD;
    if (rx_length < expected_length) return;
    if (rx_length > expected_length) {
        parser_reset();
        return;
    }

    expected_crc = crc16_modbus(rx_frame, expected_length - 2U);
    received_crc = (uint16_t)rx_frame[expected_length - 2U] |
                   ((uint16_t)rx_frame[expected_length - 1U] << 8U);
    if (received_crc == expected_crc) start_response();
    else parser_reset(); /* A corrupt packet is intentionally not answered. */
}

bool rs485_echo_test_init(void)
{
    /* Receive is the safe/default direction: DIR_CTRL=LOW. */
    board_safe_state_init();
    parser_reset();
    last_rx_ms = 0U;
    response_active = false;
    return gateway_rs485_uart_init();
}

void rs485_echo_test_poll(uint32_t now_ms)
{
    uint8_t bytes[TEST_RX_SLICE];
    size_t count;
    size_t index;

    gateway_rs485_uart_service_tx();
    if (response_active) {
        if (gateway_rs485_uart_tx_complete()) response_active = false;
        else return;
    }

    if (rx_length != 0U &&
        (uint32_t)(now_ms - last_rx_ms) >= TEST_PARTIAL_TIMEOUT_MS) {
        parser_reset();
    }

    count = gateway_rs485_uart_read_available(bytes, sizeof(bytes));
    for (index = 0U; index < count && !response_active; index++) {
        accept_byte(bytes[index], now_ms);
    }
}
