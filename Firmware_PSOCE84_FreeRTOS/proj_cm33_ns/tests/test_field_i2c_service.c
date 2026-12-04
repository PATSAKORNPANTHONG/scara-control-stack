/* Hardware-free regression tests for the restored field-I2C profile. */
#ifdef FIELD_I2C_SERVICE_TEST
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "ads1015.h"
#include "field_i2c_service.h"
#include "gateway_i2c_bus.h"
#include "gateway_io_map.h"
#include "ina226.h"
#include "io_cache.h"
#include "mcp4728.h"

#define TEST_DI_ADDRESS         (0x20U)
#define TEST_FORBIDDEN_DO_ADDR  (0x21U)
#define TEST_ADS_ADDRESS        (0x48U)
#define TEST_DAC_ADDRESS        (0x60U)
#define TEST_INA_J1_ADDRESS     (0x40U)
#define TEST_INA_J2_ADDRESS     (0x44U)
#define TEST_INA_J3_ADDRESS     (0x41U)
#define TEST_MAX_TRANSACTIONS   (4096U)
#define TEST_MAX_SAMPLES        (128U)
#define READY_DI                (1U << 0U)
#define READY_AI                (1U << 6U)
#define READY_AO                (1U << 2U)
#define READY_INA_J1            (1U << 3U)
#define READY_INA_J2            (1U << 4U)
#define READY_INA_J3            (1U << 5U)
#define READY_ALL               (READY_DI | READY_AI | READY_AO | \
                                 READY_INA_J1 | READY_INA_J2 | READY_INA_J3)

static bool transfer_pending;
static bool transfer_will_fail;
static bool fail_next_ina_j3_mask;
static bool fail_next_ina_j3_bus;
static bool fail_next_dac_channel2;
static bool fail_next_ina_j1_current;
static bool fail_j1_manufacturer_recovery;
static bool fail_j3_manufacturer_recovery;
static bool ads_negative_conversion;
static uint8_t pending_address;
static uint8_t pending_register;
static uint8_t pending_dac_channel;
static uint16_t pending_dac_code;
static bool pending_dac_eeprom;
static bool pending_dac_volatile;
static uint8_t transaction_addresses[TEST_MAX_TRANSACTIONS];
static uint8_t transaction_registers[TEST_MAX_TRANSACTIONS];
static uint32_t transaction_ms[TEST_MAX_TRANSACTIONS];
static uint32_t transaction_count;
static uint32_t di_read_count;
static uint32_t di_read_ms[TEST_MAX_SAMPLES];
static uint32_t ina_current_read_count[3];
static uint32_t ina_current_read_ms[3][TEST_MAX_SAMPLES];
static uint32_t ina_mask_read_count[3];
static bool ina_current_mask_expected[3];
static uint16_t ina_mask_values[3][TEST_MAX_SAMPLES];
static uint32_t ina_config_write_count[3];
static uint16_t ina_config_values[3];
static uint32_t ina_config_write_ms[3];
static uint32_t ina_manufacturer_read_count[3];
static uint32_t ina_j3_bus_read_count;
static uint32_t ina_j3_bus_failures;
static uint32_t ads_write_count;
static uint32_t ads_config_read_count;
static uint32_t ads_conversion_read_count;
static uint32_t dac_zero_write_count;
static uint32_t dac_nonzero_write_count;
static uint32_t dac_failed_write_count;
static uint32_t dac_write_count_by_channel[4];
static uint16_t last_dac_code[4];
static uint8_t dac_eeprom_unsafe_mask;
static uint32_t dac_readback_count;
static uint32_t dac_eeprom_write_count[4];
static uint32_t dac_eeprom_write_ms[4];
static uint32_t dac_volatile_zero_ms[4];
static uint32_t dac_nonzero_attempt_count;

static uint8_t ina_address(uint8_t channel)
{
    static const uint8_t addresses[3] = {
        TEST_INA_J1_ADDRESS, TEST_INA_J2_ADDRESS, TEST_INA_J3_ADDRESS
    };
    assert(channel < 3U);
    return addresses[channel];
}

static int8_t ina_channel_for_address(uint8_t address)
{
    for (uint8_t channel = 0U; channel < 3U; ++channel)
        if (ina_address(channel) == address) return (int8_t)channel;
    return -1;
}

static void record_transaction(uint8_t address, uint8_t reg, uint32_t now_ms)
{
    assert(transaction_count < TEST_MAX_TRANSACTIONS);
    transaction_addresses[transaction_count] = address;
    transaction_registers[transaction_count] = reg;
    transaction_ms[transaction_count] = now_ms;
    transaction_count++;
    pending_address = address;
    pending_register = reg;
}

bool gateway_i2c_bus_start_write(uint8_t address, const uint8_t *data,
                                 size_t length, uint32_t now_ms)
{
    int8_t ina_channel;
    if (transfer_pending) return false;
    record_transaction(address, length > 0U ? data[0] : 0U, now_ms);
    transfer_will_fail = false;
    pending_dac_eeprom = false;
    pending_dac_volatile = false;

    ina_channel = ina_channel_for_address(address);
    if (ina_channel >= 0 && length == 3U && data[0] == INA226_REG_CONFIG) {
        ina_config_write_count[(uint8_t)ina_channel]++;
        ina_config_values[(uint8_t)ina_channel] =
            (uint16_t)(((uint16_t)data[1] << 8U) | data[2]);
        if (ina_config_write_count[(uint8_t)ina_channel] == 1U)
            ina_config_write_ms[(uint8_t)ina_channel] = now_ms;
    }

    if (address == TEST_ADS_ADDRESS && length == 3U &&
        data[0] == ADS1015_REG_CONFIG)
        ads_write_count++;

    if (address == TEST_DAC_ADDRESS && length == 3U &&
        (data[0] & 0xF9U) == 0x58U) {
        const uint8_t channel = (uint8_t)((data[0] >> 1U) & 0x03U);
        pending_dac_eeprom = true;
        pending_dac_channel = channel;
        dac_eeprom_write_count[channel]++;
        dac_eeprom_write_ms[channel] = now_ms;
    } else if (address == TEST_DAC_ADDRESS && length == 3U &&
        (data[0] & 0xF9U) == 0x40U) {
        const uint8_t channel = (uint8_t)((data[0] >> 1U) & 0x03U);
        const uint16_t code = (uint16_t)(((uint16_t)(data[1] & 0x0FU) << 8U) |
                                         data[2]);
        pending_dac_channel = channel;
        pending_dac_code = code;
        pending_dac_volatile = true;
        dac_write_count_by_channel[channel]++;
        if (code == 0U) dac_volatile_zero_ms[channel] = now_ms;
        else dac_nonzero_attempt_count++;
        if (channel == 2U && fail_next_dac_channel2) {
            fail_next_dac_channel2 = false;
            transfer_will_fail = true;
        }
    }

    transfer_pending = true;
    return true;
}

bool gateway_i2c_bus_start_read(uint8_t address, uint8_t *data,
                                size_t length, uint32_t now_ms)
{
    if (transfer_pending) return false;
    record_transaction(address, 0xFFU, now_ms);
    transfer_will_fail = false;
    pending_dac_eeprom = false;
    pending_dac_volatile = false;
    if (address == TEST_DAC_ADDRESS && length >= MCP4728_READBACK_LENGTH) {
        memset(data, 0, length);
        for (uint8_t channel = 0U; channel < 4U; ++channel)
            if ((dac_eeprom_unsafe_mask & (uint8_t)(1U << channel)) != 0U)
                data[(size_t)channel * 6U + 5U] = 1U;
        dac_readback_count++;
    }
    transfer_pending = true;
    return true;
}

bool gateway_i2c_bus_start_read_register(uint8_t address, uint8_t reg,
                                         uint8_t *data, size_t length,
                                         uint32_t now_ms)
{
    int8_t ina_channel;
    if (transfer_pending || length < 2U) return false;
    record_transaction(address, reg, now_ms);
    transfer_will_fail = false;
    memset(data, 0, length);

    if (address == TEST_DI_ADDRESS && reg == 0x12U) {
        if (di_read_count < TEST_MAX_SAMPLES)
            di_read_ms[di_read_count] = now_ms;
        di_read_count++;
        data[0] = 0x5AU;
        data[1] = 0xA5U;
    } else if (address == TEST_ADS_ADDRESS &&
               reg == ADS1015_REG_CONFIG) {
        ads_config_read_count++;
        data[0] = 0x80U; /* OS=1: conversion is complete. */
    } else if (address == TEST_ADS_ADDRESS &&
               reg == ADS1015_REG_CONVERSION) {
        ads_conversion_read_count++;
        if (ads_negative_conversion) {
            data[0] = 0xF0U;
            data[1] = 0x00U;
        } else {
            data[0] = 0x12U;
            data[1] = 0x30U; /* signed 12-bit code 0x123 */
        }
    } else if ((ina_channel = ina_channel_for_address(address)) >= 0) {
        const uint8_t channel = (uint8_t)ina_channel;
        if (reg == INA226_REG_MANUFACTURER) {
            ina_manufacturer_read_count[channel]++;
            data[0] = (uint8_t)(INA226_MANUFACTURER_ID >> 8U);
            data[1] = (uint8_t)INA226_MANUFACTURER_ID;
            if (channel == 2U && fail_j3_manufacturer_recovery &&
                ina_config_write_count[channel] != 0U)
                transfer_will_fail = true;
            if (channel == 0U && fail_j1_manufacturer_recovery &&
                ina_config_write_count[channel] != 0U)
                transfer_will_fail = true;
        } else if (reg == INA226_REG_DIE_ID) {
            data[0] = (uint8_t)(INA226_DIE_ID_REV0 >> 8U);
            data[1] = (uint8_t)INA226_DIE_ID_REV0;
        } else if (reg == INA226_REG_CURRENT) {
            const uint32_t sample = ina_current_read_count[channel];
            if (sample < TEST_MAX_SAMPLES)
                ina_current_read_ms[channel][sample] = now_ms;
            ina_current_read_count[channel]++;
            ina_current_mask_expected[channel] = true;
            data[1] = 0x02U;
            if (channel == 0U && fail_next_ina_j1_current) {
                fail_next_ina_j1_current = false;
                transfer_will_fail = true;
            }
        } else if (reg == INA226_REG_MASK_ENABLE) {
            const uint32_t sample = ina_mask_read_count[channel];
            const uint16_t mask = sample < TEST_MAX_SAMPLES ?
                                  ina_mask_values[channel][sample] : 0U;
            data[0] = (uint8_t)(mask >> 8U);
            data[1] = (uint8_t)mask;
            ina_mask_read_count[channel]++;
            if (ina_current_mask_expected[channel] &&
                channel == 2U && fail_next_ina_j3_mask) {
                fail_next_ina_j3_mask = false;
                transfer_will_fail = true;
            }
            ina_current_mask_expected[channel] = false;
        } else if (reg == INA226_REG_BUS_VOLTAGE) {
            data[0] = 0x01U;
            if (channel == 2U && fail_next_ina_j3_bus) {
                fail_next_ina_j3_bus = false;
                transfer_will_fail = true;
                ina_j3_bus_failures++;
            }
            if (channel == 2U) ina_j3_bus_read_count++;
        } else if (reg == INA226_REG_POWER) {
            data[1] = 0x01U;
        }
    }

    transfer_pending = true;
    return true;
}

void gateway_i2c_bus_tick(uint32_t now_ms) { (void)now_ms; }

gateway_i2c_result_t gateway_i2c_bus_take_result(void)
{
    if (!transfer_pending) return GATEWAY_I2C_RESULT_NONE;
    transfer_pending = false;
    if (transfer_will_fail) {
        transfer_will_fail = false;
        if (pending_address == TEST_DAC_ADDRESS) dac_failed_write_count++;
        return GATEWAY_I2C_RESULT_ERROR;
    }
    if (pending_address == TEST_DAC_ADDRESS && pending_dac_eeprom) {
        dac_eeprom_unsafe_mask &=
            (uint8_t)~(1U << pending_dac_channel);
    } else if (pending_address == TEST_DAC_ADDRESS && pending_dac_volatile) {
        last_dac_code[pending_dac_channel] = pending_dac_code;
        if (pending_dac_code == 0U) dac_zero_write_count++;
        else dac_nonzero_write_count++;
    }
    return GATEWAY_I2C_RESULT_SUCCESS;
}

static void tick_once(uint32_t now_ms)
{
    gateway_io_map_advance_time(1U, 0U);
    field_i2c_service_tick(now_ms);
}

static void reset_fixture(void)
{
    transfer_pending = false;
    transfer_will_fail = false;
    fail_next_ina_j3_mask = false;
    fail_next_ina_j3_bus = false;
    fail_next_dac_channel2 = false;
    fail_next_ina_j1_current = false;
    fail_j1_manufacturer_recovery = false;
    fail_j3_manufacturer_recovery = false;
    ads_negative_conversion = false;
    pending_address = 0U;
    pending_register = 0U;
    pending_dac_channel = 0U;
    pending_dac_code = 0U;
    pending_dac_eeprom = false;
    pending_dac_volatile = false;
    transaction_count = 0U;
    memset(transaction_addresses, 0, sizeof(transaction_addresses));
    memset(transaction_registers, 0, sizeof(transaction_registers));
    memset(transaction_ms, 0, sizeof(transaction_ms));
    di_read_count = 0U;
    memset(di_read_ms, 0, sizeof(di_read_ms));
    memset(ina_current_read_count, 0, sizeof(ina_current_read_count));
    memset(ina_current_read_ms, 0, sizeof(ina_current_read_ms));
    memset(ina_mask_read_count, 0, sizeof(ina_mask_read_count));
    memset(ina_current_mask_expected, 0,
           sizeof(ina_current_mask_expected));
    memset(ina_mask_values, 0, sizeof(ina_mask_values));
    memset(ina_config_write_count, 0, sizeof(ina_config_write_count));
    memset(ina_config_values, 0, sizeof(ina_config_values));
    memset(ina_config_write_ms, 0, sizeof(ina_config_write_ms));
    memset(ina_manufacturer_read_count, 0,
           sizeof(ina_manufacturer_read_count));
    ina_j3_bus_read_count = 0U;
    ina_j3_bus_failures = 0U;
    ads_write_count = 0U;
    ads_config_read_count = 0U;
    ads_conversion_read_count = 0U;
    dac_zero_write_count = 0U;
    dac_nonzero_write_count = 0U;
    dac_failed_write_count = 0U;
    dac_eeprom_unsafe_mask = 0U;
    dac_readback_count = 0U;
    memset(dac_eeprom_write_count, 0, sizeof(dac_eeprom_write_count));
    memset(dac_eeprom_write_ms, 0, sizeof(dac_eeprom_write_ms));
    memset(dac_volatile_zero_ms, 0, sizeof(dac_volatile_zero_ms));
    dac_nonzero_attempt_count = 0U;
    memset(dac_write_count_by_channel, 0, sizeof(dac_write_count_by_channel));
    memset(last_dac_code, 0, sizeof(last_dac_code));
    gateway_io_map_init();
    gateway_io_map_set_di_boot_identity(0x0123456789ABCDEFULL, true);
    io_cache_init();
    field_i2c_service_init();
}

static void run_until_ready(uint32_t *now_ms)
{
    const uint32_t deadline_ms = *now_ms + 1000U;
    while (*now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_ALL) != READY_ALL) {
        tick_once(*now_ms);
        ++*now_ms;
    }
    assert((field_i2c_service_ready_mask() & READY_ALL) == READY_ALL);
    assert((field_i2c_service_ready_mask() & (1U << 1U)) == 0U);
}

static void run_for(uint32_t *now_ms, uint32_t duration_ms)
{
    const uint32_t deadline_ms = *now_ms + duration_ms;
    while (*now_ms < deadline_ms) {
        tick_once(*now_ms);
        ++*now_ms;
    }
}

static void assert_no_mcp23017_do_access(void)
{
    for (uint32_t i = 0U; i < transaction_count; ++i)
        assert(transaction_addresses[i] != TEST_FORBIDDEN_DO_ADDR);
}

static void test_restored_devices_and_timing(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint32_t now_ms = 0U;

    reset_fixture();
    run_until_ready(&now_ms);
    assert(ina_config_write_count[0U] == 1U);
    assert(ina_config_write_count[1U] == 1U);
    assert(ina_config_write_count[2U] == 1U);
    assert(ina_config_values[0U] == INA226_CONFIG_4AVG_1MS1_CONTINUOUS);
    assert(ina_config_values[1U] == INA226_CONFIG_4AVG_1MS1_CONTINUOUS);
    assert(ina_config_values[2U] == INA226_CONFIG_AVG1_8MS244_CONTINUOUS);
    assert(dac_readback_count == 1U);
    assert(dac_eeprom_write_count[0U] == 0U);
    assert(dac_eeprom_write_count[1U] == 0U);
    assert(dac_eeprom_write_count[2U] == 0U);
    assert(dac_eeprom_write_count[3U] == 0U);
    for (uint8_t channel = 0U; channel < 4U; ++channel)
        assert(last_dac_code[channel] == 0U);

    run_for(&now_ms, 300U);
    assert(di_read_count >= 25U);
    assert(ads_write_count >= 4U);
    assert(ads_conversion_read_count >= 4U);
    assert(ina_current_read_count[0U] >= 2U);
    assert(ina_current_read_count[1U] >= 2U);
    assert(ina_current_read_count[2U] >= 10U);
    assert(ina_mask_read_count[2U] >= ina_current_read_count[2U]);
    assert(ina_j3_bus_read_count > 0U);

    for (uint32_t i = 1U; i < di_read_count && i < TEST_MAX_SAMPLES; ++i) {
        const uint32_t gap = di_read_ms[i] - di_read_ms[i - 1U];
        assert(gap >= 10U && gap <= 11U);
    }
    for (uint32_t i = 1U; i < ina_current_read_count[2U] &&
                            i < TEST_MAX_SAMPLES; ++i) {
        const uint32_t gap = ina_current_read_ms[2U][i] -
                             ina_current_read_ms[2U][i - 1U];
        assert(gap >= 20U && gap <= 22U);
    }
    assert(ina_current_read_ms[2U][0U] - ina_config_write_ms[2U] >= 20U);
    assert(ina_current_read_ms[0U][0U] - ina_config_write_ms[0U] >= 9U);

    /* When DI and the J3 deadline coincide, dispatch DI before the current
     * read. A current/mask pair can then complete contiguously afterwards. */
    for (uint32_t i = 0U; i < transaction_count; ++i) {
        if (transaction_addresses[i] != TEST_INA_J3_ADDRESS ||
            transaction_registers[i] != INA226_REG_CURRENT)
            continue;
        for (uint32_t j = 0U; j < transaction_count; ++j)
            if (transaction_ms[j] == transaction_ms[i] &&
                transaction_addresses[j] == TEST_DI_ADDRESS &&
                transaction_registers[j] == 0x12U)
                assert(j < i);
    }

    assert_no_mcp23017_do_access();
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    for (uint8_t channel = 0U; channel < 4U; ++channel) {
        assert((input[64U + channel] & GATEWAY_STATUS_VALID) != 0U);
        assert(input[channel] == 0x123U);
    }
    for (uint8_t channel = 0U; channel < 4U; ++channel)
        assert((input[72U + channel] & GATEWAY_STATUS_VALID) != 0U);
    assert(input[53U] == 4000U);
    assert(input[55U] == 4000U);
    for (uint8_t channel = 0U; channel < 3U; ++channel)
        assert((input[68U + channel] & GATEWAY_STATUS_VALID) != 0U);
    assert((input[71U] & GATEWAY_STATUS_VALID) != 0U);
    assert((input[GATEWAY_DI_SOURCE_FLAGS_IR] &
            GATEWAY_DI_SOURCE_SAMPLE_VALID) != 0U);
    {
        const uint32_t sequence_before =
            ((uint32_t)input[GATEWAY_DI_SAMPLE_SEQUENCE_IR] << 16U) |
            input[GATEWAY_DI_SAMPLE_SEQUENCE_IR + 1U];
        run_for(&now_ms, 20U);
        assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                       input, GATEWAY_IO_INPUT_COUNT,
                                       &coils, &discrete_inputs));
        assert((((uint32_t)input[GATEWAY_DI_SAMPLE_SEQUENCE_IR] << 16U) |
                input[GATEWAY_DI_SAMPLE_SEQUENCE_IR + 1U]) != sequence_before);
    }
}

static void test_ao_initial_zero_precedes_commands_and_ack_waits_for_write(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint8_t response[8];
    size_t response_length = 0U;
    const uint8_t write_ao0[] = {0x06U, 0x00U, 0x00U, 0x13U, 0x88U};
    uint32_t now_ms = 0U;
    uint32_t deadline_ms;
    uint32_t write_count_before;

    reset_fixture();
    run_until_ready(&now_ms);
    io_cache_set_safe(0U);
    assert(dac_zero_write_count >= 4U);
    assert(dac_nonzero_write_count == 0U);
    assert(gateway_io_map_process(write_ao0, sizeof(write_ao0), response,
                                  sizeof(response), &response_length));
    assert(response_length == sizeof(write_ao0));
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(holding[0U] == 5000U);

    write_count_before = dac_nonzero_attempt_count;
    deadline_ms = now_ms + 100U;
    while (now_ms < deadline_ms &&
           dac_nonzero_attempt_count == write_count_before) {
        tick_once(now_ms);
        ++now_ms;
    }
    assert(dac_nonzero_attempt_count == write_count_before + 1U);
    assert(pending_dac_code == mcp4728_voltage_mv_to_code(5000U));
    assert(last_dac_code[0U] == 0U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[49U] == 0U); /* Applied engineering value is not set at START. */
    tick_once(now_ms++); /* Consume the successful bus result. */
    assert(last_dac_code[0U] == mcp4728_voltage_mv_to_code(5000U));
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[49U] == 5000U);
    assert((input[72U] & (GATEWAY_STATUS_VALID |
                          GATEWAY_STATUS_CALIBRATED)) ==
           (GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED));
    assert_no_mcp23017_do_access();
}

static void test_safe_ack_requires_all_confirmed_zero_writes(void)
{
    uint32_t now_ms = 0U;
    uint32_t deadline_ms;
    uint32_t zero_writes_before;

    reset_fixture();
    run_until_ready(&now_ms);
    fail_next_dac_channel2 = true;
    zero_writes_before = dac_zero_write_count;
    field_i2c_service_apply_safe();
    assert(!field_i2c_service_safe_applied());

    tick_once(now_ms++); /* Starts the first safe write, not an ACK. */
    assert(!field_i2c_service_safe_applied());
    deadline_ms = now_ms + 500U;
    while (now_ms < deadline_ms && !field_i2c_service_safe_applied())
        tick_once(now_ms++);

    assert(field_i2c_service_safe_applied());
    assert(dac_failed_write_count == 1U);
    assert(dac_zero_write_count >= zero_writes_before + 4U);
    for (uint8_t channel = 0U; channel < 4U; ++channel)
        assert(last_dac_code[channel] == 0U);
    assert_no_mcp23017_do_access();
}

static void test_ina_aux_error_enters_backoff(void)
{
    uint32_t now_ms = 0U;
    uint32_t failure_time_ms;
    uint32_t reads_at_failure;
    uint32_t deadline_ms;

    reset_fixture();
    run_until_ready(&now_ms);
    fail_next_ina_j3_bus = true;
    deadline_ms = now_ms + 500U;
    while (now_ms < deadline_ms &&
           (ina_j3_bus_failures == 0U ||
            (field_i2c_service_ready_mask() & READY_INA_J3) != 0U))
        tick_once(now_ms++);

    assert(ina_j3_bus_failures == 1U);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);
    failure_time_ms = now_ms;
    reads_at_failure = ina_j3_bus_read_count;
    deadline_ms = failure_time_ms + 999U;
    while (now_ms < deadline_ms) tick_once(now_ms++);
    assert(ina_j3_bus_read_count == reads_at_failure);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);
    assert_no_mcp23017_do_access();
}

static void test_unsafe_eeprom_channel_is_repaired_before_volatile_zero(void)
{
    uint32_t now_ms = 0U;

    reset_fixture();
    dac_eeprom_unsafe_mask = (uint8_t)(1U << 1U);
    run_until_ready(&now_ms);

    assert(dac_readback_count >= 2U);
    assert(dac_eeprom_write_count[1U] == 1U);
    assert(dac_eeprom_write_count[0U] == 0U);
    assert(dac_eeprom_write_count[2U] == 0U);
    assert(dac_eeprom_write_count[3U] == 0U);
    assert(dac_volatile_zero_ms[1U] >=
           dac_eeprom_write_ms[1U] + 50U);
    assert(di_read_count >= 5U);
    assert(ina_current_read_count[2U] > 0U);
    assert(dac_eeprom_unsafe_mask == 0U);
    assert_no_mcp23017_do_access();
}

static void test_j3_mask_failure_is_stale_until_reconfigured_conversion(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint32_t now_ms = 0U;
    uint32_t failure_time_ms;
    uint32_t current_reads_at_failure;
    uint32_t config_count_before;
    uint32_t deadline_ms;

    reset_fixture();
    run_until_ready(&now_ms);
    config_count_before = ina_config_write_count[2U];
    for (uint32_t i = ina_mask_read_count[2U] + 1U;
         i < TEST_MAX_SAMPLES; ++i)
        ina_mask_values[2U][i] = INA226_MASK_MATH_OVERFLOW;
    fail_next_ina_j3_mask = true;
    deadline_ms = now_ms + 200U;
    while (now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_INA_J3) != 0U)
        tick_once(now_ms++);

    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);
    assert(ina_current_read_count[2U] != 0U);
    failure_time_ms = now_ms;
    current_reads_at_failure = ina_current_read_count[2U];
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert((input[70U] & GATEWAY_STATUS_VALID) == 0U);
    assert((input[70U] & GATEWAY_STATUS_STALE) != 0U);
    assert(input[89U] == 65535U);

    deadline_ms = failure_time_ms + 999U;
    while (now_ms < deadline_ms) tick_once(now_ms++);
    assert(ina_current_read_count[2U] == current_reads_at_failure);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);

    deadline_ms = failure_time_ms + 1200U;
    while (now_ms < deadline_ms &&
           ((field_i2c_service_ready_mask() & READY_INA_J3) == 0U ||
            ina_config_write_count[2U] <= config_count_before))
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) != 0U);
    assert(ina_config_write_count[2U] == config_count_before + 1U);
    assert(ina_current_read_count[2U] == current_reads_at_failure);

    deadline_ms = failure_time_ms + 1300U;
    while (now_ms < deadline_ms) {
        tick_once(now_ms++);
        assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                       input, GATEWAY_IO_INPUT_COUNT,
                                       &coils, &discrete_inputs));
        if ((input[70U] & GATEWAY_STATUS_VALID) != 0U) break;
    }
    assert(ina_current_read_count[2U] == current_reads_at_failure + 1U);
    assert(ina_mask_read_count[2U] > current_reads_at_failure);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert((input[70U] & (GATEWAY_STATUS_VALID |
                          GATEWAY_STATUS_CALIBRATED |
                          GATEWAY_STATUS_OVERRANGE)) ==
           (GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED |
            GATEWAY_STATUS_OVERRANGE));
}

static void test_safe_latch_suppresses_calibration_until_released(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint32_t now_ms = 0U;
    uint32_t deadline_ms;

    reset_fixture();
    run_until_ready(&now_ms);
    gateway_io_map_set_calibration(4U, 1000000, 1000);
    field_i2c_service_apply_safe();
    assert(!field_i2c_service_safe_applied());
    deadline_ms = now_ms + 500U;
    while (now_ms < deadline_ms && !field_i2c_service_safe_applied())
        tick_once(now_ms++);
    assert(field_i2c_service_safe_applied());

    run_for(&now_ms, 200U);
    assert(dac_nonzero_write_count == 0U);
    assert(last_dac_code[0U] == 0U);

    io_cache_set_safe(0U);
    deadline_ms = now_ms + 100U;
    while (now_ms < deadline_ms && last_dac_code[0U] == 0U)
        tick_once(now_ms++);
    assert(last_dac_code[0U] == mcp4728_voltage_mv_to_code(1000U));
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert(input[49U] == 1000U);
}

static void test_negative_ai_sample_is_not_published_as_fresh_zero(void)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint32_t now_ms = 0U;

    reset_fixture();
    ads_negative_conversion = true;
    run_until_ready(&now_ms);
    run_for(&now_ms, 100U);
    assert(gateway_io_map_snapshot(holding, GATEWAY_IO_HOLDING_COUNT,
                                   input, GATEWAY_IO_INPUT_COUNT,
                                   &coils, &discrete_inputs));
    assert((input[64U] & GATEWAY_STATUS_VALID) == 0U);
    assert((input[64U] & GATEWAY_STATUS_STALE) != 0U);
    assert(input[83U] == 65535U);
}

static void test_round_robin_recovers_j1_while_j3_remains_absent(void)
{
    uint32_t now_ms = 0U;
    uint32_t deadline_ms;
    uint32_t j3_config_before;

    reset_fixture();
    run_until_ready(&now_ms);
    j3_config_before = ina_config_write_count[2U];
    fail_next_ina_j3_bus = true;
    deadline_ms = now_ms + 300U;
    while (now_ms < deadline_ms &&
           (ina_j3_bus_failures == 0U ||
            (field_i2c_service_ready_mask() & READY_INA_J3) != 0U))
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);

    fail_j3_manufacturer_recovery = true;
    fail_next_ina_j1_current = true;
    deadline_ms = now_ms + 300U;
    while (now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_INA_J1) != 0U)
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J1) == 0U);

    deadline_ms = now_ms + 3500U;
    while (now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_INA_J1) == 0U)
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J1) != 0U);
    assert(ina_config_write_count[0U] >= 2U);
    assert(ina_config_write_count[2U] == j3_config_before);
    assert((field_i2c_service_ready_mask() & READY_INA_J3) == 0U);
    assert_no_mcp23017_do_access();
}

static void test_safe_writes_suspend_and_resume_unrelated_boot_retry(void)
{
    uint32_t now_ms = 0U;
    uint32_t deadline_ms;

    reset_fixture();
    run_until_ready(&now_ms);
    fail_next_ina_j1_current = true;
    deadline_ms = now_ms + 300U;
    while (now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_INA_J1) != 0U)
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J1) == 0U);

    fail_j1_manufacturer_recovery = true;
    deadline_ms = now_ms + 1300U;
    while (now_ms < deadline_ms && ina_manufacturer_read_count[0U] < 2U)
        tick_once(now_ms++);
    assert(ina_manufacturer_read_count[0U] == 2U);
    tick_once(now_ms++); /* Consume the failed probe and enter retry wait. */

    field_i2c_service_apply_safe();
    assert(!field_i2c_service_safe_applied());
    deadline_ms = now_ms + 200U;
    while (now_ms < deadline_ms && !field_i2c_service_safe_applied())
        tick_once(now_ms++);
    assert(field_i2c_service_safe_applied());
    assert(ina_manufacturer_read_count[0U] == 2U);

    fail_j1_manufacturer_recovery = false;
    deadline_ms = now_ms + 100U;
    while (now_ms < deadline_ms &&
           (field_i2c_service_ready_mask() & READY_INA_J1) == 0U)
        tick_once(now_ms++);
    assert((field_i2c_service_ready_mask() & READY_INA_J1) != 0U);
    assert_no_mcp23017_do_access();
}

int main(void)
{
    test_restored_devices_and_timing();
    test_ao_initial_zero_precedes_commands_and_ack_waits_for_write();
    test_safe_ack_requires_all_confirmed_zero_writes();
    test_ina_aux_error_enters_backoff();
    test_unsafe_eeprom_channel_is_repaired_before_volatile_zero();
    test_j3_mask_failure_is_stale_until_reconfigured_conversion();
    test_safe_latch_suppresses_calibration_until_released();
    test_negative_ai_sample_is_not_published_as_fresh_zero();
    test_round_robin_recovers_j1_while_j3_remains_absent();
    test_safe_writes_suspend_and_resume_unrelated_boot_retry();
    return 0;
}
#endif
