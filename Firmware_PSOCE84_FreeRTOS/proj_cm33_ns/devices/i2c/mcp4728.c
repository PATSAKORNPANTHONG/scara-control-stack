/* MCP4728 volatile multi-write: channel select, Vref=VDD, gain=1. */
#include "mcp4728.h"

#define MCP4728_CODE_STEPS       (4096U)
#define MCP4728_CODE_MAX         (4095U)
#define AO_VOLTAGE_FULL_SCALE_MV (10000U)
#define AO_CURRENT_MIN_UA        (4000U)
#define AO_CURRENT_SPAN_UA       (16000U)

static uint16_t scale_to_dac_code(uint32_t value, uint32_t full_scale)
{
    uint32_t code;

    if (full_scale == 0U) return 0U;
    if (value >= full_scale) return MCP4728_CODE_MAX;

    /* Add half the denominator so integer division rounds to nearest LSB. */
    code = (value * MCP4728_CODE_STEPS + (full_scale / 2U)) / full_scale;
    return (uint16_t)(code > MCP4728_CODE_MAX ? MCP4728_CODE_MAX : code);
}

uint16_t mcp4728_voltage_mv_to_code(uint32_t voltage_mv)
{
    return scale_to_dac_code(voltage_mv, AO_VOLTAGE_FULL_SCALE_MV);
}

uint16_t mcp4728_current_ua_to_code(uint32_t current_ua)
{
    if (current_ua <= AO_CURRENT_MIN_UA) return 0U;
    return scale_to_dac_code(current_ua - AO_CURRENT_MIN_UA,
                             AO_CURRENT_SPAN_UA);
}

bool mcp4728_encode_channel(uint8_t channel, uint16_t value, uint8_t out[3])
{
    if (channel > 3U || value > MCP4728_CODE_MAX || !out) return false;
    out[0] = (uint8_t)(0x40U | (channel << 1U));
    out[1] = (uint8_t)((value >> 8U) & 0x0FU);
    out[2] = (uint8_t)value;
    return true;
}

bool mcp4728_encode_eeprom_channel(uint8_t channel, uint16_t value, uint8_t out[3])
{
    if (channel > 3U || value > MCP4728_CODE_MAX || !out) return false;
    /* C2:C0=010 and W1:W0=11 select Single Write. UDAC=0 updates
     * the output on the final ACK while the same value is stored in EEPROM. */
    out[0] = (uint8_t)(0x58U | (channel << 1U));
    out[1] = (uint8_t)((value >> 8U) & 0x0FU); /* VREF=VDD, normal, gain=1 */
    out[2] = (uint8_t)value;
    return true;
}

bool mcp4728_eeprom_channel_is_safe(const uint8_t *readback, size_t length,
                                    uint8_t channel)
{
    size_t eeprom_high;
    if (!readback || length < MCP4728_READBACK_LENGTH || channel > 3U) return false;
    /* A read returns six bytes per channel: three input-register bytes then
     * three EEPROM bytes. EEPROM data/configuration are bytes 4 and 5 within
     * each group. Safe means VREF=VDD, normal power, gain=1 and DAC code 0. */
    eeprom_high = (size_t)channel * 6U + 4U;
    return readback[eeprom_high] == 0U && readback[eeprom_high + 1U] == 0U;
}
