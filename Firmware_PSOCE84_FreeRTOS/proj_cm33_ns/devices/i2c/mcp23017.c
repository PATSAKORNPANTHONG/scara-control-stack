/* MCP23017 BANK=0 sequential A/B register encoding (Microchip datasheet). */
#include "mcp23017.h"

void mcp23017_encode_pair(uint8_t reg, uint16_t value, uint8_t out[3])
{
    out[0] = reg;
    out[1] = (uint8_t)value;
    out[2] = (uint8_t)(value >> 8U);
}

uint16_t mcp23017_decode_inputs(const uint8_t raw[2], uint16_t invert_mask)
{
    return ((uint16_t)raw[0] | ((uint16_t)raw[1] << 8U)) ^ invert_mask;
}
