/* Pure ADS1015 command/status codec. */
#ifndef ADS1015_H
#define ADS1015_H
#include <stdbool.h>
#include <stdint.h>

#define ADS1015_REG_CONVERSION (0x00U)
#define ADS1015_REG_CONFIG     (0x01U)
#define ADS1015_CONVERSION_WAIT_MS (1U)

bool ads1015_encode_single_shot(uint8_t channel, uint8_t out[3]);
bool ads1015_conversion_ready(const uint8_t config[2]);
int16_t ads1015_decode_conversion(const uint8_t raw[2]);
#endif
