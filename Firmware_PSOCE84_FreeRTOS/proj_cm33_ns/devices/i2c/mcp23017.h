/* Pure MCP23017 register codec; bus sequencing belongs to field_i2c_service. */
#ifndef MCP23017_H
#define MCP23017_H
#include <stdint.h>

#define MCP23017_REG_IODIRA (0x00U)
#define MCP23017_REG_IOCON  (0x0AU)
#define MCP23017_REG_GPPUA  (0x0CU)
#define MCP23017_REG_GPIOA  (0x12U)
#define MCP23017_REG_OLATA  (0x14U)

void mcp23017_encode_pair(uint8_t reg, uint16_t value, uint8_t out[3]);
uint16_t mcp23017_decode_inputs(const uint8_t raw[2], uint16_t invert_mask);
#endif
