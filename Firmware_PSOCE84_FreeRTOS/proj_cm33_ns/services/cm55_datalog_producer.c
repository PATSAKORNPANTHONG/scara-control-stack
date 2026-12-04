/*
 * Builds one coherent training row from the gateway Modbus RAM image and
 * publishes it to CM55 without blocking any peripheral owner task.
 */
#include "cm55_datalog_producer.h"
#include "cm55_datalog_shared.h"
#include "cm55_usb_diag.h"
#include "gateway_config.h"
#include "gateway_io_map.h"
#include "cy_pdl.h"
#include <stdio.h>
#include <string.h>

#define STATUS_VALID (1U)
#define STATUS_OVERRANGE (2U)
#define STATUS_CALIBRATED (4U)
#define STATUS_STALE (8U)

/* The CM33 linker owns this shared SOCMEM section.  It is the only object in
 * the section, so CM55 can deliberately bind to the generated region base. */
__attribute__((section(".cy_shared_socmem"), aligned(32)))
static cm55_datalog_mailbox_t shared_mailbox;

static uint32_t next_sequence;
/* CM33-local counters diagnose a stuck publisher versus snapshot lock misses. */
static volatile uint32_t publish_attempt_count;
static volatile uint32_t snapshot_ok_count;
static volatile uint32_t snapshot_busy_count;
static volatile uint32_t publish_ok_count;

static void cache_clean(const void *address, uint32_t size)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
    const uintptr_t start = (uintptr_t)address &
                            ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    const uintptr_t end = ((uintptr_t)address + size +
                           CM55_DATALOG_CACHE_LINE_BYTES - 1U) &
                          ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    SCB_CleanDCache_by_Addr((void *)start, (int32_t)(end - start));
#else
    (void)address;
    (void)size;
#endif
}

static void cache_invalidate(const void *address, uint32_t size)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
    const uintptr_t start = (uintptr_t)address &
                            ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    const uintptr_t end = ((uintptr_t)address + size +
                           CM55_DATALOG_CACHE_LINE_BYTES - 1U) &
                          ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    SCB_InvalidateDCache_by_Addr((void *)start, (int32_t)(end - start));
#else
    (void)address;
    (void)size;
#endif
}

static uint32_t read_u32(const uint16_t *registers, uint32_t offset)
{
    return ((uint32_t)registers[offset] << 16U) |
           registers[offset + 1U];
}

static int32_t read_i32(const uint16_t *registers, uint32_t offset)
{
    const uint32_t raw = read_u32(registers, offset);
    int32_t value;
    memcpy(&value, &raw, sizeof(value));
    return value;
}

void cm55_datalog_producer_init(void)
{
    uint32_t boot_count = 1U;

    cache_invalidate(&shared_mailbox, sizeof(shared_mailbox.metadata));
    if (shared_mailbox.metadata.magic == CM55_DATALOG_MAGIC &&
        shared_mailbox.metadata.schema_version == CM55_DATALOG_SCHEMA_VERSION) {
        cache_invalidate(&shared_mailbox.producer,
                         sizeof(shared_mailbox.producer));
        boot_count = shared_mailbox.producer.boot_count + 1U;
    }

    /* Invalidate the ABI first. CM55 will stop consuming while the remaining
     * 16 KiB mailbox is reset, even if both cores leave reset concurrently. */
    shared_mailbox.metadata.magic = 0U;
    __DMB();
    cache_clean(&shared_mailbox.metadata, sizeof(shared_mailbox.metadata));
    memset(&shared_mailbox, 0, sizeof(shared_mailbox));
    shared_mailbox.metadata.schema_version = CM55_DATALOG_SCHEMA_VERSION;
    shared_mailbox.metadata.sample_size = sizeof(cm55_datalog_sample_t);
    shared_mailbox.metadata.capacity = CM55_DATALOG_SHARED_CAPACITY;
    shared_mailbox.metadata.nominal_period_ms = CM55_DATALOG_SAMPLE_PERIOD_MS;
    shared_mailbox.metadata.feature_mask =
        CM55_DATALOG_VALID_DIGITAL |
        CM55_DATALOG_VALID_AI(0U) | CM55_DATALOG_VALID_AI(1U) |
        CM55_DATALOG_VALID_AI(2U) | CM55_DATALOG_VALID_AI(3U) |
        CM55_DATALOG_VALID_INA(0U) | CM55_DATALOG_VALID_INA(1U) |
        CM55_DATALOG_VALID_INA(2U) |
        CM55_DATALOG_VALID_MKS(0U) | CM55_DATALOG_VALID_MKS(1U) |
        CM55_DATALOG_VALID_MKS(2U) | CM55_DATALOG_VALID_MOTION;
    shared_mailbox.producer.boot_count = boot_count;
    next_sequence = 0U;
    publish_attempt_count = 0U;
    snapshot_ok_count = 0U;
    snapshot_busy_count = 0U;
    publish_ok_count = 0U;
    __DMB();
    cache_clean(&shared_mailbox, sizeof(shared_mailbox));
    /* Publish magic last so a valid header always describes initialized
     * control blocks and sample storage. */
    shared_mailbox.metadata.magic = CM55_DATALOG_MAGIC;
    __DMB();
    cache_clean(&shared_mailbox.metadata, sizeof(shared_mailbox.metadata));
}

bool cm55_datalog_producer_publish(uint32_t timestamp_ms)
{
    uint16_t holding[GATEWAY_IO_HOLDING_COUNT];
    uint16_t input[GATEWAY_IO_INPUT_COUNT];
    uint16_t coils;
    uint16_t discrete_inputs;
    uint16_t mks_online_mask;
    uint16_t mks_speed_valid_mask;
    uint16_t mks_position_age_ms[3];
    uint16_t mks_speed_age_ms[3];
    int32_t mks_actual_counts[3];
    int16_t mks_speed_rpm[3];
    gateway_io_map_tag_snapshot_t tag;
    uint32_t write_index;
    uint32_t next_index;
    cm55_datalog_sample_t sample;

    publish_attempt_count++;
    if (!gateway_io_map_snapshot_datalog_with_tags(
            holding, GATEWAY_IO_HOLDING_COUNT,
            input, GATEWAY_IO_INPUT_COUNT, &coils, &discrete_inputs,
            mks_actual_counts, mks_speed_rpm, mks_position_age_ms,
            mks_speed_age_ms, &mks_online_mask, &mks_speed_valid_mask,
            &tag)) {
        snapshot_busy_count++;
        return false;
    }
    snapshot_ok_count++;

    memset(&sample, 0, sizeof(sample));
    sample.sequence = ++next_sequence;
    sample.timestamp_ms = timestamp_ms;
    sample.flags = 0U;
    sample.di_bits = discrete_inputs;
    sample.do_bits = coils;
    sample.valid_mask = CM55_DATALOG_VALID_DIGITAL;
    sample.i2c_ready_mask = input[79U];
    sample.plc_age_ms = input[82U];
    if (sample.plc_age_ms >= GATEWAY_PLC_TIMEOUT_MS)
        sample.flags |= CM55_DATALOG_FLAG_PLC_TIMED_OUT;
    if (input[81U] != 0U)
        sample.flags |= CM55_DATALOG_FLAG_GATEWAY_FAULT;

    sample.motion_command_sequence =
        holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR];
    sample.motion_accepted_sequence =
        input[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR];
    sample.motion_command_code = holding[GATEWAY_MOTION_COMMAND_CODE_HR];
    sample.motion_state = input[GATEWAY_MOTION_STATE_IR];
    sample.motion_fault = input[GATEWAY_MOTION_FAULT_IR];
    sample.motion_axis_mask = holding[GATEWAY_MOTION_AXIS_MASK_HR] & 0x0007U;
    sample.motion_common_speed_rpm =
        holding[GATEWAY_MOTION_SPEED_RPM_HR];
    sample.motion_acceleration =
        holding[GATEWAY_MOTION_ACCELERATION_HR];
    sample.motion_active_command = input[GATEWAY_MOTION_ACTIVE_COMMAND_IR];
    sample.motion_command_valid =
        (sample.motion_command_sequence != 0U &&
         sample.motion_command_sequence == sample.motion_accepted_sequence &&
         sample.motion_command_code != 0U) ? 1U : 0U;
    if (sample.motion_command_valid != 0U)
        sample.valid_mask |= (uint16_t)CM55_DATALOG_VALID_MOTION;
    for (uint32_t axis = 0U; axis < 3U; ++axis) {
        const uint32_t target_offset =
            GATEWAY_MOTION_J1_TARGET_HR + (axis * 2U);
        const uint32_t speed_offset =
            GATEWAY_MOTION_SPEED_AXIS1_HR + axis;
        sample.motion_target_counts[axis] =
            read_i32(holding, target_offset);
        sample.motion_axis_speed_rpm[axis] =
            holding[speed_offset] != 0U ? holding[speed_offset] :
                                         sample.motion_common_speed_rpm;
        sample.motion_status_age_ms[axis] =
            input[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR + axis];
    }

    for (uint32_t channel = 0U; channel < 4U; ++channel) {
        sample.ai_raw[channel] = input[channel];
        sample.ai_engineering[channel] = read_u32(input, 16U + 2U * channel);
        sample.ai_status[channel] = input[64U + channel];
        sample.ai_age_ms[channel] = input[83U + channel];
        if ((sample.ai_status[channel] & (STATUS_VALID | STATUS_STALE)) ==
            STATUS_VALID)
            sample.valid_mask |= (uint16_t)CM55_DATALOG_VALID_AI(channel);
    }
    for (uint32_t channel = 0U; channel < 3U; ++channel) {
        sample.ina_current_ua[channel] = read_i32(input, 32U + 2U * channel);
        sample.ina_bus_mv[channel] = input[38U + channel];
        sample.ina_power_uw[channel] = read_u32(input, 41U + 2U * channel);
        sample.ina_status[channel] = input[68U + channel];
        sample.ina_age_ms[channel] = input[87U + channel];
        if ((sample.ina_status[channel] &
             (STATUS_VALID | STATUS_CALIBRATED | STATUS_STALE |
              STATUS_OVERRANGE)) == (STATUS_VALID | STATUS_CALIBRATED))
            sample.valid_mask |= (uint16_t)CM55_DATALOG_VALID_INA(channel);

        sample.mks_position[channel] = mks_actual_counts[channel];
        sample.mks_speed[channel] = mks_speed_rpm[channel];
        sample.mks_position_age_ms[channel] = mks_position_age_ms[channel];
        sample.mks_speed_age_ms[channel] = mks_speed_age_ms[channel];
        if ((mks_online_mask & (uint16_t)(1U << channel)) != 0U &&
            mks_position_age_ms[channel] < CM55_DATALOG_MKS_MAX_AGE_MS)
            sample.valid_mask |=
                (uint16_t)CM55_DATALOG_VALID_MKS(channel);
        if ((mks_speed_valid_mask & (uint16_t)(1U << channel)) != 0U)
            sample.mks_speed_valid_mask |= (uint16_t)(1U << channel);
    }
    sample.mks_online_mask = mks_online_mask;
    sample.tag_session_id = tag.session_id;
    sample.tag_trial_id = tag.trial_id;
    sample.tag_mass_mg = tag.mass_mg;
    sample.tag_timestamp_ms = tag.timestamp_ms;
    sample.tag_revision = tag.revision;
    sample.tag_phase = tag.phase;
    sample.tag_flags = tag.flags;
    sample.tag_schema = tag.schema_version;

    cache_invalidate(&shared_mailbox.consumer,
                     sizeof(shared_mailbox.consumer));
    write_index = shared_mailbox.producer.write_index;
    next_index = (write_index + 1U) % CM55_DATALOG_SHARED_CAPACITY;
    if (next_index == shared_mailbox.consumer.read_index) {
        shared_mailbox.producer.dropped_count++;
        cache_clean(&shared_mailbox.producer,
                    sizeof(shared_mailbox.producer));
        return false;
    }

    shared_mailbox.samples[write_index] = sample;
    cache_clean(&shared_mailbox.samples[write_index], sizeof(sample));
    __DMB();
    shared_mailbox.producer.write_index = next_index;
    shared_mailbox.producer.produced_count++;
    shared_mailbox.producer.last_timestamp_ms = timestamp_ms;
    shared_mailbox.producer.last_sequence = sample.sequence;
    cache_clean(&shared_mailbox.producer, sizeof(shared_mailbox.producer));
    publish_ok_count++;
    return true;
}

uint32_t cm55_datalog_producer_dropped(void)
{
    return shared_mailbox.producer.dropped_count;
}

void cm55_datalog_producer_report(void)
{
    volatile const cm55_usb_diag_t *const usb_diag =
        (volatile const cm55_usb_diag_t *)CM55_USB_DIAG_ADDRESS;
    cache_invalidate(&shared_mailbox.consumer,
                     sizeof(shared_mailbox.consumer));
    cache_invalidate((const void *)usb_diag, CM55_USB_DIAG_BYTES);
    printf("[DATALOG] magic=0x%08lX schema=%lu size=%lu cap=%lu produced=%lu seq=%lu dropped=%lu consumed=%lu read=%lu write=%lu last=%lu try=%lu snap_ok=%lu snap_busy=%lu pub_ok=%lu\r\n",
           (unsigned long)shared_mailbox.metadata.magic,
           (unsigned long)shared_mailbox.metadata.schema_version,
           (unsigned long)shared_mailbox.metadata.sample_size,
           (unsigned long)shared_mailbox.metadata.capacity,
           (unsigned long)shared_mailbox.producer.produced_count,
           (unsigned long)shared_mailbox.producer.last_sequence,
           (unsigned long)shared_mailbox.producer.dropped_count,
           (unsigned long)shared_mailbox.consumer.consumed_count,
           (unsigned long)shared_mailbox.consumer.read_index,
           (unsigned long)shared_mailbox.producer.write_index,
           (unsigned long)shared_mailbox.consumer.last_sequence,
           (unsigned long)publish_attempt_count,
           (unsigned long)snapshot_ok_count,
           (unsigned long)snapshot_busy_count,
           (unsigned long)publish_ok_count);
    printf("[DEEPCRAFT] diag_magic=0x%08lX source=%lu starts=%lu polls=%lu fresh=%lu empty=%lu chunks=%lu chunk_errors=%lu src_seq=%lu gaps=%lu local_overwrite=%lu source_boot=%lu source_ms=%lu valid_ina=0x%lX valid_pos=0x%lX valid_rpm=0x%lX\r\n",
           (unsigned long)usb_diag->magic,
           (unsigned long)usb_diag->live_source,
           (unsigned long)usb_diag->live_start_count,
           (unsigned long)usb_diag->live_poll_count,
           (unsigned long)usb_diag->live_fresh_frame_count,
           (unsigned long)usb_diag->live_no_frame_count,
           (unsigned long)usb_diag->live_chunks_sent,
           (unsigned long)usb_diag->live_chunk_errors,
           (unsigned long)usb_diag->live_last_source_sequence,
           (unsigned long)usb_diag->live_source_gap_frames,
           (unsigned long)usb_diag->live_local_records_overwritten,
           (unsigned long)usb_diag->live_source_boot_count,
           (unsigned long)usb_diag->live_last_source_timestamp_ms,
           (unsigned long)usb_diag->live_ina_valid_mask,
           (unsigned long)usb_diag->live_position_valid_mask,
           (unsigned long)usb_diag->live_speed_valid_mask);
}
