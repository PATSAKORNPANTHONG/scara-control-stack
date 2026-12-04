/*
 * Standalone MCP4728 AO1/AO2 diagnostic.
 *
 * This bypasses CODESYS, Modbus, W5500 and field_i2c_service.  It writes the
 * real MCP4728 through the production interrupt-driven I2C transport, reads
 * all input/EEPROM registers back, and prints enough information to separate
 * an I2C/DAC failure from a downstream LM2904/output-stage problem.
 */
#include "ao12_serial_test.h"

#include <stdio.h>
#include "gateway_i2c_bus.h"
#include "gateway_io_map.h"
#include "mcp4728.h"

#define MCP4728_ADDRESS       (0x60U)
#define AO_STEP_PERIOD_MS     (3000U)
#define AO_RETRY_MS           (1000U)
#define MCP4728_CHANNEL_BYTES (6U)

typedef struct {
    uint16_t ao1_mv;
    uint16_t ao2_mv;
} ao_step_t;

static const ao_step_t steps[] = {
    { 5000U,  7500U},
    {    0U,     0U},
    { 2500U,     0U},
    { 5000U,     0U},
    { 7500U,     0U},
    {10000U,     0U},
    {    0U,     0U},
    {    0U,  2500U},
    {    0U,  5000U},
    {    0U,  7500U},
    {    0U, 10000U},
    { 5000U,  5000U}
};

typedef enum {
    AO_TEST_READ_INITIAL = 0,
    AO_TEST_WRITE_CH1,
    AO_TEST_WRITE_CH2,
    AO_TEST_READ_VERIFY,
    AO_TEST_WAIT_STEP,
    AO_TEST_RETRY
} ao_test_state_t;

static ao_test_state_t state;
static bool operation_pending;
static uint8_t tx_data[3];
static uint8_t readback[MCP4728_READBACK_LENGTH];
static uint8_t step_index;
static uint16_t expected_code_ch1;
static uint16_t expected_code_ch2;
static uint32_t expected_applied_ch1;
static uint32_t expected_applied_ch2;
static uint32_t deadline_ms;
static uint32_t completed_cycles;

static bool time_reached(uint32_t now_ms, uint32_t deadline)
{
    return (int32_t)(now_ms - deadline) >= 0;
}

static const char *result_name(gateway_i2c_result_t result)
{
    switch (result) {
    case GATEWAY_I2C_RESULT_ERROR:   return "ERROR/NACK";
    case GATEWAY_I2C_RESULT_TIMEOUT: return "TIMEOUT";
    case GATEWAY_I2C_RESULT_SUCCESS: return "SUCCESS";
    default:                         return "NONE";
    }
}

static uint16_t input_code(uint8_t channel)
{
    const size_t high = (size_t)channel * MCP4728_CHANNEL_BYTES + 1U;
    return (uint16_t)(((uint16_t)(readback[high] & 0x0FU) << 8U) |
                      readback[high + 1U]);
}

static void print_channel(uint8_t channel, uint16_t expected_code)
{
    const size_t base = (size_t)channel * MCP4728_CHANNEL_BYTES;
    const uint8_t config = readback[base + 1U];
    const uint16_t code = input_code(channel);

    printf("[AO] CH%u raw=%02X:%02X:%02X EEPROM=%02X:%02X:%02X "
           "VREF=%s PD=%u GAIN=%u code=%u expected=%u %s\r\n",
           (unsigned int)channel + 1U,
           readback[base], readback[base + 1U], readback[base + 2U],
           readback[base + 3U], readback[base + 4U], readback[base + 5U],
           (config & 0x80U) != 0U ? "INTERNAL" : "VDD",
           (unsigned int)((config >> 5U) & 0x03U),
           (config & 0x10U) != 0U ? 2U : 1U,
           (unsigned int)code, (unsigned int)expected_code,
           code == expected_code ? "PASS" : "MISMATCH");
}

static void schedule_retry(uint32_t now_ms, const char *reason)
{
    printf("[AO] FAIL state=%u reason=%s events=0x%08lX status=0x%08lX; "
           "retry in %lu ms\r\n",
           (unsigned int)state, reason,
           (unsigned long)gateway_i2c_bus_last_error_events(),
           (unsigned long)gateway_i2c_bus_last_error_status(),
           (unsigned long)AO_RETRY_MS);
    operation_pending = false;
    deadline_ms = now_ms + AO_RETRY_MS;
    state = AO_TEST_RETRY;
}

static bool start_readback(uint32_t now_ms)
{
    if (!gateway_i2c_bus_start_read(MCP4728_ADDRESS, readback,
                                    sizeof(readback), now_ms))
        return false;
    operation_pending = true;
    return true;
}

static bool start_channel_write(uint8_t channel, uint16_t code,
                                uint32_t now_ms)
{
    if (!mcp4728_encode_channel(channel, code, tx_data)) return false;
    printf("[AO] I2C write addr=0x%02X CH%u bytes=%02X:%02X:%02X\r\n",
           MCP4728_ADDRESS, (unsigned int)channel + 1U,
           tx_data[0], tx_data[1], tx_data[2]);
    if (!gateway_i2c_bus_start_write(MCP4728_ADDRESS, tx_data,
                                     sizeof(tx_data), now_ms))
        return false;
    operation_pending = true;
    return true;
}

static bool load_commands_through_modbus_map(uint16_t ao1_mv, uint16_t ao2_mv)
{
    uint8_t write_pdu[10] = {
        0x10U, 0x00U, 0x00U, 0x00U, 0x02U, 0x04U,
        (uint8_t)(ao1_mv >> 8U), (uint8_t)ao1_mv,
        (uint8_t)(ao2_mv >> 8U), (uint8_t)ao2_mv
    };
    uint8_t response[16];
    size_t response_length = 0U;
    uint16_t command_ch1;
    uint16_t command_ch2;

    if (!gateway_io_map_process(write_pdu, sizeof(write_pdu), response,
                                sizeof(response), &response_length) ||
        response_length != 5U || response[0] != 0x10U ||
        !gateway_io_map_get_ao_command(0U, &command_ch1) ||
        !gateway_io_map_get_ao_command(1U, &command_ch2))
        return false;

    expected_applied_ch1 = gateway_io_map_apply_calibration(4U, command_ch1);
    expected_applied_ch2 = gateway_io_map_apply_calibration(5U, command_ch2);
    expected_code_ch1 = mcp4728_voltage_mv_to_code(expected_applied_ch1);
    expected_code_ch2 = mcp4728_voltage_mv_to_code(expected_applied_ch2);
    printf("[AO] REGISTER PATH: FC10 HR0=%u HR1=%u -> CAL=%lu,%lu mV "
           "-> CODE=%u,%u\r\n",
           (unsigned int)command_ch1, (unsigned int)command_ch2,
           (unsigned long)expected_applied_ch1,
           (unsigned long)expected_applied_ch2,
           (unsigned int)expected_code_ch1,
           (unsigned int)expected_code_ch2);
    return true;
}

static bool verify_applied_registers(void)
{
    const uint8_t read_pdu[5] = {0x04U, 0x00U, 0x30U, 0x00U, 0x04U};
    uint8_t response[16];
    size_t response_length = 0U;
    uint32_t ao1;
    uint32_t ao2;

    gateway_io_map_set_ao_applied(0U, expected_applied_ch1);
    gateway_io_map_set_ao_applied(1U, expected_applied_ch2);
    if (!gateway_io_map_process(read_pdu, sizeof(read_pdu), response,
                                sizeof(response), &response_length) ||
        response_length != 10U || response[0] != 0x04U || response[1] != 8U)
        return false;
    ao1 = ((uint32_t)response[2] << 24U) | ((uint32_t)response[3] << 16U) |
          ((uint32_t)response[4] << 8U) | response[5];
    ao2 = ((uint32_t)response[6] << 24U) | ((uint32_t)response[7] << 16U) |
          ((uint32_t)response[8] << 8U) | response[9];
    printf("[AO] INPUT REGISTER PATH: IR48..51 AO_APPLIED=%lu,%lu mV %s\r\n",
           (unsigned long)ao1, (unsigned long)ao2,
           ao1 == expected_applied_ch1 && ao2 == expected_applied_ch2
               ? "PASS" : "MISMATCH");
    return ao1 == expected_applied_ch1 && ao2 == expected_applied_ch2;
}

static bool begin_step(void)
{
    if (!load_commands_through_modbus_map(steps[step_index].ao1_mv,
                                          steps[step_index].ao2_mv))
        return false;
    printf("\r\n[AO] STEP=%u command: CH1=%u mV (code=%u), "
           "CH2=%u mV (code=%u)\r\n",
           (unsigned int)step_index,
           (unsigned int)steps[step_index].ao1_mv,
           (unsigned int)expected_code_ch1,
           (unsigned int)steps[step_index].ao2_mv,
           (unsigned int)expected_code_ch2);
    state = AO_TEST_WRITE_CH1;
    return true;
}

static void complete_operation(uint32_t now_ms)
{
    switch (state) {
    case AO_TEST_READ_INITIAL:
        printf("[AO] MCP4728 initial readback ACK; device present at 0x%02X\r\n",
               MCP4728_ADDRESS);
        print_channel(0U, input_code(0U));
        print_channel(1U, input_code(1U));
        step_index = 0U;
        if (!begin_step()) schedule_retry(now_ms, "REGISTER_PATH");
        break;
    case AO_TEST_WRITE_CH1:
        state = AO_TEST_WRITE_CH2;
        break;
    case AO_TEST_WRITE_CH2:
        state = AO_TEST_READ_VERIFY;
        break;
    case AO_TEST_READ_VERIFY:
        print_channel(0U, expected_code_ch1);
        print_channel(1U, expected_code_ch2);
        if (input_code(0U) != expected_code_ch1 ||
            input_code(1U) != expected_code_ch2) {
            schedule_retry(now_ms, "REGISTER_READBACK_MISMATCH");
            return;
        }
        if (!verify_applied_registers()) {
            schedule_retry(now_ms, "AO_APPLIED_PATH");
            return;
        }
        printf("[AO] REGISTER PASS. Measure AO_V_CH1=%u mV and "
               "AO_V_CH2=%u mV to GND_FIELD (nominal).\r\n",
               (unsigned int)steps[step_index].ao1_mv,
               (unsigned int)steps[step_index].ao2_mv);
        completed_cycles++;
        deadline_ms = now_ms + AO_STEP_PERIOD_MS;
        state = AO_TEST_WAIT_STEP;
        break;
    default:
        schedule_retry(now_ms, "UNEXPECTED_COMPLETION");
        break;
    }
}

bool ao12_serial_test_init(void)
{
    operation_pending = false;
    completed_cycles = 0U;
    step_index = 0U;
    state = AO_TEST_WRITE_CH1;
    gateway_io_map_init();

    printf("===============================================================\r\n");
    printf("MCP4728 AO1/AO2 standalone serial diagnostic\r\n");
    printf("I2C address=0x%02X, SCL=P17.0, SDA=P17.1, step=%lu ms\r\n",
           MCP4728_ADDRESS, (unsigned long)AO_STEP_PERIOD_MS);
    printf("Expected path: VOUTA/B 0..5 V -> LM2904 gain 2 -> AO 0..10 V\r\n");
    printf("CODESYS, W5500, Modbus, RS-485 and other I2C devices are disabled\r\n");
    printf("===============================================================\r\n");

    if (!gateway_i2c_bus_init()) {
        printf("[AO] SCB I2C initialization failed\r\n");
        return false;
    }
    /* Start with a write after a clean bus reset.  Readback follows the two
     * writes, which also checks that a completed read is not immediately
     * followed by another transfer in the same scheduler pass. */
    if (!begin_step()) return false;
    return true;
}

void ao12_serial_test_poll(uint32_t now_ms)
{
    gateway_i2c_result_t result;

    gateway_i2c_bus_tick(now_ms);
    if (operation_pending) {
        result = gateway_i2c_bus_take_result();
        if (result == GATEWAY_I2C_RESULT_NONE) return;
        operation_pending = false;
        if (result != GATEWAY_I2C_RESULT_SUCCESS) {
            schedule_retry(now_ms, result_name(result));
            return;
        }
        complete_operation(now_ms);
        /* Give SCB5 one scheduler boundary after completion before the next
         * START.  This is the same guard used by the production I2C service. */
        return;
    }

    if (operation_pending) return;

    switch (state) {
    case AO_TEST_READ_INITIAL:
        if (!start_readback(now_ms)) schedule_retry(now_ms, "START_INITIAL_READ");
        break;
    case AO_TEST_WRITE_CH1:
        if (!start_channel_write(0U, expected_code_ch1, now_ms))
            schedule_retry(now_ms, "START_CH1_WRITE");
        break;
    case AO_TEST_WRITE_CH2:
        if (!start_channel_write(1U, expected_code_ch2, now_ms))
            schedule_retry(now_ms, "START_CH2_WRITE");
        break;
    case AO_TEST_READ_VERIFY:
        if (!start_readback(now_ms)) schedule_retry(now_ms, "START_VERIFY_READ");
        break;
    case AO_TEST_WAIT_STEP:
        if (time_reached(now_ms, deadline_ms)) {
            step_index++;
            if (step_index >= (uint8_t)(sizeof(steps) / sizeof(steps[0]))) {
                step_index = 0U;
                printf("[AO] completed sweep=%lu\r\n",
                       (unsigned long)(completed_cycles /
                           (sizeof(steps) / sizeof(steps[0]))));
            }
            if (!begin_step()) schedule_retry(now_ms, "REGISTER_PATH");
        }
        break;
    case AO_TEST_RETRY:
        if (time_reached(now_ms, deadline_ms) && !begin_step())
            schedule_retry(now_ms, "REGISTER_PATH");
        break;
    }
}
