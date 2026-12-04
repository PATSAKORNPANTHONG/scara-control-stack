/*
 * Non-blocking coordinator for the fitted field-I2C devices.
 *
 * The service owns DI at 0x20, ADS1015 AI at 0x48, MCP4728 AO at 0x60, and
 * INA226 current monitors at 0x40, 0x44, and 0x41. LAN DO stays on its
 * independent Ethernet transport. DI scans and J3 current sampling preempt
 * lower-priority device work between I2C transactions.
 */
#include "field_i2c_service.h"
#include "gateway_i2c_bus.h"
#include "mcp23017.h"
#include "ads1015.h"
#include "mcp4728.h"
#include "ina226.h"
#include "gateway_config.h"
#include "gateway_io_map.h"
#include "io_cache.h"
#include <stdbool.h>
#include <stddef.h>

#define DI_ADDRESS                  (0x20U)
#define ADS1015_ADDRESS             (0x48U)
#define MCP4728_ADDRESS             (0x60U)
#define INA_CHANNEL_COUNT           (3U)
#define INA_J3_CHANNEL              (2U)
#define ADS_READY_LIMIT_MS          (4U)
#define BOOT_RETRY_LIMIT            (3U)
#define BOOT_RETRY_BASE_MS          (20U)
#define OFFLINE_RETRY_MS            (1000U)
#define MCP4728_EEPROM_WRITE_MS     (50U)
#define INA_CURRENT_PERIOD_MS       (20U)
#define INA_OTHER_CURRENT_PERIOD_MS (100U)
#define INA_OTHER_AUX_PERIOD_MS     (150U)
#define INA_FIRST_SAMPLE_WAIT_MS    (20U)
#define INA_4AVG_FIRST_SAMPLE_WAIT_MS (9U)
#define FIELD_I2C_DI_GUARD_MS       (2U)
#define INA_PAIR_DI_GUARD_MS        (4U)
#define RECOVERY_DEVICE_COUNT       (5U)
#define READY_DI                    (1U << 0U)
#define READY_AO                    (1U << 2U)
#define READY_INA0                  (1U << 3U)
#define READY_INA_MASK              (7U << 3U)
#define READY_AI                    (1U << 6U)
#define READY_REQUIRED              (READY_DI | READY_AO | READY_INA_MASK)

typedef enum {
    FS_BOOT_DI_IOCON = 0,
    FS_BOOT_DI_PULLUP,
    FS_BOOT_DI_DIRECTION,
    FS_BOOT_INA_MANUFACTURER,
    FS_BOOT_INA_DIE,
    FS_BOOT_INA_CONFIG,
    FS_BOOT_INA_CALIBRATION,
    FS_BOOT_DAC_READ,
    FS_BOOT_DAC_VOLATILE_ZERO,
    FS_BOOT_DAC_EEPROM_ZERO,
    FS_BOOT_DAC_EEPROM_WAIT,
    FS_BOOT_RETRY_WAIT,
    FS_IDLE,
    FS_READ_DI,
    FS_ADS_START,
    FS_ADS_WAIT,
    FS_ADS_STATUS,
    FS_ADS_VALUE,
    FS_WRITE_AO,
    FS_READ_INA_CURRENT,
    FS_READ_INA_MASK,
    FS_READ_INA_BUS,
    FS_READ_INA_POWER,
    FS_READ_INA_AUX_MASK,
    FS_SAFE_DAC,
    FS_SAFE_RETRY_WAIT
} field_state_t;

/* Schematic channel order: J1=0x40, J2=0x44, J3=0x41. */
static const uint8_t ina_addresses[INA_CHANNEL_COUNT] = {
    0x40U, 0x44U, 0x41U
};

static field_state_t state;
static field_state_t retry_state;
static field_state_t di_resume_state;
static field_state_t ina_resume_state;
static field_state_t safe_resume_state;
static bool operation_pending;
static bool di_preempted;
static bool ina_preempted;
static bool ina_task_active;
static bool ina_aux_active;
static bool safe_requested;
static bool safe_applied;
static bool safe_resume_valid;
static bool recovery_mode;
static bool dac_verify_mode;
static bool ai_scan_active;
static uint8_t ready_mask;
static uint8_t boot_retry_count;
static uint8_t channel;
static uint8_t ina_index;
static uint8_t ao_scan_channel;
static uint8_t safe_channel;
static uint8_t safe_retry_count;
static uint8_t recovery_cursor;
static uint8_t dac_unsafe_mask;
static uint8_t dac_write_rounds;
static uint8_t tx_data[3];
static uint8_t rx_data[2];
static uint8_t dac_readback[MCP4728_READBACK_LENGTH];
static uint16_t pending_ao_command;
static uint16_t pending_ao_code;
static uint32_t pending_ao_applied;
static uint16_t pending_ao_status;
static uint16_t last_ao_code[4];
static uint32_t last_ao_applied[4];
static uint16_t last_ao_status[4];
static uint32_t last_ao_refresh_ms[4];
static uint8_t ao_cache_valid_mask;
static uint16_t ina_calibration;
static uint32_t ina_current_lsb_uA;
static uint32_t next_di_ms;
static uint32_t next_ai_ms;
static uint32_t next_ina_current_ms[INA_CHANNEL_COUNT];
static uint32_t next_ina_aux_ms[INA_CHANNEL_COUNT];
static uint32_t wait_until_ms;
static uint32_t ads_ready_limit_ms;
static uint32_t retry_until_ms;
static uint32_t next_offline_retry_ms;
static uint32_t safe_retry_until_ms;
static uint32_t pending_ina_bus_mv;
static uint32_t pending_ina_power_mw_x1000;
static int32_t pending_ina_current_ma_x1000;
static uint8_t ina_resume_index;
static bool ina_resume_task_active;
static bool ina_resume_aux_active;

static bool time_reached(uint32_t now, uint32_t deadline)
{
    return (int32_t)(now - deadline) >= 0;
}

static bool field_i2c_window_before_di(uint32_t now_ms, uint32_t needed_ms)
{
    const int32_t remaining_ms = (int32_t)(next_di_ms - now_ms);
    return (ready_mask & READY_DI) == 0U ||
           remaining_ms > (int32_t)needed_ms;
}

static uint8_t ina_ready_bit(uint8_t index)
{
    return (uint8_t)(READY_INA0 << index);
}

static void note_failure(uint8_t source)
{
    if (source == 7U) {
        gateway_io_map_mark_di_unavailable();
    } else if (source < 8U) {
        gateway_io_map_set_source_age(source, 65535U);
        gateway_io_map_set_status(source, GATEWAY_STATUS_STALE);
    }
}

static void mark_ao_unavailable(void)
{
    ready_mask &= (uint8_t)~READY_AO;
    ao_cache_valid_mask = 0U;
    for (uint8_t output = 0U; output < 4U; ++output)
        gateway_io_map_set_ao_status(output, GATEWAY_STATUS_STALE);
}

static void invalidate_ina(uint8_t index, uint32_t now_ms)
{
    ready_mask &= (uint8_t)~ina_ready_bit(index);
    next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
    next_ina_aux_ms[index] = now_ms + OFFLINE_RETRY_MS;
    note_failure((uint8_t)(4U + index));
}

static bool start_write(uint8_t address, uint32_t now_ms)
{
    if (!gateway_i2c_bus_start_write(address, tx_data, sizeof(tx_data), now_ms))
        return false;
    operation_pending = true;
    return true;
}

static bool start_read_register(uint8_t address, uint8_t reg, uint32_t now_ms)
{
    if (!gateway_i2c_bus_start_read_register(address, reg, rx_data,
                                              sizeof(rx_data), now_ms))
        return false;
    operation_pending = true;
    return true;
}

static bool start_read_device(uint8_t address, uint8_t *data, size_t length,
                              uint32_t now_ms)
{
    if (!gateway_i2c_bus_start_read(address, data, length, now_ms)) return false;
    operation_pending = true;
    return true;
}

static bool is_boot_transaction(field_state_t value)
{
    return value >= FS_BOOT_DI_IOCON && value <= FS_BOOT_DAC_EEPROM_ZERO;
}

static void leave_recovery(uint32_t now_ms)
{
    recovery_mode = false;
    boot_retry_count = 0U;
    next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
    state = FS_IDLE;
}

static void finish_ina_task(void)
{
    ina_task_active = false;
    ina_aux_active = false;
    if (ina_preempted) {
        state = ina_resume_state;
        ina_index = ina_resume_index;
        ina_task_active = ina_resume_task_active;
        ina_aux_active = ina_resume_aux_active;
        ina_preempted = false;
    } else {
        state = FS_IDLE;
    }
}

static void finish_di_scan(uint32_t now_ms)
{
    if (di_preempted) {
        state = di_resume_state;
        di_preempted = false;
    } else {
        state = FS_IDLE;
    }
    if ((ready_mask & READY_DI) == 0U)
        next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
}

static void finish_dac_boot(uint32_t now_ms)
{
    ready_mask |= READY_AO;
    dac_verify_mode = false;
    dac_write_rounds = 0U;
    ao_scan_channel = 0U;
    safe_applied = true;
    if (safe_requested) {
        safe_requested = false;
        safe_applied = true;
        safe_retry_count = 0U;
    }
    if (recovery_mode) {
        leave_recovery(now_ms);
    } else {
        ina_index = 0U;
        state = FS_BOOT_INA_MANUFACTURER;
    }
}

static void begin_ina_boot(uint8_t index)
{
    ina_index = index;
    boot_retry_count = 0U;
    state = FS_BOOT_INA_MANUFACTURER;
}

static void skip_failed_boot_device(uint32_t now_ms)
{
    const field_state_t failed_state = state;
    boot_retry_count = 0U;

    if (recovery_mode) {
        leave_recovery(now_ms);
        return;
    }

    next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
    if (failed_state >= FS_BOOT_DI_IOCON &&
        failed_state <= FS_BOOT_DI_DIRECTION) {
        /* DI is unavailable to STOP logic; continue device discovery while
         * its stale quality keeps the NC stop gate closed. */
        channel = 0U;
        dac_verify_mode = false;
        dac_write_rounds = 0U;
        state = FS_BOOT_DAC_READ;
    } else if (failed_state >= FS_BOOT_DAC_READ &&
               failed_state <= FS_BOOT_DAC_EEPROM_ZERO) {
        begin_ina_boot(0U);
    } else if (ina_index == 2U) {
        state = FS_BOOT_DAC_READ;
    } else if (ina_index == 0U) {
        begin_ina_boot(1U);
    } else {
        state = FS_IDLE;
    }
}

static void start_missing_device_recovery(void)
{
    uint8_t selected = RECOVERY_DEVICE_COUNT;

    /* Rotate through absent devices so one permanent fault cannot starve
     * recovery attempts for another device. Slot order keeps J3 ahead of J1/J2. */
    for (uint8_t offset = 0U; offset < RECOVERY_DEVICE_COUNT; ++offset) {
        const uint8_t candidate = (uint8_t)(
            (recovery_cursor + offset) % RECOVERY_DEVICE_COUNT);
        bool missing;
        if (candidate == 0U)
            missing = (ready_mask & READY_DI) == 0U;
        else if (candidate == 1U)
            missing = (ready_mask & READY_AO) == 0U;
        else if (candidate == 2U)
            missing = (ready_mask & ina_ready_bit(INA_J3_CHANNEL)) == 0U;
        else if (candidate == 3U)
            missing = (ready_mask & ina_ready_bit(0U)) == 0U;
        else
            missing = (ready_mask & ina_ready_bit(1U)) == 0U;
        if (missing) {
            selected = candidate;
            recovery_cursor = (uint8_t)((candidate + 1U) %
                                        RECOVERY_DEVICE_COUNT);
            break;
        }
    }

    if (selected == RECOVERY_DEVICE_COUNT) {
        recovery_mode = false;
        state = FS_IDLE;
        next_offline_retry_ms = 0U;
        return;
    }

    recovery_mode = true;
    boot_retry_count = 0U;
    if (selected == 0U) {
        state = FS_BOOT_DI_IOCON;
    } else if (selected == 1U) {
        channel = 0U;
        dac_verify_mode = false;
        dac_write_rounds = 0U;
        state = FS_BOOT_DAC_READ;
    } else {
        ina_index = selected == 2U ? INA_J3_CHANNEL :
                    (selected == 3U ? 0U : 1U);
        state = FS_BOOT_INA_MANUFACTURER;
    }
}

static void retry_boot_failure(uint32_t now_ms)
{
    io_cache_note_i2c_error();
    if (state >= FS_BOOT_DI_IOCON && state <= FS_BOOT_DI_DIRECTION) {
        ready_mask &= (uint8_t)~READY_DI;
        note_failure(7U);
    } else if (state >= FS_BOOT_DAC_READ &&
               state <= FS_BOOT_DAC_EEPROM_ZERO) {
        mark_ao_unavailable();
    } else if (state >= FS_BOOT_INA_MANUFACTURER &&
               state <= FS_BOOT_INA_CALIBRATION) {
        invalidate_ina(ina_index, now_ms);
    }

    if (boot_retry_count < BOOT_RETRY_LIMIT) {
        boot_retry_count++;
        retry_state = state;
        retry_until_ms = now_ms +
                         (uint32_t)boot_retry_count * BOOT_RETRY_BASE_MS;
        state = FS_BOOT_RETRY_WAIT;
    } else {
        skip_failed_boot_device(now_ms);
    }
}

static void note_ai_failure(uint8_t ai_channel)
{
    note_failure(ai_channel);
}

static void process_ai_sample(void)
{
    const int16_t sample = ads1015_decode_conversion(rx_data);
    uint32_t positive;
    uint32_t engineering;
    uint16_t status = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;

    /* A negative single-ended sample is outside this channel contract; do not
     * turn it into a plausible, fresh zero. */
    if (sample < 0) {
        note_ai_failure(channel);
        return;
    }
    positive = (uint32_t)sample;

    if (channel < 2U) {
        /* +/-6.144 V FSR is 3 mV/code; the external divider is x2. */
        engineering = gateway_io_map_apply_calibration(channel, positive * 6U);
        if (sample > 1700) status |= GATEWAY_STATUS_OVERRANGE;
    } else {
        /* 3 mV/code across the schematic's 250 ohm shunt is 12 uA/code. */
        engineering = gateway_io_map_apply_calibration(channel, positive * 12U);
        if (sample > 1700) status |= GATEWAY_STATUS_OVERRANGE;
    }
    gateway_io_map_publish_ai(channel, (uint16_t)positive, engineering, status);
}

static void advance_ai_channel(void)
{
    channel++;
    if (channel < 4U) {
        state = FS_ADS_START;
    } else {
        channel = 0U;
        ai_scan_active = false;
        state = FS_IDLE;
    }
}

static void advance_ao_channel(void)
{
    ao_scan_channel = (uint8_t)((channel + 1U) & 0x03U);
    state = FS_IDLE;
}

static void service_ao_scan(uint32_t now_ms)
{
    if (io_cache_get()->safe_state != 0U) {
        state = FS_IDLE;
        return;
    }

    for (uint8_t checked = 0U; checked < 4U; ++checked) {
        channel = ao_scan_channel;
        if (!gateway_io_map_get_ao_command(channel, &pending_ao_command)) {
            ao_scan_channel = (uint8_t)((ao_scan_channel + 1U) & 0x03U);
            continue;
        }
        pending_ao_applied = gateway_io_map_apply_calibration(
            (uint8_t)(4U + channel), pending_ao_command);
        pending_ao_status = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
        if (channel < 2U) {
            if (pending_ao_applied > 10000U) {
                pending_ao_applied = 10000U;
                pending_ao_status |= GATEWAY_STATUS_OVERRANGE;
            }
        } else if (pending_ao_applied < 4000U) {
            pending_ao_applied = 4000U;
            pending_ao_status |= GATEWAY_STATUS_OVERRANGE;
        } else if (pending_ao_applied > 20000U) {
            pending_ao_applied = 20000U;
            pending_ao_status |= GATEWAY_STATUS_OVERRANGE;
        }

        pending_ao_code = channel < 2U
                              ? mcp4728_voltage_mv_to_code(pending_ao_applied)
                              : mcp4728_current_ua_to_code(pending_ao_applied);
        if ((ao_cache_valid_mask & (uint8_t)(1U << channel)) != 0U &&
            pending_ao_code == last_ao_code[channel] &&
            (int32_t)(now_ms - last_ao_refresh_ms[channel]) < 0) {
            if (pending_ao_applied != last_ao_applied[channel] ||
                pending_ao_status != last_ao_status[channel]) {
                last_ao_applied[channel] = pending_ao_applied;
                last_ao_status[channel] = pending_ao_status;
                gateway_io_map_publish_ao(channel, pending_ao_applied,
                                          pending_ao_status);
            }
            ao_scan_channel = (uint8_t)((ao_scan_channel + 1U) & 0x03U);
            continue;
        }
        state = FS_WRITE_AO;
        return;
    }
    state = FS_IDLE;
}

static void begin_ina_current(uint8_t index, uint32_t now_ms,
                              bool preempt)
{
    if (preempt) {
        ina_resume_state = state;
        ina_resume_index = ina_index;
        ina_resume_task_active = ina_task_active;
        ina_resume_aux_active = ina_aux_active;
        ina_preempted = true;
    } else {
        ina_preempted = false;
    }
    ina_index = index;
    ina_task_active = true;
    ina_aux_active = false;
    next_ina_current_ms[index] = now_ms +
        (index == INA_J3_CHANNEL ? INA_CURRENT_PERIOD_MS :
                                   INA_OTHER_CURRENT_PERIOD_MS);
    state = FS_READ_INA_CURRENT;
}

static void begin_ina_aux(uint8_t index, uint32_t now_ms)
{
    ina_index = index;
    ina_task_active = true;
    ina_aux_active = true;
    next_ina_aux_ms[index] = now_ms +
        (index == INA_J3_CHANNEL ? GATEWAY_INA_AUX_PERIOD_MS :
                                   INA_OTHER_AUX_PERIOD_MS);
    state = FS_READ_INA_BUS;
}

static void schedule_idle_work(uint32_t now_ms)
{
    static const uint8_t priority_order[INA_CHANNEL_COUNT] = {
        INA_J3_CHANNEL, 0U, 1U
    };

    if ((ready_mask & READY_REQUIRED) != READY_REQUIRED &&
        time_reached(now_ms, next_offline_retry_ms)) {
        start_missing_device_recovery();
        return;
    }

    if (safe_requested && (ready_mask & READY_AO) != 0U) {
        safe_channel = 0U;
        safe_retry_count = 0U;
        safe_resume_state = FS_IDLE;
        safe_resume_valid = true;
        state = FS_SAFE_DAC;
        return;
    }

    for (uint8_t order = 0U; order < INA_CHANNEL_COUNT; ++order) {
        const uint8_t index = priority_order[order];
        if ((ready_mask & ina_ready_bit(index)) != 0U &&
            time_reached(now_ms, next_ina_current_ms[index]) &&
            field_i2c_window_before_di(now_ms, INA_PAIR_DI_GUARD_MS)) {
            begin_ina_current(index, now_ms, false);
            return;
        }
    }

    for (uint8_t order = 0U; order < INA_CHANNEL_COUNT; ++order) {
        const uint8_t index = priority_order[order];
        if ((ready_mask & ina_ready_bit(index)) != 0U &&
            time_reached(now_ms, next_ina_aux_ms[index])) {
            begin_ina_aux(index, now_ms);
            return;
        }
    }

    if (!ai_scan_active && time_reached(now_ms, next_ai_ms)) {
        channel = 0U;
        ai_scan_active = true;
        next_ai_ms = now_ms + GATEWAY_AI_SCAN_PERIOD_MS;
        state = FS_ADS_START;
        return;
    }

    if ((ready_mask & READY_AO) == 0U) {
        for (uint8_t output = 0U; output < 4U; ++output)
            gateway_io_map_set_ao_status(output, GATEWAY_STATUS_STALE);
        return;
    }
    if (io_cache_get()->safe_state != 0U) return;
    service_ao_scan(now_ms);
}

static void complete_operation(bool success, uint32_t now_ms)
{
    if (state == FS_BOOT_INA_MANUFACTURER && success)
        success = ina226_decode_u16(rx_data) == INA226_MANUFACTURER_ID;
    else if (state == FS_BOOT_INA_DIE && success)
        success = ina226_die_id_valid(ina226_decode_u16(rx_data));

    if (is_boot_transaction(state) && !success) {
        retry_boot_failure(now_ms);
        return;
    }
    if (!success) io_cache_note_i2c_error();
    if (is_boot_transaction(state)) boot_retry_count = 0U;

    switch (state) {
    case FS_BOOT_DI_IOCON:
        state = FS_BOOT_DI_PULLUP;
        break;
    case FS_BOOT_DI_PULLUP:
        state = FS_BOOT_DI_DIRECTION;
        break;
    case FS_BOOT_DI_DIRECTION:
        ready_mask |= READY_DI;
        next_di_ms = now_ms;
        if (recovery_mode) leave_recovery(now_ms);
        else begin_ina_boot(INA_J3_CHANNEL);
        break;
    case FS_BOOT_INA_MANUFACTURER:
        state = FS_BOOT_INA_DIE;
        break;
    case FS_BOOT_INA_DIE:
        state = FS_BOOT_INA_CONFIG;
        break;
    case FS_BOOT_INA_CONFIG:
        state = FS_BOOT_INA_CALIBRATION;
        if (ina_index == INA_J3_CHANNEL)
            next_ina_current_ms[ina_index] =
                now_ms + INA_FIRST_SAMPLE_WAIT_MS;
        break;
    case FS_BOOT_INA_CALIBRATION:
        ready_mask |= ina_ready_bit(ina_index);
        if (ina_index != INA_J3_CHANNEL)
            next_ina_current_ms[ina_index] =
                now_ms + INA_4AVG_FIRST_SAMPLE_WAIT_MS;
        next_ina_aux_ms[ina_index] = now_ms +
            (ina_index == INA_J3_CHANNEL ? GATEWAY_INA_AUX_PERIOD_MS :
                                           INA_OTHER_AUX_PERIOD_MS);
        if (recovery_mode) {
            leave_recovery(now_ms);
        } else if (ina_index == INA_J3_CHANNEL) {
            channel = 0U;
            state = FS_BOOT_DAC_READ;
        } else if (ina_index == 0U) {
            begin_ina_boot(1U);
        } else {
            state = FS_IDLE;
            next_ai_ms = now_ms;
            next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
        }
        break;
    case FS_BOOT_DAC_READ:
        dac_unsafe_mask = 0U;
        for (uint8_t dac_channel = 0U; dac_channel < 4U; ++dac_channel) {
            if (!mcp4728_eeprom_channel_is_safe(
                    dac_readback, sizeof(dac_readback), dac_channel))
                dac_unsafe_mask |= (uint8_t)(1U << dac_channel);
        }
        if (dac_unsafe_mask == 0U) {
            channel = 0U;
            state = FS_BOOT_DAC_VOLATILE_ZERO;
        } else if (dac_verify_mode && ++dac_write_rounds > BOOT_RETRY_LIMIT) {
            io_cache_note_i2c_error();
            skip_failed_boot_device(now_ms);
        } else {
            channel = 0U;
            while ((dac_unsafe_mask & (uint8_t)(1U << channel)) == 0U)
                channel++;
            state = FS_BOOT_DAC_EEPROM_ZERO;
        }
        break;
    case FS_BOOT_DAC_VOLATILE_ZERO:
        last_ao_code[channel] = 0U;
        last_ao_applied[channel] = channel < 2U ? 0U : 4000U;
        last_ao_status[channel] =
            GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
        ao_cache_valid_mask |= (uint8_t)(1U << channel);
        last_ao_refresh_ms[channel] =
            now_ms + GATEWAY_OUTPUT_REFRESH_PERIOD_MS;
        gateway_io_map_publish_ao(channel, last_ao_applied[channel],
                                  last_ao_status[channel]);
        channel++;
        if (channel < 4U) {
            state = FS_BOOT_DAC_VOLATILE_ZERO;
        } else {
            finish_dac_boot(now_ms);
        }
        break;
    case FS_BOOT_DAC_EEPROM_ZERO:
        wait_until_ms = now_ms + MCP4728_EEPROM_WRITE_MS;
        state = FS_BOOT_DAC_EEPROM_WAIT;
        break;
    case FS_READ_DI:
        if (success) {
            gateway_io_map_publish_di(
                mcp23017_decode_inputs(rx_data, 0xFFFFU), now_ms);
        } else {
            ready_mask &= (uint8_t)~READY_DI;
            note_failure(7U);
            next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
        }
        finish_di_scan(now_ms);
        break;
    case FS_ADS_START:
        if (!success) {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        } else {
            ready_mask |= READY_AI;
            wait_until_ms = now_ms + ADS1015_CONVERSION_WAIT_MS;
            ads_ready_limit_ms = now_ms + ADS_READY_LIMIT_MS;
            state = FS_ADS_WAIT;
        }
        break;
    case FS_ADS_STATUS:
        if (!success) {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        } else if (ads1015_conversion_ready(rx_data)) {
            state = FS_ADS_VALUE;
        } else if (!time_reached(now_ms, ads_ready_limit_ms)) {
            wait_until_ms = now_ms + 1U;
            state = FS_ADS_WAIT;
        } else {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        }
        break;
    case FS_ADS_VALUE:
        if (success) process_ai_sample();
        else {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
        }
        advance_ai_channel();
        break;
    case FS_WRITE_AO:
        if (success) {
            last_ao_code[channel] = pending_ao_code;
            last_ao_applied[channel] = pending_ao_applied;
            last_ao_status[channel] = pending_ao_status;
            ao_cache_valid_mask |= (uint8_t)(1U << channel);
            last_ao_refresh_ms[channel] =
                now_ms + GATEWAY_OUTPUT_REFRESH_PERIOD_MS;
            gateway_io_map_publish_ao(channel, pending_ao_applied,
                                      pending_ao_status);
            advance_ao_channel();
        } else {
            mark_ao_unavailable();
            next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
            state = FS_IDLE;
        }
        break;
    case FS_READ_INA_CURRENT:
        if (success) {
            pending_ina_current_ma_x1000 =
                ina226_decode_current_ma_x1000(rx_data, ina_current_lsb_uA);
            state = FS_READ_INA_MASK;
        } else {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_MASK:
        if (success) {
            const uint16_t mask = ina226_decode_u16(rx_data);
            uint16_t status = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
            if ((mask & INA226_MASK_MATH_OVERFLOW) != 0U)
                status |= GATEWAY_STATUS_OVERRANGE;
            gateway_io_map_set_ina_mask(ina_index, mask);
            gateway_io_map_publish_ina_current(
                ina_index, pending_ina_current_ma_x1000, status);
            finish_ina_task();
        } else {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_BUS:
        if (success) {
            pending_ina_bus_mv = ina226_decode_bus_mv(rx_data);
            state = FS_READ_INA_POWER;
        } else {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_POWER:
        if (success) {
            pending_ina_power_mw_x1000 =
                ina226_decode_power_mw_x1000(rx_data, ina_current_lsb_uA);
            state = FS_READ_INA_AUX_MASK;
        } else {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_AUX_MASK:
        if (success) {
            const uint16_t mask = ina226_decode_u16(rx_data);
            uint16_t status = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
            if ((mask & INA226_MASK_MATH_OVERFLOW) != 0U)
                status |= GATEWAY_STATUS_OVERRANGE;
            gateway_io_map_publish_ina_aux(
                ina_index, (uint16_t)pending_ina_bus_mv,
                pending_ina_power_mw_x1000, mask);
            gateway_io_map_set_status((uint8_t)(4U + ina_index), status);
            finish_ina_task();
        } else {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_SAFE_DAC:
        if (success) {
            last_ao_code[safe_channel] = 0U;
            last_ao_applied[safe_channel] =
                safe_channel < 2U ? 0U : 4000U;
            last_ao_status[safe_channel] =
                GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
            ao_cache_valid_mask |= (uint8_t)(1U << safe_channel);
            last_ao_refresh_ms[safe_channel] =
                now_ms + GATEWAY_OUTPUT_REFRESH_PERIOD_MS;
            gateway_io_map_publish_ao(safe_channel,
                                      last_ao_applied[safe_channel],
                                      last_ao_status[safe_channel]);
            safe_retry_count = 0U;
            safe_channel++;
            if (safe_channel >= 4U) {
                safe_requested = false;
                safe_applied = true;
                if (safe_resume_valid) state = safe_resume_state;
                else state = FS_IDLE;
                safe_resume_valid = false;
            }
        } else {
            gateway_io_map_set_ao_status(safe_channel, GATEWAY_STATUS_STALE);
            safe_retry_count++;
            if (safe_retry_count <= BOOT_RETRY_LIMIT) {
                safe_retry_until_ms = now_ms +
                    (uint32_t)safe_retry_count * BOOT_RETRY_BASE_MS;
                state = FS_SAFE_RETRY_WAIT;
            } else {
                mark_ao_unavailable();
                next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
                safe_resume_valid = false;
                state = FS_IDLE;
            }
        }
        break;
    default:
        break;
    }
}

void field_i2c_service_init(void)
{
    operation_pending = false;
    di_preempted = false;
    ina_preempted = false;
    ina_task_active = false;
    ina_aux_active = false;
    safe_requested = false;
    safe_applied = false;
    safe_resume_valid = false;
    recovery_mode = false;
    recovery_cursor = 0U;
    dac_verify_mode = false;
    ai_scan_active = false;
    ready_mask = 0U;
    boot_retry_count = 0U;
    channel = 0U;
    ina_index = 0U;
    ao_scan_channel = 0U;
    safe_channel = 0U;
    safe_retry_count = 0U;
    dac_unsafe_mask = 0U;
    dac_write_rounds = 0U;
    next_di_ms = 0U;
    next_ai_ms = 0U;
    next_offline_retry_ms = OFFLINE_RETRY_MS;
    safe_retry_until_ms = 0U;
    for (uint8_t index = 0U; index < INA_CHANNEL_COUNT; ++index) {
        next_ina_current_ms[index] = 0U;
        next_ina_aux_ms[index] = OFFLINE_RETRY_MS;
    }
    ao_cache_valid_mask = 0U;
    for (uint8_t output = 0U; output < 4U; ++output) {
        last_ao_code[output] = 0U;
        last_ao_applied[output] = 0U;
        last_ao_status[output] = GATEWAY_STATUS_STALE;
        last_ao_refresh_ms[output] = 0U;
        gateway_io_map_set_ao_status(output, GATEWAY_STATUS_STALE);
    }

    /* Missing and disabled measurements start unavailable, never as zeros. */
    gateway_io_map_mark_di_unavailable();
    for (uint8_t source = 0U; source < 8U; ++source) {
        gateway_io_map_set_status(source, GATEWAY_STATUS_STALE);
        gateway_io_map_set_source_age(source, 65535U);
    }

    state = FS_BOOT_DI_IOCON;
    if (!ina226_compute_calibration(10000U, 5000U,
                                    &ina_calibration, &ina_current_lsb_uA)) {
        ina_calibration = 0U;
        ina_current_lsb_uA = 0U;
        io_cache_note_i2c_error();
    }
}

void field_i2c_service_apply_safe(void)
{
    if (!safe_requested) {
        safe_channel = 0U;
        safe_retry_count = 0U;
        safe_applied = false;
    }
    safe_requested = true;
}

bool field_i2c_service_safe_applied(void) { return safe_applied; }

uint8_t field_i2c_service_ready_mask(void) { return ready_mask; }

bool field_i2c_service_step(uint32_t now_ms)
{
    const field_state_t before = state;
    const bool pending_before = operation_pending;
    field_i2c_service_tick(now_ms);
    return before != state || pending_before != operation_pending;
}

void field_i2c_service_tick(uint32_t now_ms)
{
    gateway_i2c_result_t result;

    gateway_i2c_bus_tick(now_ms);
    if (operation_pending) {
        result = gateway_i2c_bus_take_result();
        if (result == GATEWAY_I2C_RESULT_NONE) return;
        operation_pending = false;
        complete_operation(result == GATEWAY_I2C_RESULT_SUCCESS, now_ms);
        /* Let SCB STOP/bus-idle propagate before the next transfer. */
        return;
    }

    if ((ready_mask & READY_DI) != 0U && state != FS_READ_DI &&
        !(state == FS_READ_INA_MASK && ina_task_active && !ina_aux_active) &&
        time_reached(now_ms, next_di_ms)) {
        di_resume_state = state;
        di_preempted = true;
        next_di_ms = now_ms + GATEWAY_FIELD_SCAN_PERIOD_MS;
        state = FS_READ_DI;
    }

    /* Keep J3 current fresh while slower ADC, DAC, auxiliary and recovery work
     * is in progress. Its matching mask read remains an indivisible pair. */
    if ((ready_mask & ina_ready_bit(INA_J3_CHANNEL)) != 0U &&
        time_reached(now_ms, next_ina_current_ms[INA_J3_CHANNEL]) &&
        state != FS_READ_DI &&
        state != FS_READ_INA_CURRENT && state != FS_READ_INA_MASK &&
        !(ina_task_active && !ina_aux_active) &&
        field_i2c_window_before_di(now_ms, INA_PAIR_DI_GUARD_MS)) {
        begin_ina_current(INA_J3_CHANNEL, now_ms, true);
    }

    if (state == FS_WRITE_AO && io_cache_get()->safe_state != 0U)
        state = FS_IDLE;

    if (safe_requested && (ready_mask & READY_AO) != 0U &&
        state != FS_SAFE_DAC && state != FS_SAFE_RETRY_WAIT &&
        state != FS_READ_DI && state != FS_READ_INA_CURRENT &&
        state != FS_READ_INA_MASK && state != FS_READ_INA_BUS &&
        state != FS_READ_INA_POWER && state != FS_READ_INA_AUX_MASK) {
        /* Drop staged AO work. An already-started transfer is consumed above
         * and acknowledged before SAFE gets its own zero-write batch. */
        safe_resume_state = state == FS_WRITE_AO ? FS_IDLE : state;
        safe_resume_valid = true;
        safe_channel = 0U;
        safe_retry_count = 0U;
        state = FS_SAFE_DAC;
    }

    if (state == FS_IDLE) schedule_idle_work(now_ms);

    /* Do not begin lower-priority bus work immediately before the DI deadline.
     * Current/mask pairs are already launched with a wider protected slot. */
    if (state != FS_READ_DI &&
        !(state == FS_READ_INA_MASK && ina_task_active && !ina_aux_active) &&
        !field_i2c_window_before_di(now_ms, FIELD_I2C_DI_GUARD_MS))
        return;

    switch (state) {
    case FS_BOOT_DI_IOCON:
        mcp23017_encode_pair(MCP23017_REG_IOCON, 0U, tx_data);
        (void)start_write(DI_ADDRESS, now_ms);
        break;
    case FS_BOOT_DI_PULLUP:
        mcp23017_encode_pair(MCP23017_REG_GPPUA, 0xFFFFU, tx_data);
        (void)start_write(DI_ADDRESS, now_ms);
        break;
    case FS_BOOT_DI_DIRECTION:
        mcp23017_encode_pair(MCP23017_REG_IODIRA, 0xFFFFU, tx_data);
        (void)start_write(DI_ADDRESS, now_ms);
        break;
    case FS_BOOT_INA_MANUFACTURER:
        (void)start_read_register(ina_addresses[ina_index],
                                  INA226_REG_MANUFACTURER, now_ms);
        break;
    case FS_BOOT_INA_DIE:
        (void)start_read_register(ina_addresses[ina_index], INA226_REG_DIE_ID,
                                  now_ms);
        break;
    case FS_BOOT_INA_CONFIG:
        ina226_encode_write(
            INA226_REG_CONFIG,
            ina_index == INA_J3_CHANNEL
                ? INA226_CONFIG_AVG1_8MS244_CONTINUOUS
                : INA226_CONFIG_4AVG_1MS1_CONTINUOUS,
            tx_data);
        (void)start_write(ina_addresses[ina_index], now_ms);
        break;
    case FS_BOOT_INA_CALIBRATION:
        ina226_encode_write(INA226_REG_CALIBRATION, ina_calibration, tx_data);
        (void)start_write(ina_addresses[ina_index], now_ms);
        break;
    case FS_BOOT_DAC_READ:
        (void)start_read_device(MCP4728_ADDRESS, dac_readback,
                                sizeof(dac_readback), now_ms);
        break;
    case FS_BOOT_DAC_VOLATILE_ZERO:
        (void)mcp4728_encode_channel(channel, 0U, tx_data);
        (void)start_write(MCP4728_ADDRESS, now_ms);
        break;
    case FS_BOOT_DAC_EEPROM_ZERO:
        (void)mcp4728_encode_eeprom_channel(channel, 0U, tx_data);
        (void)start_write(MCP4728_ADDRESS, now_ms);
        break;
    case FS_BOOT_DAC_EEPROM_WAIT:
        if (time_reached(now_ms, wait_until_ms)) {
            dac_unsafe_mask &= (uint8_t)~(1U << channel);
            channel = 0U;
            while (channel < 4U &&
                   (dac_unsafe_mask & (uint8_t)(1U << channel)) == 0U)
                channel++;
            if (channel < 4U) {
                state = FS_BOOT_DAC_EEPROM_ZERO;
            } else {
                channel = 0U;
                dac_verify_mode = true;
                state = FS_BOOT_DAC_READ;
            }
        }
        break;
    case FS_BOOT_RETRY_WAIT:
        if (time_reached(now_ms, retry_until_ms)) state = retry_state;
        break;
    case FS_IDLE:
        break;
    case FS_READ_DI:
        if (!start_read_register(DI_ADDRESS, MCP23017_REG_GPIOA, now_ms)) {
            ready_mask &= (uint8_t)~READY_DI;
            note_failure(7U);
            finish_di_scan(now_ms);
        }
        break;
    case FS_ADS_START:
        if (!ads1015_encode_single_shot(channel, tx_data) ||
            !start_write(ADS1015_ADDRESS, now_ms)) {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        }
        break;
    case FS_ADS_WAIT:
        if (time_reached(now_ms, wait_until_ms)) state = FS_ADS_STATUS;
        break;
    case FS_ADS_STATUS:
        if (!start_read_register(ADS1015_ADDRESS, ADS1015_REG_CONFIG, now_ms)) {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        }
        break;
    case FS_ADS_VALUE:
        if (!start_read_register(ADS1015_ADDRESS, ADS1015_REG_CONVERSION,
                                  now_ms)) {
            ready_mask &= (uint8_t)~READY_AI;
            note_ai_failure(channel);
            advance_ai_channel();
        }
        break;
    case FS_WRITE_AO:
        if ((ready_mask & READY_AO) == 0U) {
            gateway_io_map_set_ao_status(channel, GATEWAY_STATUS_STALE);
            state = FS_IDLE;
        } else if (io_cache_get()->safe_state != 0U) {
            state = FS_IDLE;
        } else if (!mcp4728_encode_channel(channel, pending_ao_code, tx_data) ||
                   !start_write(MCP4728_ADDRESS, now_ms)) {
            mark_ao_unavailable();
            next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
            state = FS_IDLE;
        }
        break;
    case FS_READ_INA_CURRENT:
        if (!start_read_register(ina_addresses[ina_index], INA226_REG_CURRENT,
                                 now_ms)) {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_MASK:
        if (!start_read_register(ina_addresses[ina_index], INA226_REG_MASK_ENABLE,
                                 now_ms)) {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_BUS:
        if (!start_read_register(ina_addresses[ina_index],
                                 INA226_REG_BUS_VOLTAGE, now_ms)) {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_POWER:
        if (!start_read_register(ina_addresses[ina_index], INA226_REG_POWER,
                                 now_ms)) {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_READ_INA_AUX_MASK:
        if (!start_read_register(ina_addresses[ina_index],
                                 INA226_REG_MASK_ENABLE, now_ms)) {
            invalidate_ina(ina_index, now_ms);
            finish_ina_task();
        }
        break;
    case FS_SAFE_DAC:
        if ((ready_mask & READY_AO) == 0U) {
            safe_applied = false;
            state = FS_IDLE;
        } else if (!mcp4728_encode_channel(safe_channel, 0U, tx_data) ||
                   !start_write(MCP4728_ADDRESS, now_ms)) {
            gateway_io_map_set_ao_status(safe_channel, GATEWAY_STATUS_STALE);
            safe_retry_count++;
            if (safe_retry_count <= BOOT_RETRY_LIMIT) {
                safe_retry_until_ms = now_ms +
                    (uint32_t)safe_retry_count * BOOT_RETRY_BASE_MS;
                state = FS_SAFE_RETRY_WAIT;
            } else {
                mark_ao_unavailable();
                next_offline_retry_ms = now_ms + OFFLINE_RETRY_MS;
                safe_resume_valid = false;
                state = FS_IDLE;
            }
        }
        break;
    case FS_SAFE_RETRY_WAIT:
        if (time_reached(now_ms, safe_retry_until_ms)) state = FS_SAFE_DAC;
        break;
    }
}
