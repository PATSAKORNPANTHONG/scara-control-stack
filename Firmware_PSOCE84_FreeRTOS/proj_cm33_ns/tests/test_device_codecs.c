/* Host-only tests for datasheet-defined I2C register encoding/decoding. */
#ifdef DEVICE_CODEC_TEST
#include <assert.h>
#include <stdint.h>
#include "ads1015.h"
#include "ina226.h"
#include "mcp23017.h"
#include "mcp4728.h"

static void test_mcp23017(void)
{
    uint8_t data[3];
    const uint8_t raw[2] = {0xFEU, 0xFFU};
    mcp23017_encode_pair(MCP23017_REG_OLATA, 0x1234U, data);
    assert(data[0] == MCP23017_REG_OLATA && data[1] == 0x34U && data[2] == 0x12U);
    assert(mcp23017_decode_inputs(raw, 0xFFFFU) == 0x0001U);
}

static void test_ads1015(void)
{
    uint8_t data[3];
    const uint8_t positive[2] = {0x7FU, 0xF0U};
    const uint8_t negative[2] = {0x80U, 0x00U};
    assert(ads1015_encode_single_shot(0U, data));
    assert(data[0] == ADS1015_REG_CONFIG && data[1] == 0xC1U && data[2] == 0x83U);
    assert(ads1015_conversion_ready(&data[1]));
    assert(ads1015_decode_conversion(positive) == 2047);
    assert(ads1015_decode_conversion(negative) == -2048);
    assert(!ads1015_encode_single_shot(4U, data));
}

static void test_mcp4728(void)
{
    uint8_t data[3];
    uint8_t readback[MCP4728_READBACK_LENGTH] = {0};
    assert(mcp4728_encode_channel(3U, 0x0ABCU, data));
    assert(data[0] == 0x46U && data[1] == 0x0AU && data[2] == 0xBCU);
    assert(mcp4728_encode_eeprom_channel(2U, 0U, data));
    assert(data[0] == 0x5CU && data[1] == 0U && data[2] == 0U);
    assert(mcp4728_eeprom_channel_is_safe(readback, sizeof(readback), 2U));
    readback[2U * 6U + 5U] = 1U;
    assert(!mcp4728_eeprom_channel_is_safe(readback, sizeof(readback), 2U));
    assert(!mcp4728_encode_channel(4U, 0U, data));

    /* Equation 4-2: VOUT=VDD*code/4096.  The 0..10 V field command therefore
     * maps exact quarter-scale points to binary quarter-scale DAC codes. */
    assert(mcp4728_voltage_mv_to_code(0U) == 0U);
    assert(mcp4728_voltage_mv_to_code(2500U) == 1024U);
    assert(mcp4728_voltage_mv_to_code(5000U) == 2048U);
    assert(mcp4728_voltage_mv_to_code(7500U) == 3072U);
    assert(mcp4728_voltage_mv_to_code(10000U) == 4095U);
    assert(mcp4728_voltage_mv_to_code(12000U) == 4095U);

    assert(mcp4728_current_ua_to_code(0U) == 0U);
    assert(mcp4728_current_ua_to_code(4000U) == 0U);
    assert(mcp4728_current_ua_to_code(12000U) == 2048U);
    assert(mcp4728_current_ua_to_code(20000U) == 4095U);
    assert(mcp4728_current_ua_to_code(25000U) == 4095U);
}

static void test_ina226(void)
{
    uint16_t calibration;
    uint32_t lsb;
    uint8_t data[3];
    const uint8_t current[2] = {0x00U, 0x64U};
    const uint8_t negative_current[2] = {0xFFU, 0x9CU};
    const uint8_t bus[2] = {0x1FU, 0x40U}; /* 8000 counts = 10,000 mV */
    const uint8_t power[2] = {0x00U, 0x0AU};
    assert(ina226_compute_calibration(10000U, 5000U, &calibration, &lsb));
    assert(calibration == 3346U && lsb == 153U);
    ina226_encode_write(INA226_REG_CALIBRATION, calibration, data);
    assert(data[0] == INA226_REG_CALIBRATION && data[1] == 0x0DU && data[2] == 0x12U);
    assert(ina226_decode_current_ma_x1000(current, lsb) == 15300U);
    assert(ina226_decode_current_ma_x1000(negative_current, lsb) == -15300);
    assert(ina226_decode_bus_mv(bus) == 10000U);
    assert(ina226_decode_power_mw_x1000(power, lsb) == 38250U);
    assert(ina226_die_id_valid(INA226_DIE_ID_REV0));
    assert(ina226_die_id_valid(INA226_DIE_ID_REV1));
    assert(!ina226_die_id_valid(0x2262U));
}

int main(void)
{
    test_mcp23017();
    test_ads1015();
    test_mcp4728();
    test_ina226();
    return 0;
}
#endif
