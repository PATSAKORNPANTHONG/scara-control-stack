/* ADS1015 single-shot codec: +/-6.144 V FSR, 1600 SPS, comparator disabled. */
#include "ads1015.h"

#define MUX_SINGLE_ENDED_BASE (0x4000U)
#define PGA_FS_6V144          (0x0000U)
#define MODE_SINGLE_SHOT      (0x0100U)
#define DATA_RATE_1600SPS     (0x0080U)
#define COMPARATOR_DISABLED   (0x0003U)
#define OS_START_OR_READY     (0x8000U)

bool ads1015_encode_single_shot(uint8_t channel, uint8_t out[3])
{
    uint16_t config;
    if (channel > 3U || !out) return false;
    config = (uint16_t)(OS_START_OR_READY | MUX_SINGLE_ENDED_BASE |
                        ((uint16_t)channel << 12U) | PGA_FS_6V144 |
                        MODE_SINGLE_SHOT | DATA_RATE_1600SPS |
                        COMPARATOR_DISABLED);
    out[0] = ADS1015_REG_CONFIG;
    out[1] = (uint8_t)(config >> 8U);
    out[2] = (uint8_t)config;
    return true;
}

bool ads1015_conversion_ready(const uint8_t config[2])
{
    return config && (config[0] & 0x80U) != 0U;
}

int16_t ads1015_decode_conversion(const uint8_t raw[2])
{
    int16_t code = (int16_t)((((uint16_t)raw[0] << 8U) | raw[1]) >> 4U);
    if ((code & 0x0800) != 0) code |= (int16_t)0xF000;
    return code;
}
