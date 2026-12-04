/* Pure INA226 register and scaling codec. */
#ifndef INA226_H
#define INA226_H
#include <stdbool.h>
#include <stdint.h>

#define INA226_REG_CONFIG       (0x00U)
#define INA226_REG_SHUNT_VOLTAGE (0x01U)
#define INA226_REG_BUS_VOLTAGE  (0x02U)
#define INA226_REG_POWER        (0x03U)
#define INA226_REG_CURRENT      (0x04U)
#define INA226_REG_CALIBRATION  (0x05U)
#define INA226_REG_MASK_ENABLE  (0x06U)
#define INA226_REG_MANUFACTURER (0xFEU)
#define INA226_REG_DIE_ID       (0xFFU)
#define INA226_MANUFACTURER_ID  (0x5449U)
#define INA226_DIE_ID_REV0      (0x2260U)
#define INA226_DIE_ID_REV1      (0x2261U)
#define INA226_CONFIG_4AVG_1MS1_CONTINUOUS (0x4327U)
/* AVG=1, VBUSCT=VSHCT=8.244 ms, continuous shunt + bus conversion. */
#define INA226_CONFIG_AVG1_8MS244_CONTINUOUS (0x41FFU)
#define INA226_MASK_CONVERSION_READY (0x0008U)
#define INA226_MASK_MATH_OVERFLOW    (0x0004U)

bool ina226_compute_calibration(uint32_t shunt_uohm, uint32_t max_current_ma,
                                uint16_t *calibration, uint32_t *current_lsb_uA);
void ina226_encode_write(uint8_t reg, uint16_t value, uint8_t out[3]);
uint16_t ina226_decode_u16(const uint8_t raw[2]);
bool ina226_die_id_valid(uint16_t die_id);
int32_t ina226_decode_current_ma_x1000(const uint8_t raw[2], uint32_t current_lsb_uA);
uint16_t ina226_decode_bus_mv(const uint8_t raw[2]);
uint32_t ina226_decode_power_mw_x1000(const uint8_t raw[2], uint32_t current_lsb_uA);
#endif
