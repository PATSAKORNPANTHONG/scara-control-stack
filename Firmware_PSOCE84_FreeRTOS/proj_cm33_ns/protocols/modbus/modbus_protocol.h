/* Shared Modbus wire-format constants; no hardware dependencies. */
#ifndef MODBUS_PROTOCOL_H
#define MODBUS_PROTOCOL_H
#include <stdint.h>

/* Modbus Application Protocol V1.1b3 and TCP Messaging Guide V1.0b. */
#define MODBUS_PDU_MAX_LENGTH          (253U)
#define MODBUS_TCP_MBAP_LENGTH         (7U)
#define MODBUS_TCP_ADU_MAX_LENGTH      (260U)
#define MODBUS_RTU_ADU_MAX_LENGTH      (256U)
#define MODBUS_TCP_PROTOCOL_ID         (0U)
#define MODBUS_RTU_BROADCAST_UNIT_ID   (0U)

#define MODBUS_FC_READ_COILS                 (0x01U)
#define MODBUS_FC_READ_DISCRETE_INPUTS       (0x02U)
#define MODBUS_FC_READ_HOLDING_REGISTERS     (0x03U)
#define MODBUS_FC_READ_INPUT_REGISTERS       (0x04U)
#define MODBUS_FC_WRITE_SINGLE_COIL          (0x05U)
#define MODBUS_FC_WRITE_SINGLE_REGISTER      (0x06U)
#define MODBUS_FC_WRITE_MULTIPLE_COILS       (0x0FU)
#define MODBUS_FC_WRITE_MULTIPLE_REGISTERS   (0x10U)

#define MODBUS_EX_ILLEGAL_FUNCTION           (0x01U)
#define MODBUS_EX_ILLEGAL_DATA_ADDRESS       (0x02U)
#define MODBUS_EX_ILLEGAL_DATA_VALUE         (0x03U)
#define MODBUS_EX_SERVER_DEVICE_BUSY         (0x06U)
#define MODBUS_EX_GATEWAY_PATH_UNAVAILABLE   (0x0AU)
#define MODBUS_EX_GATEWAY_TARGET_NO_RESPONSE (0x0BU)

static inline uint16_t modbus_get_be16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8U) | p[1]);
}

static inline void modbus_put_be16(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)(value >> 8U);
    p[1] = (uint8_t)value;
}
#endif
