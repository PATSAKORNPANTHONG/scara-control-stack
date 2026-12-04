/* INA226 equations and big-endian register encoding from the TI datasheet. */
#include "ina226.h"

bool ina226_compute_calibration(uint32_t shunt_uohm, uint32_t max_current_ma,
                                uint16_t *calibration, uint32_t *current_lsb_uA)
{
    uint64_t lsb;
    uint64_t denominator;
    uint32_t cal;
    if (!calibration || !current_lsb_uA || shunt_uohm == 0U || max_current_ma == 0U)
        return false;
    lsb = ((uint64_t)max_current_ma * 1000ULL + 32766ULL) / 32767ULL;
    denominator = lsb * (uint64_t)shunt_uohm;
    cal = (uint32_t)(5120000000ULL / denominator);
    if (cal == 0U) return false;
    if (cal > 0x7FFFU) cal = 0x7FFFU;
    *calibration = (uint16_t)cal;
    *current_lsb_uA = (uint32_t)lsb;
    return true;
}

void ina226_encode_write(uint8_t reg, uint16_t value, uint8_t out[3])
{
    out[0] = reg;
    out[1] = (uint8_t)(value >> 8U);
    out[2] = (uint8_t)value;
}

uint16_t ina226_decode_u16(const uint8_t raw[2])
{
    return (uint16_t)(((uint16_t)raw[0] << 8U) | raw[1]);
}

bool ina226_die_id_valid(uint16_t die_id)
{
    return die_id == INA226_DIE_ID_REV0 || die_id == INA226_DIE_ID_REV1;
}

int32_t ina226_decode_current_ma_x1000(const uint8_t raw[2], uint32_t current_lsb_uA)
{
    const int32_t code = (int16_t)ina226_decode_u16(raw);
    return code * (int32_t)current_lsb_uA;
}

uint16_t ina226_decode_bus_mv(const uint8_t raw[2])
{
    /* Bus-voltage LSB is 1.25 mV. Round to the nearest whole millivolt. */
    return (uint16_t)(((uint32_t)ina226_decode_u16(raw) * 5U + 2U) / 4U);
}

uint32_t ina226_decode_power_mw_x1000(const uint8_t raw[2], uint32_t current_lsb_uA)
{
    /* Power_LSB = 25 * Current_LSB. With Current_LSB in microamps the
     * numeric result is microwatts, identical to mW x 1000. */
    return (uint32_t)ina226_decode_u16(raw) * current_lsb_uA * 25U;
}
