/* Pure MCP4728 multi-write command codec. */
#ifndef MCP4728_H
#define MCP4728_H
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#define MCP4728_READBACK_LENGTH (24U)
bool mcp4728_encode_channel(uint8_t channel, uint16_t value, uint8_t out[3]);
/* Convert engineering commands to the 12-bit code used by Equation 4-2 of
 * the MCP4728 datasheet.  The ideal transfer function divides by 4096, not
 * 4095; round to the nearest code and saturate the unreachable 4096 code. */
uint16_t mcp4728_voltage_mv_to_code(uint32_t voltage_mv);
uint16_t mcp4728_current_ua_to_code(uint32_t current_ua);
/* Single-write command updates the selected input register and its EEPROM.
 * The caller must allow the datasheet maximum 50 ms EEPROM write time before
 * issuing another command. */
bool mcp4728_encode_eeprom_channel(uint8_t channel, uint16_t value, uint8_t out[3]);
bool mcp4728_eeprom_channel_is_safe(const uint8_t *readback, size_t length,
                                    uint8_t channel);
#endif
