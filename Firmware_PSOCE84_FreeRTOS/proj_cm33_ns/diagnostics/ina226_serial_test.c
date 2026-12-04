/*
 * Standalone INA226 CH1 diagnostic.
 *
 * This deliberately bypasses field_i2c_service, W5500 and Modbus so a failed
 * test can be attributed to the SCB I2C path, INA226 address/configuration or
 * board wiring. All transfers use the same interrupt-driven I2C transport as
 * the production gateway; no transaction waits inside the CPU.
 */
#include "ina226_serial_test.h"

#include <stdio.h>
#include "gateway_i2c_bus.h"
#include "ina226.h"

#define INA1_ADDRESS            (0x40U)
#define INA_SAMPLE_PERIOD_MS    (500U)
#define INA_FIRST_SAMPLE_WAIT_MS (20U)
#define INA_RETRY_MS            (1000U)
#define INA_SHUNT_UOHM          (10000U)
#define INA_MAX_CURRENT_MA      (5000U)

typedef enum {
    INA_TEST_READ_MANUFACTURER = 0,
    INA_TEST_READ_DIE,
    INA_TEST_WRITE_CONFIG,
    INA_TEST_WRITE_CALIBRATION,
    INA_TEST_READ_CONFIG,
    INA_TEST_READ_CALIBRATION,
    INA_TEST_WAIT_FIRST_SAMPLE,
    INA_TEST_READ_SHUNT,
    INA_TEST_READ_BUS,
    INA_TEST_READ_CURRENT,
    INA_TEST_READ_POWER,
    INA_TEST_READ_MASK,
    INA_TEST_WAIT_SAMPLE,
    INA_TEST_RETRY
} ina_test_state_t;

static ina_test_state_t state;
static bool operation_pending;
static uint8_t rx_data[2];
static uint8_t tx_data[3];
static uint16_t calibration;
static uint32_t current_lsb_uA;
static uint32_t deadline_ms;
static int16_t shunt_raw;
static uint16_t bus_mv;
static int32_t current_ma_x1000;
static uint32_t power_mw_x1000;
static uint32_t sample_count;

static bool time_reached(uint32_t now_ms, uint32_t deadline)
{
    return (int32_t)(now_ms - deadline) >= 0;
}

static const char *result_name(gateway_i2c_result_t result)
{
    switch (result) {
    case GATEWAY_I2C_RESULT_ERROR:   return "ERROR/NACK";
    case GATEWAY_I2C_RESULT_TIMEOUT: return "TIMEOUT";
    case GATEWAY_I2C_RESULT_SUCCESS: return "SUCCESS";
    default:                         return "NONE";
    }
}

static void schedule_retry(uint32_t now_ms, const char *reason)
{
    printf("[INA1] FAIL state=%u reason=%s; retry in %lu ms\r\n",
           (unsigned int)state, reason, (unsigned long)INA_RETRY_MS);
    operation_pending = false;
    deadline_ms = now_ms + INA_RETRY_MS;
    state = INA_TEST_RETRY;
}

static bool start_read(uint8_t reg, uint32_t now_ms)
{
    if (!gateway_i2c_bus_start_read_register(INA1_ADDRESS, reg, rx_data,
                                              sizeof(rx_data), now_ms))
        return false;
    operation_pending = true;
    return true;
}

static bool start_write(uint8_t reg, uint16_t value, uint32_t now_ms)
{
    ina226_encode_write(reg, value, tx_data);
    if (!gateway_i2c_bus_start_write(INA1_ADDRESS, tx_data, sizeof(tx_data),
                                     now_ms))
        return false;
    operation_pending = true;
    return true;
}

static void complete_operation(uint32_t now_ms)
{
    const uint16_t value = ina226_decode_u16(rx_data);

    switch (state) {
    case INA_TEST_READ_MANUFACTURER:
        printf("[INA1] Manufacturer ID=0x%04X expected=0x%04X\r\n",
               value, INA226_MANUFACTURER_ID);
        if (value != INA226_MANUFACTURER_ID) {
            schedule_retry(now_ms, "BAD_MANUFACTURER_ID");
            return;
        }
        state = INA_TEST_READ_DIE;
        break;
    case INA_TEST_READ_DIE:
        printf("[INA1] Die ID=0x%04X expected=0x2260 or 0x2261\r\n", value);
        if (!ina226_die_id_valid(value)) {
            schedule_retry(now_ms, "BAD_DIE_ID");
            return;
        }
        state = INA_TEST_WRITE_CONFIG;
        break;
    case INA_TEST_WRITE_CONFIG:
        state = INA_TEST_WRITE_CALIBRATION;
        break;
    case INA_TEST_WRITE_CALIBRATION:
        state = INA_TEST_READ_CONFIG;
        break;
    case INA_TEST_READ_CONFIG:
        printf("[INA1] Config readback=0x%04X expected=0x%04X\r\n",
               value, INA226_CONFIG_4AVG_1MS1_CONTINUOUS);
        if (value != INA226_CONFIG_4AVG_1MS1_CONTINUOUS) {
            schedule_retry(now_ms, "CONFIG_VERIFY");
            return;
        }
        state = INA_TEST_READ_CALIBRATION;
        break;
    case INA_TEST_READ_CALIBRATION:
        printf("[INA1] Calibration readback=0x%04X expected=0x%04X; "
               "Current_LSB=%lu uA/bit\r\n",
               value, calibration, (unsigned long)current_lsb_uA);
        if (value != calibration) {
            schedule_retry(now_ms, "CALIBRATION_VERIFY");
            return;
        }
        deadline_ms = now_ms + INA_FIRST_SAMPLE_WAIT_MS;
        state = INA_TEST_WAIT_FIRST_SAMPLE;
        break;
    case INA_TEST_READ_SHUNT:
        shunt_raw = (int16_t)value;
        state = INA_TEST_READ_BUS;
        break;
    case INA_TEST_READ_BUS:
        bus_mv = ina226_decode_bus_mv(rx_data);
        state = INA_TEST_READ_CURRENT;
        break;
    case INA_TEST_READ_CURRENT:
        current_ma_x1000 = ina226_decode_current_ma_x1000(rx_data,
                                                          current_lsb_uA);
        state = INA_TEST_READ_POWER;
        break;
    case INA_TEST_READ_POWER:
        power_mw_x1000 = ina226_decode_power_mw_x1000(rx_data,
                                                       current_lsb_uA);
        state = INA_TEST_READ_MASK;
        break;
    case INA_TEST_READ_MASK:
        sample_count++;
        /* Shunt-voltage LSB is 2.5 uV, so raw*25 is uV x 10. */
        printf("[INA1] sample=%lu t=%lu ms shunt_raw=%d shunt_uV_x10=%ld "
               "current_mA_x1000=%ld bus_mV=%u power_mW_x1000=%lu "
               "mask=0x%04X CVRF=%u MOF=%u\r\n",
               (unsigned long)sample_count, (unsigned long)now_ms,
               (int)shunt_raw, (long)shunt_raw * 25L,
               (long)current_ma_x1000, (unsigned int)bus_mv,
               (unsigned long)power_mw_x1000, value,
               (value & INA226_MASK_CONVERSION_READY) != 0U ? 1U : 0U,
               (value & INA226_MASK_MATH_OVERFLOW) != 0U ? 1U : 0U);
        deadline_ms = now_ms + INA_SAMPLE_PERIOD_MS;
        state = INA_TEST_WAIT_SAMPLE;
        break;
    default:
        schedule_retry(now_ms, "UNEXPECTED_COMPLETION");
        break;
    }
}

bool ina226_serial_test_init(void)
{
    operation_pending = false;
    sample_count = 0U;
    state = INA_TEST_READ_MANUFACTURER;

    printf("===============================================================\r\n");
    printf("INA226 CH1 standalone serial diagnostic\r\n");
    printf("I2C address=0x%02X, SCL=P17.0, SDA=P17.1, shunt=%lu uOhm\r\n",
           INA1_ADDRESS, (unsigned long)INA_SHUNT_UOHM);
    printf("Other I2C devices, W5500, Modbus TCP and RS-485 are disabled\r\n");
    printf("===============================================================\r\n");

    if (!ina226_compute_calibration(INA_SHUNT_UOHM, INA_MAX_CURRENT_MA,
                                     &calibration, &current_lsb_uA)) {
        printf("[INA1] calibration calculation failed\r\n");
        return false;
    }
    if (!gateway_i2c_bus_init()) {
        printf("[INA1] SCB I2C initialization failed\r\n");
        return false;
    }
    return true;
}

void ina226_serial_test_poll(uint32_t now_ms)
{
    gateway_i2c_result_t result;

    gateway_i2c_bus_tick(now_ms);
    if (operation_pending) {
        result = gateway_i2c_bus_take_result();
        if (result == GATEWAY_I2C_RESULT_NONE) return;
        operation_pending = false;
        if (result != GATEWAY_I2C_RESULT_SUCCESS) {
            schedule_retry(now_ms, result_name(result));
            return;
        }
        complete_operation(now_ms);
    }

    if (operation_pending) return;

    switch (state) {
    case INA_TEST_READ_MANUFACTURER:
        if (!start_read(INA226_REG_MANUFACTURER, now_ms))
            schedule_retry(now_ms, "START_MANUFACTURER_READ");
        break;
    case INA_TEST_READ_DIE:
        if (!start_read(INA226_REG_DIE_ID, now_ms))
            schedule_retry(now_ms, "START_DIE_READ");
        break;
    case INA_TEST_WRITE_CONFIG:
        if (!start_write(INA226_REG_CONFIG,
                         INA226_CONFIG_4AVG_1MS1_CONTINUOUS, now_ms))
            schedule_retry(now_ms, "START_CONFIG_WRITE");
        break;
    case INA_TEST_WRITE_CALIBRATION:
        if (!start_write(INA226_REG_CALIBRATION, calibration, now_ms))
            schedule_retry(now_ms, "START_CALIBRATION_WRITE");
        break;
    case INA_TEST_READ_CONFIG:
        if (!start_read(INA226_REG_CONFIG, now_ms))
            schedule_retry(now_ms, "START_CONFIG_READ");
        break;
    case INA_TEST_READ_CALIBRATION:
        if (!start_read(INA226_REG_CALIBRATION, now_ms))
            schedule_retry(now_ms, "START_CALIBRATION_READ");
        break;
    case INA_TEST_WAIT_FIRST_SAMPLE:
        if (time_reached(now_ms, deadline_ms)) state = INA_TEST_READ_SHUNT;
        break;
    case INA_TEST_READ_SHUNT:
        if (!start_read(INA226_REG_SHUNT_VOLTAGE, now_ms))
            schedule_retry(now_ms, "START_SHUNT_READ");
        break;
    case INA_TEST_READ_BUS:
        if (!start_read(INA226_REG_BUS_VOLTAGE, now_ms))
            schedule_retry(now_ms, "START_BUS_READ");
        break;
    case INA_TEST_READ_CURRENT:
        if (!start_read(INA226_REG_CURRENT, now_ms))
            schedule_retry(now_ms, "START_CURRENT_READ");
        break;
    case INA_TEST_READ_POWER:
        if (!start_read(INA226_REG_POWER, now_ms))
            schedule_retry(now_ms, "START_POWER_READ");
        break;
    case INA_TEST_READ_MASK:
        if (!start_read(INA226_REG_MASK_ENABLE, now_ms))
            schedule_retry(now_ms, "START_MASK_READ");
        break;
    case INA_TEST_WAIT_SAMPLE:
        if (time_reached(now_ms, deadline_ms)) state = INA_TEST_READ_SHUNT;
        break;
    case INA_TEST_RETRY:
        if (time_reached(now_ms, deadline_ms))
            state = INA_TEST_READ_MANUFACTURER;
        break;
    }
}
