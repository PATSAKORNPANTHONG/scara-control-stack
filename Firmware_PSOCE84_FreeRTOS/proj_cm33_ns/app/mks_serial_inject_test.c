/*
 * Interactive serial commissioning test for the PSoC's RS-485 port.
 *
 * A PC sends this ASCII line through the KitProg3 debug UART (115200, 8N1):
 *
 *     RUN <unit> <CW|CCW> <speed-rpm> <duration-ms> <accel>\n
 *
 * Example: RUN 3 CW 60 1000 100
 *
 * The PSoC sends Modbus RTU FC04/FC06/FC10 frames on SCB10 at the configured
 * gateway baud rate, 8N1.
 * It prints every request/response and always sends an explicit normal stop
 * after the requested duration or after a failure following a motion command.
 */
#include "mks_serial_inject_test.h"
#include "gateway_config.h"

#include <ctype.h>
#include <stdio.h>
#include <string.h>

#include "board_safe_state.h"
#include "cycfg_peripherals.h"
#include "gateway_rs485_uart.h"
#include "modbus_protocol.h"

#define DEBUG_LINE_CAPACITY       (80U)
#define RTU_FRAME_CAPACITY        (32U)
#define RTU_RESPONSE_TIMEOUT_MS   (100U)
#define RTU_SILENCE_MS            (3U)

#define MKS_FC_READ_INPUT         (0x04U)
#define MKS_FC_WRITE_SINGLE        (0x06U)
#define MKS_FC_WRITE_MULTIPLE     (0x10U)
#define MKS_REG_CUMULATIVE_POSITION (0x0031U)
#define MKS_REG_STATUS             (0x00F1U)
#define MKS_REG_ENABLE             (0x00F3U)
#define MKS_REG_ABSOLUTE_COORDINATE (0x00F5U)
#define MKS_REG_SPEED              (0x00F6U)

#define AUTO_ABSOLUTE_OUT_COUNTS   (1000)
#define AUTO_ABSOLUTE_ZERO_COUNTS  (0)
#define AUTO_ABSOLUTE_SPEED_RPM    (60U)
#define AUTO_ABSOLUTE_ACCELERATION (100U)
#define AUTO_ABSOLUTE_DWELL_MS     (1500U)
#define AUTO_ABSOLUTE_CYCLE_PAUSE_MS (1000U)

typedef enum {
    TEST_IDLE = 0,
    TEST_STATUS_BEFORE,
    TEST_ENABLE,
    TEST_RUN,
    TEST_WAIT_DURATION,
    TEST_STOP,
    TEST_STATUS_AFTER,
    TEST_PROBE,
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
    TEST_AUTO_READ_ORIGIN,
    TEST_AUTO_ENABLE,
    TEST_AUTO_MOVE_OUT,
    TEST_AUTO_WAIT_OUT,
    TEST_AUTO_MOVE_BACK,
    TEST_AUTO_WAIT_BACK,
#endif
    TEST_FINISHED
} test_state_t;

static char command_line[DEBUG_LINE_CAPACITY];
static size_t command_length;
static uint8_t request_frame[RTU_FRAME_CAPACITY];
static size_t request_length;
static uint8_t response_frame[RTU_FRAME_CAPACITY];
static size_t response_length;
/* Keep a validated copy after releasing the RTU transaction so read data can
 * be decoded by the state machine. */
static uint8_t validated_response[RTU_FRAME_CAPACITY];
static size_t validated_response_length;
static uint8_t expected_unit;
static uint8_t expected_function;
static bool transaction_active;
static bool transaction_transmitting;
static uint32_t transaction_started_ms;
static uint32_t last_rx_ms;
static test_state_t state;
static uint8_t unit_id;
static uint8_t direction;
static uint8_t acceleration;
static uint16_t speed_rpm;
static uint32_t duration_ms;
static uint32_t phase_deadline_ms;
static uint32_t auto_probe_due_ms;
static bool motion_was_sent;
static bool fail_after_stop;
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
static uint8_t encoder_probe_unit;
#endif
#if defined(GATEWAY_MKS_AUTO_MOTION_TEST)
static bool auto_motion_attempted;
#endif
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
static uint8_t auto_absolute_unit;
static int32_t auto_absolute_origin;
static bool auto_absolute_complete;
#endif

static void finish(bool success);

static bool elapsed(uint32_t now_ms, uint32_t then_ms, uint32_t interval_ms)
{
    return (uint32_t)(now_ms - then_ms) >= interval_ms;
}

static uint16_t crc16_modbus(const uint8_t *data, size_t length)
{
    uint16_t crc = 0xFFFFU;
    size_t index;

    for (index = 0U; index < length; ++index) {
        uint8_t bit;
        crc ^= data[index];
        for (bit = 0U; bit < 8U; ++bit)
            crc = (crc & 1U) != 0U ? (uint16_t)((crc >> 1U) ^ 0xA001U) :
                                      (uint16_t)(crc >> 1U);
    }
    return crc;
}

static void print_hex(const uint8_t *data, size_t length)
{
    size_t index;
    for (index = 0U; index < length; ++index)
        printf("%02X%s", data[index], index + 1U == length ? "" : " ");
}

static void reset_transaction(void)
{
    transaction_active = false;
    transaction_transmitting = false;
    request_length = 0U;
    response_length = 0U;
}

static bool response_valid(void)
{
    uint16_t received_crc;

    if (response_length < 5U || response_frame[0] != expected_unit ||
        (response_frame[1] != expected_function &&
         response_frame[1] != (uint8_t)(expected_function | 0x80U)))
        return false;
    received_crc = (uint16_t)response_frame[response_length - 2U] |
                   ((uint16_t)response_frame[response_length - 1U] << 8U);
    return crc16_modbus(response_frame, response_length - 2U) == received_crc;
}

static bool begin_request(const uint8_t *pdu, size_t pdu_length,
                          uint32_t now_ms)
{
    uint16_t crc;

    if (transaction_active || !pdu || pdu_length == 0U ||
        pdu_length + 3U > sizeof(request_frame))
        return false;
    request_frame[0] = unit_id;
    memcpy(&request_frame[1], pdu, pdu_length);
    crc = crc16_modbus(request_frame, pdu_length + 1U);
    request_frame[pdu_length + 1U] = (uint8_t)crc;
    request_frame[pdu_length + 2U] = (uint8_t)(crc >> 8U);
    request_length = pdu_length + 3U;
    expected_unit = unit_id;
    expected_function = pdu[0];
    response_length = 0U;
    validated_response_length = 0U;
    transaction_started_ms = now_ms;
    last_rx_ms = now_ms;
    transaction_active = gateway_rs485_uart_start_tx(request_frame, request_length);
    transaction_transmitting = transaction_active;
    if (transaction_active) {
        printf("[MKS] TX ");
        print_hex(request_frame, request_length);
        printf("\r\n");
    }
    return transaction_active;
}

/* Returns 0=pending, 1=valid response, -1=timeout/invalid response. */
static int service_transaction(uint32_t now_ms)
{
    size_t received;

    if (!transaction_active) return -1;
    if (transaction_transmitting) {
        gateway_rs485_uart_service_tx();
        if (!gateway_rs485_uart_tx_complete()) {
            if (elapsed(now_ms, transaction_started_ms, RTU_RESPONSE_TIMEOUT_MS)) {
                printf("[MKS] FAIL TX timeout\r\n");
                gateway_rs485_uart_abort();
                reset_transaction();
                return -1;
            }
            return 0;
        }
        transaction_transmitting = false;
        last_rx_ms = now_ms;
        printf("[MKS] DE release: irq=%lu sync=%lu fallback=%lu\\r\\n",
               (unsigned long)gateway_rs485_uart_tx_done_irq_count(),
               (unsigned long)gateway_rs485_uart_tx_done_sync_count(),
               (unsigned long)gateway_rs485_uart_tx_done_fallback_count());
    }

    received = gateway_rs485_uart_read_available(
        &response_frame[response_length], sizeof(response_frame) - response_length);
    if (received != 0U) {
        response_length += received;
        last_rx_ms = now_ms;
    }

    if (response_length != 0U && elapsed(now_ms, last_rx_ms, RTU_SILENCE_MS)) {
        printf("[MKS] RX ");
        print_hex(response_frame, response_length);
        printf("\r\n");
        if (response_valid()) {
            memcpy(validated_response, response_frame, response_length);
            validated_response_length = response_length;
            reset_transaction();
            return 1;
        }
        printf("[MKS] FAIL invalid response (unit/function/CRC)\r\n");
        reset_transaction();
        return -1;
    }

    if (elapsed(now_ms, transaction_started_ms, RTU_RESPONSE_TIMEOUT_MS)) {
        printf("[MKS] FAIL response timeout; RX bytes=%u\r\n",
               (unsigned int)response_length);
        reset_transaction();
        return -1;
    }
    return 0;
}

static bool start_status(uint32_t now_ms)
{
    const uint8_t pdu[] = { MKS_FC_READ_INPUT, 0x00U, 0xF1U, 0x00U, 0x01U };
    return begin_request(pdu, sizeof(pdu), now_ms);
}

static bool start_cumulative_position(uint32_t now_ms)
{
    const uint8_t pdu[] = { MKS_FC_READ_INPUT, 0x00U, 0x31U,
                            0x00U, 0x03U };
    return begin_request(pdu, sizeof(pdu), now_ms);
}

static int64_t decode_signed48(const uint8_t *data)
{
    int64_t value = ((int64_t)data[0] << 40U) |
                    ((int64_t)data[1] << 32U) |
                    ((int64_t)data[2] << 24U) |
                    ((int64_t)data[3] << 16U) |
                    ((int64_t)data[4] << 8U) |
                    (int64_t)data[5];

    if ((value & ((int64_t)1 << 47U)) != 0)
        value -= ((int64_t)1 << 48U);
    return value;
}

static bool start_enable(uint32_t now_ms)
{
    const uint8_t pdu[] = { MKS_FC_WRITE_SINGLE, 0x00U, 0xF3U,
                            0x00U, 0x01U };
    return begin_request(pdu, sizeof(pdu), now_ms);
}

static bool start_speed(bool timed, uint32_t now_ms)
{
    uint8_t pdu[14];
    const uint32_t runtime_10ms = duration_ms / 10U;
    const uint16_t selected_speed = timed ? speed_rpm : 0U;
    const uint16_t quantity = timed ? 4U : 2U;
    const uint8_t byte_count = timed ? 8U : 4U;

    pdu[0] = MKS_FC_WRITE_MULTIPLE;
    pdu[1] = 0x00U; pdu[2] = 0xF6U;
    pdu[3] = 0x00U; pdu[4] = (uint8_t)quantity;
    pdu[5] = byte_count;
    pdu[6] = timed ? direction : 0U;
    pdu[7] = acceleration;
    pdu[8] = (uint8_t)(selected_speed >> 8U);
    pdu[9] = (uint8_t)selected_speed;
    if (timed) {
        pdu[10] = (uint8_t)(runtime_10ms >> 24U);
        pdu[11] = (uint8_t)(runtime_10ms >> 16U);
        pdu[12] = (uint8_t)(runtime_10ms >> 8U);
        pdu[13] = (uint8_t)runtime_10ms;
    }
    return begin_request(pdu, timed ? sizeof(pdu) : 10U, now_ms);
}

#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
static bool start_absolute_position(int32_t target_counts, uint32_t now_ms)
{
    uint8_t pdu[14];
    const uint32_t target = (uint32_t)target_counts;

    pdu[0] = MKS_FC_WRITE_MULTIPLE;
    pdu[1] = 0x00U; pdu[2] = 0xF5U;
    pdu[3] = 0x00U; pdu[4] = 0x04U;
    pdu[5] = 0x08U;
    pdu[6] = 0x00U; pdu[7] = AUTO_ABSOLUTE_ACCELERATION;
    pdu[8] = (uint8_t)(AUTO_ABSOLUTE_SPEED_RPM >> 8U);
    pdu[9] = (uint8_t)AUTO_ABSOLUTE_SPEED_RPM;
    pdu[10] = (uint8_t)(target >> 24U);
    pdu[11] = (uint8_t)(target >> 16U);
    pdu[12] = (uint8_t)(target >> 8U);
    pdu[13] = (uint8_t)target;
    return begin_request(pdu, sizeof(pdu), now_ms);
}

static bool valid_position_response(void)
{
    return validated_response_length == 11U &&
           validated_response[1] == MKS_FC_READ_INPUT &&
           validated_response[2] == 6U;
}

static bool valid_absolute_response(void)
{
    return validated_response_length == 8U &&
           validated_response[1] == MKS_FC_WRITE_MULTIPLE &&
           validated_response[2] == 0x00U && validated_response[3] == 0xF5U &&
           validated_response[4] == 0x00U && validated_response[5] == 0x04U;
}

static void start_auto_absolute_unit(uint32_t now_ms)
{
    unit_id = auto_absolute_unit;
    direction = 1U;
    speed_rpm = AUTO_ABSOLUTE_SPEED_RPM;
    duration_ms = AUTO_ABSOLUTE_DWELL_MS;
    acceleration = AUTO_ABSOLUTE_ACCELERATION;
    motion_was_sent = false;
    fail_after_stop = false;
    state = TEST_AUTO_READ_ORIGIN;
    printf("[MKS-AUTO] unit=%u command absolute 1000 then absolute 0\\r\\n",
           (unsigned int)unit_id);
    if (!start_cumulative_position(now_ms)) finish(false);
}
#endif

static void finish(bool success)
{
    printf("RESULT %s unit=%u direction=%s speed=%u duration_ms=%lu\r\n",
           success ? "PASS" : "FAIL", (unsigned int)unit_id,
           direction != 0U ? "CW" : "CCW", (unsigned int)speed_rpm,
           (unsigned long)duration_ms);
    state = TEST_IDLE;
    motion_was_sent = false;
    fail_after_stop = false;
}

static void fail_or_stop(uint32_t now_ms, const char *reason)
{
    printf("[MKS] FAIL %s\r\n", reason);
    if (motion_was_sent) {
        fail_after_stop = true;
        state = TEST_STOP;
        if (!start_speed(false, now_ms)) finish(false);
    } else {
        finish(false);
    }
}

static void begin_run(uint8_t parsed_unit, uint8_t parsed_direction,
                      uint16_t parsed_speed, uint32_t parsed_duration,
                      uint8_t parsed_accel, uint32_t now_ms)
{
    unit_id = parsed_unit;
    direction = parsed_direction;
    speed_rpm = parsed_speed;
    duration_ms = parsed_duration;
    acceleration = parsed_accel;
    motion_was_sent = false;
    fail_after_stop = false;
    state = TEST_STATUS_BEFORE;
    printf("[MKS] RUN unit=%u direction=%s speed=%u duration_ms=%lu accel=%u\r\n",
           (unsigned int)unit_id, direction != 0U ? "CW" : "CCW",
           (unsigned int)speed_rpm, (unsigned long)duration_ms,
           (unsigned int)acceleration);
    if (!start_status(now_ms)) finish(false);
}

static void process_line(uint32_t now_ms)
{
    unsigned int parsed_unit;
    unsigned int parsed_speed;
    unsigned long parsed_duration;
    unsigned int parsed_accel;
    char parsed_direction[8];
    size_t index;
    int fields;

    command_line[command_length] = '\0';
    if (command_length == 0U) return;
    if (state != TEST_IDLE || transaction_active) {
        printf("[MKS] BUSY; wait for RESULT\r\n");
        return;
    }
    fields = sscanf(command_line, "RUN %u %7s %u %lu %u", &parsed_unit,
                    parsed_direction, &parsed_speed, &parsed_duration,
                    &parsed_accel);
    if (fields != 5) {
        printf("[MKS] usage: RUN <unit 1..3> <CW|CCW> <rpm 1..3000> <duration_ms 10..42949672> <accel 0..255>\r\n");
        return;
    }
    for (index = 0U; parsed_direction[index] != '\0'; ++index)
        parsed_direction[index] = (char)toupper((unsigned char)parsed_direction[index]);
    if (parsed_unit < 1U || parsed_unit > 3U || parsed_speed < 1U ||
        parsed_speed > 3000U || parsed_duration < 10UL ||
        parsed_duration > 42949672UL || parsed_accel > 255U ||
        (strcmp(parsed_direction, "CW") != 0 && strcmp(parsed_direction, "CCW") != 0)) {
        printf("[MKS] FAIL parameter range\r\n");
        return;
    }
    begin_run((uint8_t)parsed_unit,
              (uint8_t)(strcmp(parsed_direction, "CW") == 0 ? 1U : 0U),
              (uint16_t)parsed_speed, (uint32_t)parsed_duration,
              (uint8_t)parsed_accel, now_ms);
}

static void service_debug_uart(uint32_t now_ms)
{
    uint8_t bytes[16];
    size_t count;
    size_t index;
    uint32_t available;

    /* Read individual words after checking FIFO occupancy.  SCB2 is also
     * owned by retarget-io for printf; using GetArray here can contend with
     * that middleware on this BSP and stall the standalone state machine. */
    available = Cy_SCB_UART_GetNumInRxFifo(CYBSP_DEBUG_UART_HW);
    count = available < sizeof(bytes) ? (size_t)available : sizeof(bytes);
    for (index = 0U; index < count; ++index)
        bytes[index] = (uint8_t)Cy_SCB_UART_Get(CYBSP_DEBUG_UART_HW);
    for (index = 0U; index < count; ++index) {
        const uint8_t value = bytes[index];
        if (value == '\r' || value == '\n') {
            if (command_length != 0U) {
                process_line(now_ms);
                command_length = 0U;
            }
        } else if (command_length + 1U < sizeof(command_line)) {
            command_line[command_length++] = (char)value;
        } else {
            command_length = 0U;
            printf("[MKS] FAIL command too long\r\n");
        }
    }
}

bool mks_serial_inject_test_init(void)
{
    board_safe_state_init();
    command_length = 0U;
    state = TEST_IDLE;
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
    encoder_probe_unit = 1U;
#endif
#if defined(GATEWAY_MKS_AUTO_MOTION_TEST)
    auto_motion_attempted = false;
#endif
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
    auto_absolute_unit = 1U;
    auto_absolute_complete = false;
#endif
    reset_transaction();
    if (!gateway_rs485_uart_init()) return false;
    printf("===============================================================\r\n");
    printf("MKS serial inject test: DEBUG UART=115200 8N1; RS485=%lu 8N1\r\n",
           (unsigned long)GATEWAY_RS485_BAUD_RATE);
    printf("Command: RUN <unit> <CW|CCW> <rpm> <duration_ms> <accel>\r\n");
    printf("Example: RUN 3 CW 60 1000 100\r\n");
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
    printf("AUTO: loop U1/U2/U3: absolute 1000 then absolute 0\r\n");
#endif
    printf("===============================================================\r\n");
    return true;
}

void mks_serial_inject_test_poll(uint32_t now_ms)
{
    int result;

    service_debug_uart(now_ms);
    if (state == TEST_IDLE) {
        /* This read-only heartbeat proves both the diagnostic image and the
        * PSoC-to-drive path even on a KitProg3 setup where host-to-target
         * UART RX has not yet been wired. */
        if (
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
            !auto_absolute_complete &&
#endif
            (int32_t)(now_ms - auto_probe_due_ms) >= 0) {
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
            start_auto_absolute_unit(now_ms);
            return;
#else
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
            unit_id = encoder_probe_unit;
            encoder_probe_unit = encoder_probe_unit == 3U ? 1U :
                                 (uint8_t)(encoder_probe_unit + 1U);
#else
            unit_id = 1U;
#endif
            state = TEST_PROBE;
            auto_probe_due_ms = now_ms + 1000U;
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
            printf("[MKS] ENCODER unit=%u cumulative position\\r\\n",
                   (unsigned int)unit_id);
            if (!start_cumulative_position(now_ms)) state = TEST_IDLE;
#else
            printf("[MKS] PROBE unit=1 status\\r\\n");
            if (!start_status(now_ms)) state = TEST_IDLE;
#endif
#endif
        }
        return;
    }
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
    if (state == TEST_AUTO_WAIT_OUT) {
        if ((int32_t)(now_ms - phase_deadline_ms) < 0) return;
        state = TEST_AUTO_MOVE_BACK;
        if (!start_absolute_position(AUTO_ABSOLUTE_ZERO_COUNTS, now_ms)) finish(false);
        else motion_was_sent = true;
        return;
    }
    if (state == TEST_AUTO_WAIT_BACK) {
        if ((int32_t)(now_ms - phase_deadline_ms) < 0) return;
        printf("[MKS-AUTO] PASS unit=%u accepted absolute 1000 then 0\\r\\n",
               (unsigned int)unit_id);
        if (auto_absolute_unit >= 3U) {
            printf("[MKS-AUTO] CYCLE COMPLETE U1/U2/U3; restarting\\r\\n");
            auto_absolute_unit = 1U;
            auto_probe_due_ms = now_ms + AUTO_ABSOLUTE_CYCLE_PAUSE_MS;
            state = TEST_IDLE;
        } else {
            ++auto_absolute_unit;
            auto_probe_due_ms = now_ms + 300U;
            state = TEST_IDLE;
        }
        return;
    }
#endif
    if (state == TEST_WAIT_DURATION) {
        if ((int32_t)(now_ms - phase_deadline_ms) < 0) return;
        state = TEST_STOP;
        if (!start_speed(false, now_ms)) finish(false);
        return;
    }
    if (state == TEST_FINISHED) {
        finish(!fail_after_stop);
        return;
    }
    result = service_transaction(now_ms);
    if (result == 0) return;
    if (result < 0) {
        if (state == TEST_PROBE) {
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
            printf("[MKS] ENCODER FAIL unit=%u\\r\\n", (unsigned int)unit_id);
#else
            printf("[MKS] PROBE FAIL\\r\\n");
#endif
            state = TEST_IDLE;
            return;
        }
        if (state == TEST_STOP) {
            finish(false);
            return;
        }
        fail_or_stop(now_ms, "RTU transaction");
        return;
    }

    switch (state) {
#if defined(GATEWAY_MKS_AUTO_ABSOLUTE_TEST)
    case TEST_AUTO_READ_ORIGIN:
        if (!valid_position_response()) {
            printf("[MKS-AUTO] FAIL malformed origin response unit=%u\\r\\n",
                   (unsigned int)unit_id);
            finish(false);
            break;
        }
        auto_absolute_origin = (int32_t)decode_signed48(&validated_response[3]);
        state = TEST_AUTO_ENABLE;
        if (!start_enable(now_ms)) finish(false);
        break;
    case TEST_AUTO_ENABLE:
        state = TEST_AUTO_MOVE_OUT;
        if (!start_absolute_position(AUTO_ABSOLUTE_OUT_COUNTS, now_ms)) finish(false);
        else motion_was_sent = true;
        break;
    case TEST_AUTO_MOVE_OUT:
        if (!valid_absolute_response()) {
            fail_or_stop(now_ms, "absolute +1000 response");
            break;
        }
        phase_deadline_ms = now_ms + AUTO_ABSOLUTE_DWELL_MS;
        state = TEST_AUTO_WAIT_OUT;
        break;
    case TEST_AUTO_MOVE_BACK:
        if (!valid_absolute_response()) {
            fail_or_stop(now_ms, "absolute return response");
            break;
        }
        phase_deadline_ms = now_ms + AUTO_ABSOLUTE_DWELL_MS;
        state = TEST_AUTO_WAIT_BACK;
        break;
#endif
    case TEST_PROBE:
#if defined(GATEWAY_MKS_ENCODER_READ_TEST)
        if (validated_response_length != 11U ||
            validated_response[1] != MKS_FC_READ_INPUT ||
            validated_response[2] != 6U) {
            printf("[MKS] ENCODER FAIL malformed response unit=%u\\r\\n",
                   (unsigned int)unit_id);
        } else {
            const int64_t raw_counts = decode_signed48(&validated_response[3]);
            const int32_t counts = raw_counts > INT32_MAX ? INT32_MAX :
                                   raw_counts < INT32_MIN ? INT32_MIN :
                                   (int32_t)raw_counts;
            printf("[MKS] ENCODER PASS unit=%u counts=%ld raw=%02X%02X%02X%02X%02X%02X\\r\\n",
                   (unsigned int)unit_id, (long)counts,
                   validated_response[3], validated_response[4],
                   validated_response[5], validated_response[6],
                   validated_response[7], validated_response[8]);
        }
        state = TEST_IDLE;
#else
        printf("[MKS] PROBE PASS\\r\\n");
#if defined(GATEWAY_MKS_AUTO_MOTION_TEST)
        if (!auto_motion_attempted) {
            /* One bounded physical-path test after a verified FC04 response:
             * Unit 2, CCW, 60 RPM, 1000 ms, acceleration 100.  The regular
             * state machine then sends an explicit normal stop. */
            auto_motion_attempted = true;
            begin_run(2U, 0U, 60U, 1000U, 100U, now_ms);
        } else {
            state = TEST_IDLE;
        }
#else
        state = TEST_IDLE;
#endif
#endif
        break;
    case TEST_STATUS_BEFORE:
        state = TEST_ENABLE;
        if (!start_enable(now_ms)) finish(false);
        break;
    case TEST_ENABLE:
        state = TEST_RUN;
        if (!start_speed(true, now_ms)) finish(false);
        else motion_was_sent = true;
        break;
    case TEST_RUN:
        phase_deadline_ms = now_ms + duration_ms + 250U;
        state = TEST_WAIT_DURATION;
        break;
    case TEST_STOP:
        state = TEST_STATUS_AFTER;
        if (!start_status(now_ms)) finish(false);
        break;
    case TEST_STATUS_AFTER:
        state = TEST_FINISHED;
        break;
    default:
        finish(false);
        break;
    }
}
