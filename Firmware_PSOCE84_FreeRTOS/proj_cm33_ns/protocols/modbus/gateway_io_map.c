/*
 * Gateway-owned Modbus data model (Unit ID 100).
 * This accepts a PDU, so it has no MBAP, CRC, W5500 or UART dependency.
 * Example PDU "03 00 10 00 02" reads two registers from offset 16.
 */
#include "gateway_io_map.h"
#include "modbus_protocol.h"
#include "gateway_config.h"
#include "../../../shared/payload_inference_shared.h"
#include <string.h>
#if defined(GATEWAY_USE_FREERTOS)
#include "cy_pdl.h"
#endif
#if defined(GATEWAY_USE_FREERTOS)
#include "FreeRTOS.h"
#include "task.h"
#include "semphr.h"
#endif

#define HOLDING_COUNT GATEWAY_IO_HOLDING_COUNT
#define INPUT_COUNT GATEWAY_IO_INPUT_COUNT
#define INPUT_TOTAL_COUNT \
    (GATEWAY_IO_INPUT_COUNT + PAYLOAD_INFERENCE_RESULT_WORDS)
#define MOTION_CLOCK_ORDER_TOLERANCE_MS (1U)
#define MOTION_PUBLICATION_MAX_LAG_MS (700U)
#define TAG_CAPTURE_MOVE_J_COMMAND (1U)
#define TAG_CAPTURE_STOP_COMMAND (4U)
#define TAG_CAPTURE_J3_AXIS_MASK (0x0004U)
#define TAG_CAPTURE_MOTION_DONE (3U)
#define TAG_CAPTURE_MOTION_FAULT (4U)
#define TAG_CAPTURE_MOTION_STOPPING (5U)

typedef enum {
    TAG_CAPTURE_INACTIVE = 0,
    TAG_CAPTURE_ARMED,
    TAG_CAPTURE_BOUND,
    TAG_CAPTURE_TERMINAL
} tag_capture_state_t;

static uint16_t holding[HOLDING_COUNT];
static uint16_t input_regs[INPUT_COUNT];
static uint16_t motion_position_age_ms[3];
static uint16_t motion_speed_age_ms[3];
static uint16_t motion_speed_valid_mask;
static uint32_t supervisor_uptime_ms;
static uint32_t motion_age_clock_ms;
static uint32_t tag_timestamp_ms;
static tag_capture_state_t tag_capture_state;
static uint16_t tag_capture_baseline_sequence;
static uint16_t tag_capture_bound_sequence;
static uint16_t tag_capture_motion_image[GATEWAY_MOTION_COMMAND_WORDS];
static uint16_t tag_capture_auto_phase;
static uint32_t tag_capture_session_id;
static uint32_t tag_capture_trial_id;
#if defined(GATEWAY_IO_MAP_TEST)
static const payload_inference_result_t *test_payload_result;
static uint32_t test_payload_producer_boot;
#endif
#if defined(GATEWAY_IO_MAP_TEST)
static uint32_t test_kernel_tick_ms;
static bool test_kernel_tick_valid;
#endif
static uint16_t coils;
static uint16_t discrete_inputs;
static bool di_acquisition_valid;
static bool lan_relay_ready;
static uint16_t pulse_enable[3]; static uint32_t pulse_frequency[3]; static uint32_t pulse_count[3];
static uint16_t pulse_commit_sequence;
static uint16_t pwm_commit_sequence;
static uint16_t pulse1_mode;
static uint16_t pulse1_servo_width_us;
static uint16_t pwm_duty_x100[3];
static int32_t calibration_gain_ppm[8]; static int32_t calibration_offset[8];
static bool heartbeat_event;

#if defined(GATEWAY_USE_FREERTOS)
static StaticSemaphore_t map_mutex_storage;
static SemaphoreHandle_t map_mutex;

static bool map_lock(void)
{
    if (map_mutex == NULL ||
        xTaskGetSchedulerState() == taskSCHEDULER_NOT_STARTED)
        return false;
    return xSemaphoreTake(map_mutex, portMAX_DELAY) == pdTRUE;
}

/* Telemetry snapshots are best-effort. Never let a low-priority publisher
 * wait indefinitely behind a map writer if a mutex owner stalls. */
static bool map_try_lock(bool *locked)
{
    if (locked == NULL) return false;
    *locked = false;
    if (map_mutex == NULL ||
        xTaskGetSchedulerState() == taskSCHEDULER_NOT_STARTED)
        return true;
    *locked = xSemaphoreTake(map_mutex, 0U) == pdTRUE;
    return *locked;
}

static void map_unlock(bool locked)
{
    if (locked) (void)xSemaphoreGive(map_mutex);
}
#elif defined(GATEWAY_APP_LIVE_LEASE_TEST)
/* Simulate the non-recursive production mutex in the single-threaded test. */
static bool test_map_locked;
static bool map_lock(void)
{
    if (test_map_locked) return false;
    test_map_locked = true;
    return true;
}
static void map_unlock(bool locked)
{
    if (locked) test_map_locked = false;
}
static bool map_try_lock(bool *locked)
{
    *locked = map_lock();
    return *locked;
}
#else
static bool map_lock(void) { return false; }
static void map_unlock(bool locked) { (void)locked; }
static bool map_try_lock(bool *locked)
{
    if (locked == NULL) return false;
    *locked = false;
    return true;
}
#endif

static void put16(uint8_t *p, uint16_t v) { modbus_put_be16(p, v); }
static void put32(uint16_t *r, uint8_t offset, uint32_t v) { r[offset] = (uint16_t)(v >> 16U); r[offset + 1U] = (uint16_t)v; }
static void put64(uint16_t *r, uint8_t offset, uint64_t v)
{
    r[offset] = (uint16_t)(v >> 48U);
    r[offset + 1U] = (uint16_t)(v >> 32U);
    r[offset + 2U] = (uint16_t)(v >> 16U);
    r[offset + 3U] = (uint16_t)v;
}
static uint32_t get32(const uint16_t *r, uint8_t offset) { return ((uint32_t)r[offset] << 16U) | r[offset + 1U]; }

static void payload_result_barrier(void)
{
#if !defined(GATEWAY_USE_FREERTOS)
    __atomic_signal_fence(__ATOMIC_SEQ_CST);
#else
    __DMB();
#endif
}

static void payload_result_invalidate(const void *address, uint32_t size)
{
#if defined(GATEWAY_USE_FREERTOS) && defined(__DCACHE_PRESENT) && \
    (__DCACHE_PRESENT == 1U)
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

static bool payload_result_current_boot(uint32_t *boot_count)
{
    if (boot_count == NULL) return false;
#if defined(GATEWAY_IO_MAP_TEST)
    if (test_payload_producer_boot == 0U) return false;
    *boot_count = test_payload_producer_boot;
    return true;
#else
    volatile const cm55_datalog_mailbox_t *const mailbox =
        (volatile const cm55_datalog_mailbox_t *)
            CM55_DATALOG_SHARED_ADDRESS;

    payload_result_barrier();
    if (mailbox->metadata.magic != CM55_DATALOG_MAGIC ||
        mailbox->metadata.schema_version != CM55_DATALOG_SCHEMA_VERSION)
        return false;
    /* CM33 owns this control line and cleans it after each producer update.
     * Read it locally without invalidating a line it may be writing. */
    payload_result_barrier();
    *boot_count = mailbox->producer.boot_count;
    payload_result_barrier();
    return *boot_count != 0U;
#endif
}

static bool payload_result_copy_stable(payload_inference_result_t *result)
{
    volatile const payload_inference_result_t *shared_result;
    uint32_t generation_before;
    uint32_t generation_after;

    if (result == NULL) return false;
#if defined(GATEWAY_IO_MAP_TEST)
    if (test_payload_result == NULL) return false;
    shared_result = (volatile const payload_inference_result_t *)
        test_payload_result;
#else
    shared_result = (volatile const payload_inference_result_t *)
        PAYLOAD_INFERENCE_SHARED_ADDRESS;
#endif

    payload_result_invalidate((const void *)(uintptr_t)shared_result,
                              sizeof(*result));
    payload_result_barrier();
    generation_before = shared_result->generation;
    if (generation_before == 0U || (generation_before & 1U) != 0U)
        return false;

    memcpy(result, (const void *)(uintptr_t)shared_result, sizeof(*result));
    payload_result_barrier();
    payload_result_invalidate((const void *)(uintptr_t)shared_result,
                              sizeof(*result));
    payload_result_barrier();
    generation_after = shared_result->generation;
    return generation_before == generation_after &&
           generation_before == result->generation &&
           (generation_after & 1U) == 0U;
}

static uint16_t current_tag_phase_locked(void)
{
    return ((holding[GATEWAY_TAG_FLAGS_HR] &
             GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) != 0U &&
            tag_capture_state != TAG_CAPTURE_INACTIVE) ?
        tag_capture_auto_phase : holding[GATEWAY_TAG_PHASE_HR];
}

static void payload_result_put32(uint16_t *registers, uint16_t offset,
                                 uint32_t value)
{
    registers[offset] = (uint16_t)(value >> 16U);
    registers[offset + 1U] = (uint16_t)value;
}

static void payload_result_make_idle(uint16_t registers[PAYLOAD_INFERENCE_RESULT_WORDS],
                                     uint32_t producer_boot)
{
    memset(registers, 0,
           PAYLOAD_INFERENCE_RESULT_WORDS * sizeof(registers[0]));
    registers[0U] = PAYLOAD_INFERENCE_REGISTER_MAGIC;
    registers[1U] = PAYLOAD_INFERENCE_SCHEMA;
    registers[2U] = PAYLOAD_INFERENCE_IDLE;
    registers[4U] = PAYLOAD_INFERENCE_MODEL_VERSION;
    registers[6U] = holding[GATEWAY_TAG_REVISION_HR];
    registers[7U] = input_regs[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR];
    payload_result_put32(registers, 8U, producer_boot);
    payload_result_put32(registers, 10U,
                         get32(holding, GATEWAY_TAG_SESSION_HR));
    payload_result_put32(registers, 12U,
                         get32(holding, GATEWAY_TAG_TRIAL_HR));
}

static bool tag_capture_mailbox_retired_locked(uint16_t accepted_sequence)
{
    if (tag_capture_bound_sequence == 0U ||
        accepted_sequence != tag_capture_bound_sequence ||
        (holding[GATEWAY_TAG_FLAGS_HR] & GATEWAY_TAG_FLAG_INFERENCE) == 0U)
        return false;
    for (size_t i = 0; i < GATEWAY_MOTION_COMMAND_WORDS; ++i) {
        if (holding[GATEWAY_MOTION_COMMAND_BASE_HR + i] != 0U)
            return false;
    }
    return true;
}

static void payload_result_encode_locked(
    uint16_t registers[PAYLOAD_INFERENCE_RESULT_WORDS])
{
    payload_inference_result_t result;
    const uint16_t tag_flags = holding[GATEWAY_TAG_FLAGS_HR];
    const uint16_t accepted_sequence =
        input_regs[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR];
    const uint32_t session_id = get32(holding, GATEWAY_TAG_SESSION_HR);
    const uint32_t trial_id = get32(holding, GATEWAY_TAG_TRIAL_HR);
    uint32_t producer_boot = 0U;
    const bool producer_boot_valid =
        payload_result_current_boot(&producer_boot);

    payload_result_make_idle(registers, producer_boot);
    if ((tag_flags & (GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z |
                      GATEWAY_TAG_FLAG_INFERENCE)) !=
        (GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z | GATEWAY_TAG_FLAG_INFERENCE))
        return;
    if (!producer_boot_valid) {
        registers[3U] = PAYLOAD_INFERENCE_REASON_BOOT;
        return;
    }
    if (!payload_result_copy_stable(&result)) return;
    if (result.producer_boot != producer_boot) {
        registers[3U] = PAYLOAD_INFERENCE_REASON_BOOT;
        return;
    }

    /* A different request or motion sequence immediately hides the previous
     * result. The client sees the new current identity in an idle row. */
    if (result.tag_revision != holding[GATEWAY_TAG_REVISION_HR] ||
        result.session_id != session_id || result.trial_id != trial_id ||
        result.motion_sequence != accepted_sequence)
        return;

    registers[4U] = result.model_version;
    registers[5U] = result.sample_count;
    registers[6U] = result.tag_revision;
    registers[7U] = result.motion_sequence;
    payload_result_put32(registers, 8U, result.producer_boot);
    payload_result_put32(registers, 10U, result.session_id);
    payload_result_put32(registers, 12U, result.trial_id);
    payload_result_put32(registers, 16U, result.first_sequence);
    payload_result_put32(registers, 18U, result.last_sequence);
    payload_result_put32(registers, 20U, result.timestamp_ms);
    payload_result_put32(registers, 22U, result.duration_us);
    payload_result_put32(registers, 24U, result.generation);
    registers[2U] = (result.state <= PAYLOAD_INFERENCE_ERROR) ?
        result.state : PAYLOAD_INFERENCE_ERROR;
    registers[3U] = result.reason;

    if (result.schema != PAYLOAD_INFERENCE_SCHEMA ||
        result.model_version != PAYLOAD_INFERENCE_MODEL_VERSION ||
        result.state > PAYLOAD_INFERENCE_ERROR) {
        registers[2U] = PAYLOAD_INFERENCE_ERROR;
        registers[3U] = PAYLOAD_INFERENCE_REASON_RUNTIME;
        return;
    }
    if (result.state != PAYLOAD_INFERENCE_VALID) return;
    if (result.sample_count != PAYLOAD_INFERENCE_WINDOW_SAMPLES) {
        registers[2U] = PAYLOAD_INFERENCE_ERROR;
        registers[3U] = PAYLOAD_INFERENCE_REASON_SHORT;
        return;
    }
    if ((!tag_capture_mailbox_retired_locked(accepted_sequence) &&
         (holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR] != accepted_sequence ||
          holding[GATEWAY_MOTION_COMMAND_CODE_HR] != TAG_CAPTURE_MOVE_J_COMMAND ||
          holding[GATEWAY_MOTION_AXIS_MASK_HR] != TAG_CAPTURE_J3_AXIS_MASK)) ||
        input_regs[GATEWAY_MOTION_STATE_IR] != TAG_CAPTURE_MOTION_DONE ||
        input_regs[GATEWAY_MOTION_FAULT_IR] != 0U ||
        input_regs[GATEWAY_MOTION_ACTIVE_COMMAND_IR] ==
            TAG_CAPTURE_STOP_COMMAND ||
        current_tag_phase_locked() != GATEWAY_TAG_PHASE_FINISHED) {
        registers[2U] = PAYLOAD_INFERENCE_ERROR;
        registers[3U] = PAYLOAD_INFERENCE_REASON_MOTION;
        return;
    }

    payload_result_put32(registers, 14U, (uint32_t)result.mass_mg);
}

static void tag_capture_reset_locked(void)
{
    tag_capture_state = TAG_CAPTURE_INACTIVE;
    tag_capture_baseline_sequence = 0U;
    tag_capture_bound_sequence = 0U;
    tag_capture_auto_phase = GATEWAY_TAG_PHASE_CLEAR;
    tag_capture_session_id = 0U;
    tag_capture_trial_id = 0U;
}

static void tag_capture_set_terminal_locked(uint16_t phase)
{
    tag_capture_auto_phase = phase;
    tag_capture_state = TAG_CAPTURE_TERMINAL;
}

static void tag_capture_update_motion_locked(uint16_t accepted_sequence,
                                             uint16_t state,
                                             uint16_t active_command,
                                             uint16_t fault)
{
    const uint16_t command_sequence =
        holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR];
    const uint16_t command_code = holding[GATEWAY_MOTION_COMMAND_CODE_HR];
    const uint16_t axis_mask = holding[GATEWAY_MOTION_AXIS_MASK_HR];

    if ((holding[GATEWAY_TAG_FLAGS_HR] &
         GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) == 0U)
        return;

    if (tag_capture_state == TAG_CAPTURE_ARMED) {
        if (accepted_sequence == tag_capture_baseline_sequence) return;
        if (command_sequence != accepted_sequence ||
            command_code != TAG_CAPTURE_MOVE_J_COMMAND ||
            axis_mask != TAG_CAPTURE_J3_AXIS_MASK ||
            active_command == TAG_CAPTURE_STOP_COMMAND ||
            fault != 0U || state == TAG_CAPTURE_MOTION_FAULT ||
            state == TAG_CAPTURE_MOTION_STOPPING) {
            tag_capture_set_terminal_locked(GATEWAY_TAG_PHASE_ABORTED);
            return;
        }
        tag_capture_bound_sequence = accepted_sequence;
        memcpy(tag_capture_motion_image,
               &holding[GATEWAY_MOTION_COMMAND_BASE_HR],
               sizeof(tag_capture_motion_image));
        tag_capture_state = TAG_CAPTURE_BOUND;
        tag_capture_auto_phase = GATEWAY_TAG_PHASE_LIFTING;
    }

    if (tag_capture_state != TAG_CAPTURE_BOUND) return;
    if (accepted_sequence != tag_capture_bound_sequence ||
        (!tag_capture_mailbox_retired_locked(accepted_sequence) &&
         (command_sequence != tag_capture_bound_sequence ||
          command_code != TAG_CAPTURE_MOVE_J_COMMAND ||
          axis_mask != TAG_CAPTURE_J3_AXIS_MASK)) ||
        active_command == TAG_CAPTURE_STOP_COMMAND ||
        fault != 0U || state == TAG_CAPTURE_MOTION_FAULT ||
        state == TAG_CAPTURE_MOTION_STOPPING) {
        tag_capture_set_terminal_locked(GATEWAY_TAG_PHASE_ABORTED);
    } else if (state == TAG_CAPTURE_MOTION_DONE) {
        tag_capture_set_terminal_locked(GATEWAY_TAG_PHASE_FINISHED);
    }
}

/* A stale/unknown age is sticky until a new successful sample is published.
 * The public contract is strict: 0..699 ms is fresh; 700 ms is unavailable. */
static uint16_t advance_motion_age(uint16_t age_ms, uint32_t elapsed_ms)
{
    if (age_ms == UINT16_MAX ||
        age_ms >= GATEWAY_MOTION_FEEDBACK_MAX_AGE_MS ||
        elapsed_ms >= GATEWAY_MOTION_FEEDBACK_MAX_AGE_MS - age_ms)
        return UINT16_MAX;
    return (uint16_t)(age_ms + elapsed_ms);
}

static void update_position_feedback_age_locked(void)
{
    uint16_t worst_age_ms = 0U;
    bool all_positions_fresh = true;

    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint16_t age_ms = motion_position_age_ms[axis];
        if (age_ms == UINT16_MAX) {
            all_positions_fresh = false;
        } else if (age_ms > worst_age_ms) {
            worst_age_ms = age_ms;
        }
    }

    input_regs[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] =
        all_positions_fresh ? worst_age_ms : UINT16_MAX;
}

static void mark_motion_ages_unavailable_locked(void)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        input_regs[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR + axis] = UINT16_MAX;
        motion_position_age_ms[axis] = UINT16_MAX;
        motion_speed_age_ms[axis] = UINT16_MAX;
    }
    motion_speed_valid_mask = 0U;
    update_position_feedback_age_locked();
}

/* Ages can be advanced by the supervisor or by a read snapshot. Updating to
 * an absolute tick makes the second source idempotent when it catches up. */
static void advance_motion_ages_to_locked(uint32_t now_ms)
{
    const uint32_t elapsed_ms = now_ms - motion_age_clock_ms;

    if (elapsed_ms > INT32_MAX) {
        const uint32_t clock_lead_ms = motion_age_clock_ms - now_ms;
        if (clock_lead_ms <= MOTION_CLOCK_ORDER_TOLERANCE_MS) return;
        mark_motion_ages_unavailable_locked();
        return;
    }

    if (elapsed_ms == 0U) return;
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint8_t status_age_offset =
            (uint8_t)(GATEWAY_MOTION_STATUS_AGE_AXIS1_IR + axis);
        const uint16_t bit = (uint16_t)(1U << axis);

        input_regs[status_age_offset] = advance_motion_age(
            input_regs[status_age_offset], elapsed_ms);
        motion_position_age_ms[axis] = advance_motion_age(
            motion_position_age_ms[axis], elapsed_ms);
        motion_speed_age_ms[axis] = advance_motion_age(
            motion_speed_age_ms[axis], elapsed_ms);
        if (motion_speed_age_ms[axis] == UINT16_MAX)
            motion_speed_valid_mask &= (uint16_t)~bit;
    }
    motion_age_clock_ms = now_ms;
    update_position_feedback_age_locked();
}

static bool current_kernel_tick_ms(uint32_t *now_ms)
{
    if (now_ms == NULL) return false;
#if defined(GATEWAY_USE_FREERTOS)
    if (xTaskGetSchedulerState() != taskSCHEDULER_NOT_STARTED) {
        *now_ms = (uint32_t)xTaskGetTickCount();
        return true;
    }
#endif
#if defined(GATEWAY_IO_MAP_TEST)
    if (test_kernel_tick_valid) {
        *now_ms = test_kernel_tick_ms;
        return true;
    }
#endif
    return false;
}

static void refresh_motion_ages_from_kernel_locked(void)
{
    uint32_t now_ms;
    if (current_kernel_tick_ms(&now_ms))
        advance_motion_ages_to_locked(now_ms);
}

/* The coordinator timestamp may predate the map clock after preemption.
 * Account for bounded elapsed time; do not mark an older sample as fresh. */
static bool motion_publication_lag(uint32_t publication_ms,
                                   uint32_t *lag_ms)
{
    const uint32_t map_lead_ms = motion_age_clock_ms - publication_ms;
    if (map_lead_ms <= MOTION_PUBLICATION_MAX_LAG_MS) {
        *lag_ms = map_lead_ms;
        return true;
    }

    if ((publication_ms - motion_age_clock_ms) <=
        MOTION_CLOCK_ORDER_TOLERANCE_MS) {
        *lag_ms = 0U;
        return true;
    }
    return false;
}

static void snapshot_motion_telemetry_locked(
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask)
{
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        const uint8_t position_offset =
            (uint8_t)(GATEWAY_MOTION_J1_ACTUAL_IR + 2U * axis);
        actual_counts[axis] = (int32_t)get32(input_regs, position_offset);
        speed_rpm[axis] = (int16_t)input_regs[
            GATEWAY_MOTION_SPEED_AXIS1_IR + axis];
        position_age_ms[axis] = motion_position_age_ms[axis];
        speed_age_ms[axis] = motion_speed_age_ms[axis];
    }
    *online_mask = input_regs[GATEWAY_MOTION_ONLINE_MASK_IR] & 0x0007U;
    *speed_valid_mask = motion_speed_valid_mask & 0x0007U;
}

bool gateway_io_map_snapshot(uint16_t *holding_destination,
                             size_t holding_capacity,
                             uint16_t *input_destination,
                             size_t input_capacity,
                             uint16_t *coil_bits,
                             uint16_t *discrete_input_bits)
{
    bool locked;

    if (holding_destination == NULL || input_destination == NULL ||
        coil_bits == NULL || discrete_input_bits == NULL ||
        holding_capacity < HOLDING_COUNT || input_capacity < INPUT_COUNT)
        return false;

    locked = map_lock();
    refresh_motion_ages_from_kernel_locked();
    memcpy(holding_destination, holding, sizeof(holding));
    memcpy(input_destination, input_regs, sizeof(input_regs));
    *coil_bits = coils;
    *discrete_input_bits = discrete_inputs;
    map_unlock(locked);
    return true;
}

static bool gateway_io_map_snapshot_datalog_internal(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask,
    gateway_io_map_tag_snapshot_t *tag_snapshot);

bool gateway_io_map_snapshot_datalog(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask)
{
    return gateway_io_map_snapshot_datalog_internal(
        holding_destination, holding_capacity, input_destination,
        input_capacity, coil_bits, discrete_input_bits, actual_counts,
        speed_rpm, position_age_ms, speed_age_ms, online_mask,
        speed_valid_mask, NULL);
}

bool gateway_io_map_snapshot_datalog_with_tags(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask,
    gateway_io_map_tag_snapshot_t *tag_snapshot)
{
    if (tag_snapshot == NULL) return false;
    return gateway_io_map_snapshot_datalog_internal(
        holding_destination, holding_capacity, input_destination,
        input_capacity, coil_bits, discrete_input_bits, actual_counts,
        speed_rpm, position_age_ms, speed_age_ms, online_mask,
        speed_valid_mask, tag_snapshot);
}

static bool gateway_io_map_snapshot_datalog_internal(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask,
    gateway_io_map_tag_snapshot_t *tag_snapshot)
{
    bool locked;

    if (holding_destination == NULL || input_destination == NULL ||
        coil_bits == NULL || discrete_input_bits == NULL ||
        holding_capacity < HOLDING_COUNT || input_capacity < INPUT_COUNT ||
        actual_counts == NULL || speed_rpm == NULL ||
        position_age_ms == NULL || speed_age_ms == NULL ||
        online_mask == NULL || speed_valid_mask == NULL)
        return false;

    if (!map_try_lock(&locked)) return false;
    refresh_motion_ages_from_kernel_locked();
    memcpy(holding_destination, holding, sizeof(holding));
    memcpy(input_destination, input_regs, sizeof(input_regs));
    *coil_bits = coils;
    *discrete_input_bits = discrete_inputs;
    snapshot_motion_telemetry_locked(actual_counts, speed_rpm,
                                     position_age_ms, speed_age_ms,
                                     online_mask, speed_valid_mask);
    if (tag_snapshot != NULL) {
        /* CODESYS retires its cyclic mailbox after ACK. Preserve only the
         * accepted lift metadata in the private datalog snapshot. */
        if ((tag_capture_auto_phase == GATEWAY_TAG_PHASE_LIFTING ||
             tag_capture_auto_phase == GATEWAY_TAG_PHASE_FINISHED) &&
            tag_capture_mailbox_retired_locked(
                input_regs[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR])) {
            memcpy(&holding_destination[GATEWAY_MOTION_COMMAND_BASE_HR],
                   tag_capture_motion_image, sizeof(tag_capture_motion_image));
        }
        tag_snapshot->schema_version = holding[GATEWAY_TAG_SCHEMA_HR];
        tag_snapshot->revision = holding[GATEWAY_TAG_REVISION_HR];
        tag_snapshot->session_id =
            get32(holding, GATEWAY_TAG_SESSION_HR);
        tag_snapshot->trial_id = get32(holding, GATEWAY_TAG_TRIAL_HR);
        tag_snapshot->phase =
            ((holding[GATEWAY_TAG_FLAGS_HR] &
              GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) != 0U &&
             tag_capture_state != TAG_CAPTURE_INACTIVE) ?
                tag_capture_auto_phase : holding[GATEWAY_TAG_PHASE_HR];
        tag_snapshot->flags = holding[GATEWAY_TAG_FLAGS_HR];
        tag_snapshot->mass_mg = get32(holding, GATEWAY_TAG_MASS_MG_HR);
        tag_snapshot->timestamp_ms = tag_timestamp_ms;
    }
    map_unlock(locked);
    return true;
}

static bool exception(uint8_t function, uint8_t code, uint8_t *out, size_t cap, size_t *len)
{
    if (!out || cap < 2U || !len) return false;
    out[0] = (uint8_t)(function | 0x80U); out[1] = code; *len = 2U; return true;
}

void gateway_io_map_init(void)
{
#if defined(GATEWAY_USE_FREERTOS)
    map_mutex = xSemaphoreCreateMutexStatic(&map_mutex_storage);
    configASSERT(map_mutex != NULL);
#endif
    memset(holding, 0, sizeof(holding)); memset(input_regs, 0, sizeof(input_regs));
#if defined(GATEWAY_IO_MAP_TEST)
    test_payload_result = NULL;
    test_payload_producer_boot = 0U;
#endif
    holding[GATEWAY_TAG_SCHEMA_HR] = GATEWAY_TAG_SCHEMA_VERSION;
    coils = 0U; discrete_inputs = 0U; di_acquisition_valid = false;
    lan_relay_ready = false;
    heartbeat_event = false; memset(pulse_enable, 0, sizeof(pulse_enable));
    memset(pulse_frequency, 0, sizeof(pulse_frequency));
    memset(pulse_count, 0, sizeof(pulse_count));
    memset(pwm_duty_x100, 0, sizeof(pwm_duty_x100));
    pulse_commit_sequence = 0U; pwm_commit_sequence = 0U;
    pulse1_mode = 0U; pulse1_servo_width_us = 0U;
    memset(motion_position_age_ms, 0xFF, sizeof(motion_position_age_ms));
    memset(motion_speed_age_ms, 0xFF, sizeof(motion_speed_age_ms));
    motion_speed_valid_mask = 0U;
    supervisor_uptime_ms = 0U;
    motion_age_clock_ms = 0U;
    tag_timestamp_ms = 0U;
    tag_capture_reset_locked();
#if defined(GATEWAY_IO_MAP_TEST)
    test_kernel_tick_ms = 0U;
    test_kernel_tick_valid = false;
#endif
    for (uint8_t i = 0U; i < 8U; ++i) calibration_gain_ppm[i] = 1000000;
    memset(calibration_offset, 0, sizeof(calibration_offset));
    input_regs[GATEWAY_DI_STATUS_IR] = GATEWAY_STATUS_STALE;
    input_regs[GATEWAY_DI_SOURCE_SCHEMA_IR] =
        GATEWAY_DI_SOURCE_SCHEMA_VERSION;
    input_regs[80U] = GATEWAY_IO_MAP_VERSION;
    input_regs[81U] = GATEWAY_STATUS_FC04_SESSION_KEEPALIVE |
                      GATEWAY_STATUS_MASKED_DO |
                      GATEWAY_STATUS_PAYLOAD_INFERENCE;
    input_regs[83U] = 65535U; input_regs[84U] = 65535U;
    input_regs[85U] = 65535U; input_regs[86U] = 65535U;
    input_regs[87U] = 65535U; input_regs[88U] = 65535U;
    input_regs[89U] = 65535U;
    input_regs[GATEWAY_DI_SAMPLE_AGE_IR] = UINT16_MAX;
    input_regs[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR] = UINT16_MAX;
    input_regs[GATEWAY_MOTION_STATUS_AGE_AXIS2_IR] = UINT16_MAX;
    input_regs[GATEWAY_MOTION_STATUS_AGE_AXIS3_IR] = UINT16_MAX;
    input_regs[GATEWAY_MOTION_POSITION_FEEDBACK_AGE_IR] = UINT16_MAX;
}

#if defined(GATEWAY_IO_MAP_TEST)
void gateway_io_map_test_set_payload_inference_result(
    const void *result, uint32_t producer_boot)
{
    test_payload_result =
        (const payload_inference_result_t *)result;
    test_payload_producer_boot = producer_boot;
}

void gateway_io_map_test_set_kernel_tick(uint32_t now_ms)
{
    const bool locked = map_lock();
    test_kernel_tick_ms = now_ms;
    test_kernel_tick_valid = true;
    map_unlock(locked);
}

void gateway_io_map_test_set_clock(uint32_t now_ms)
{
    const bool locked = map_lock();
    supervisor_uptime_ms = now_ms;
    motion_age_clock_ms = now_ms;
    test_kernel_tick_ms = now_ms;
    test_kernel_tick_valid = true;
    map_unlock(locked);
}
#endif

void gateway_io_map_set_di(uint16_t value)
{
    const bool locked = map_lock();
    discrete_inputs = value;
    input_regs[GATEWAY_DI_MIRROR_IR] = value;
    di_acquisition_valid = false;
    /* Preserve legacy DI display semantics, but never mint SFC evidence. */
    input_regs[GATEWAY_DI_STATUS_IR] = GATEWAY_STATUS_VALID;
    input_regs[GATEWAY_DI_SAMPLE_AGE_IR] = 0U;
    input_regs[GATEWAY_DI_SOURCE_FLAGS_IR] &=
        GATEWAY_DI_SOURCE_IDENTITY_VALID;
    map_unlock(locked);
}
void gateway_io_map_set_di_boot_identity(uint64_t epoch, bool valid)
{
    const bool locked = map_lock();
    valid = valid && (epoch != 0U);

    if (valid) put64(input_regs, GATEWAY_DI_BOOT_NONCE_IR, epoch);
    else {
        input_regs[GATEWAY_DI_BOOT_NONCE_IR] = 0U;
        input_regs[GATEWAY_DI_BOOT_NONCE_IR + 1U] = 0U;
        input_regs[GATEWAY_DI_BOOT_NONCE_IR + 2U] = 0U;
        input_regs[GATEWAY_DI_BOOT_NONCE_IR + 3U] = 0U;
    }
    input_regs[GATEWAY_DI_SOURCE_FLAGS_IR] =
        valid ? GATEWAY_DI_SOURCE_IDENTITY_VALID : 0U;
    map_unlock(locked);
}
void gateway_io_map_publish_di(uint16_t value, uint32_t now_ms)
{
    const bool locked = map_lock();
    uint16_t flags = input_regs[GATEWAY_DI_SOURCE_FLAGS_IR] &
                     GATEWAY_DI_SOURCE_IDENTITY_VALID;

    discrete_inputs = value;
    input_regs[GATEWAY_DI_MIRROR_IR] = value;
    input_regs[GATEWAY_DI_STATUS_IR] = GATEWAY_STATUS_VALID;
    input_regs[GATEWAY_DI_SAMPLE_AGE_IR] = 0U;
    di_acquisition_valid = true;
    put32(input_regs, GATEWAY_DI_SAMPLE_SEQUENCE_IR,
          get32(input_regs, GATEWAY_DI_SAMPLE_SEQUENCE_IR) + 1U);
    put32(input_regs, GATEWAY_DI_ACQUISITION_TIME_IR, now_ms);
    if ((flags & GATEWAY_DI_SOURCE_IDENTITY_VALID) != 0U)
        flags |= GATEWAY_DI_SOURCE_SAMPLE_VALID;
    input_regs[GATEWAY_DI_SOURCE_FLAGS_IR] = flags;
    map_unlock(locked);
}
void gateway_io_map_mark_di_unavailable(void)
{
    const bool locked = map_lock();

    input_regs[GATEWAY_DI_STATUS_IR] = GATEWAY_STATUS_STALE;
    input_regs[GATEWAY_DI_SAMPLE_AGE_IR] = UINT16_MAX;
    di_acquisition_valid = false;
    input_regs[GATEWAY_DI_SOURCE_FLAGS_IR] &=
        GATEWAY_DI_SOURCE_IDENTITY_VALID;
    map_unlock(locked);
}
gateway_di_sample_result_t gateway_io_map_get_di_sample_during_admission(
    uint16_t *logical_inputs, uint16_t *status,
    uint32_t *acquisition_time_ms)
{
    if (logical_inputs == NULL || status == NULL ||
        acquisition_time_ms == NULL || !di_acquisition_valid)
        return GATEWAY_DI_SAMPLE_UNAVAILABLE;

    *logical_inputs = input_regs[GATEWAY_DI_MIRROR_IR];
    *status = input_regs[GATEWAY_DI_STATUS_IR];
    *acquisition_time_ms =
        get32(input_regs, GATEWAY_DI_ACQUISITION_TIME_IR);
    return GATEWAY_DI_SAMPLE_AVAILABLE;
}

gateway_di_sample_result_t gateway_io_map_try_get_di_sample(
    uint16_t *logical_inputs, uint16_t *status,
    uint32_t *acquisition_time_ms)
{
    bool locked;
    gateway_di_sample_result_t result;

    if (logical_inputs == NULL || status == NULL ||
        acquisition_time_ms == NULL)
        return GATEWAY_DI_SAMPLE_UNAVAILABLE;
    if (!map_try_lock(&locked)) return GATEWAY_DI_SAMPLE_BUSY;
    result = gateway_io_map_get_di_sample_during_admission(
        logical_inputs, status, acquisition_time_ms);
    map_unlock(locked);
    return result;
}
void gateway_io_map_set_ai_raw(uint8_t ch, uint16_t v)
{
    const bool locked = map_lock(); if (ch < 4U) input_regs[ch] = v; map_unlock(locked);
}
void gateway_io_map_set_ai_engineering(uint8_t ch, uint32_t v)
{
    const bool locked = map_lock();
    if (ch < 4U) { put32(input_regs, (uint8_t)(16U + 2U * ch), v); input_regs[64U + ch] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED; }
    map_unlock(locked);
}
void gateway_io_map_publish_ai(uint8_t ch, uint16_t raw, uint32_t engineering,
                               uint16_t status)
{
    const bool locked = map_lock();
    if (ch < 4U) {
        input_regs[ch] = raw;
        put32(input_regs, (uint8_t)(16U + 2U * ch), engineering);
        input_regs[64U + ch] = status;
        input_regs[83U + ch] = 0U;
    }
    map_unlock(locked);
}
void gateway_io_map_set_current(uint8_t ch, int32_t v)
{
    const bool locked = map_lock();
    if (ch < 3U) { put32(input_regs, (uint8_t)(32U + 2U * ch), (uint32_t)v); input_regs[68U + ch] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED; }
    map_unlock(locked);
}
void gateway_io_map_publish_ina_current(uint8_t ch, int32_t v,
                                        uint16_t status)
{
    const bool locked = map_lock();
    if (ch < 3U) {
        put32(input_regs, (uint8_t)(32U + 2U * ch), (uint32_t)v);
        input_regs[68U + ch] = status;
        input_regs[87U + ch] = 0U;
    }
    map_unlock(locked);
}
void gateway_io_map_publish_ina_aux(uint8_t ch, uint16_t bus_mv,
                                    uint32_t power_mw_x1000, uint16_t mask)
{
    const bool locked = map_lock();
    if (ch < 3U) {
        input_regs[38U + ch] = bus_mv;
        put32(input_regs, (uint8_t)(41U + 2U * ch), power_mw_x1000);
        input_regs[76U + ch] = mask;
    }
    map_unlock(locked);
}
void gateway_io_map_set_ina_bus_voltage(uint8_t ch, uint16_t v)
{
    const bool locked = map_lock(); if (ch < 3U) input_regs[38U + ch] = v; map_unlock(locked);
}
void gateway_io_map_set_ina_power(uint8_t ch, uint32_t v)
{
    const bool locked = map_lock(); if (ch < 3U) put32(input_regs, (uint8_t)(41U + 2U * ch), v); map_unlock(locked);
}
void gateway_io_map_set_ina_mask(uint8_t ch, uint16_t v)
{
    const bool locked = map_lock(); if (ch < 3U) input_regs[76U + ch] = v; map_unlock(locked);
}
void gateway_io_map_set_ao_applied(uint8_t ch, uint32_t v)
{
    const bool locked = map_lock();
    if (ch < 4U) { put32(input_regs, (uint8_t)(48U + 2U * ch), v); input_regs[72U + ch] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED; }
    map_unlock(locked);
}
void gateway_io_map_set_ao_status(uint8_t ch, uint16_t v)
{
    const bool locked = map_lock(); if (ch < 4U) input_regs[72U + ch] = v; map_unlock(locked);
}
void gateway_io_map_publish_ao(uint8_t ch, uint32_t applied, uint16_t status)
{
    const bool locked = map_lock();
    if (ch < 4U) {
        put32(input_regs, (uint8_t)(48U + 2U * ch), applied);
        input_regs[72U + ch] = status;
    }
    map_unlock(locked);
}
void gateway_io_map_set_status(uint8_t index, uint16_t v)
{
    const bool locked = map_lock(); if (index < 8U) input_regs[64U + index] = v; map_unlock(locked);
}
void gateway_io_map_set_plc_age(uint16_t age_ms)
{
    const bool locked = map_lock(); input_regs[82U] = age_ms; map_unlock(locked);
}
void gateway_io_map_set_source_age(uint8_t index, uint16_t age_ms)
{
    const bool locked = map_lock(); if (index < 8U) input_regs[83U + index] = age_ms; map_unlock(locked);
}
void gateway_io_map_tick_ages(void)
{
    const bool locked = map_lock();
    for (uint8_t i = 0U; i < 8U; ++i) if (input_regs[83U + i] != 65535U) input_regs[83U + i]++;
    map_unlock(locked);
}
void gateway_io_map_tick_1ms(uint16_t plc_age_ms)
{
    gateway_io_map_advance_time(1U, plc_age_ms);
}
void gateway_io_map_advance_time(uint32_t elapsed_ms, uint16_t plc_age_ms)
{
    const bool locked = map_lock();
    supervisor_uptime_ms += elapsed_ms;
    for (uint8_t i = 0U; i < 8U; ++i) {
        const uint32_t age = input_regs[83U + i];
        input_regs[83U + i] = elapsed_ms >= 65535U - age ?
            65535U : (uint16_t)(age + elapsed_ms);
    }
    advance_motion_ages_to_locked(supervisor_uptime_ms);
    input_regs[82U] = plc_age_ms;
    map_unlock(locked);
}
void gateway_io_map_set_gateway_status(uint16_t status)
{
    const bool locked = map_lock();
    input_regs[81U] = (uint16_t)((status &
        (uint16_t)~GATEWAY_STATUS_LAN_RELAY_READY) |
        GATEWAY_STATUS_FC04_SESSION_KEEPALIVE |
        GATEWAY_STATUS_MASKED_DO |
        GATEWAY_STATUS_PAYLOAD_INFERENCE |
        (lan_relay_ready ? GATEWAY_STATUS_LAN_RELAY_READY : 0U));
    map_unlock(locked);
}
void gateway_io_map_set_lan_relay_ready(bool ready)
{
    const bool locked = map_lock();
    lan_relay_ready = ready;
    if (ready) input_regs[81U] |= GATEWAY_STATUS_LAN_RELAY_READY;
    else input_regs[81U] &= (uint16_t)~GATEWAY_STATUS_LAN_RELAY_READY;
    map_unlock(locked);
}
void gateway_io_map_set_mks_stop_status(uint8_t success_mask, uint8_t failure_mask)
{
    const bool locked = map_lock();
    input_regs[94U] = success_mask;
    input_regs[95U] = failure_mask;
    map_unlock(locked);
}
void gateway_io_map_set_i2c_ready_mask(uint8_t ready_mask)
{
    const bool locked = map_lock();
    input_regs[79U] = (uint16_t)(ready_mask & (uint8_t)~0x02U);
    map_unlock(locked);
}
void gateway_io_map_set_boot_diagnostics(uint32_t reset_reason, uint16_t watchdog_timeout_ms)
{
    const bool locked = map_lock();
    put32(input_regs, 91U, reset_reason);
    input_regs[93U] = watchdog_timeout_ms;
    map_unlock(locked);
}
void gateway_io_map_set_bringup(uint32_t uptime_ms, uint8_t w5500_version,
                                bool listening, bool client_connected)
{
    uint16_t status = 0U;
    uint16_t command;
    const bool locked = map_lock();
    command = holding[GATEWAY_BRINGUP_COMMAND_HR];

    input_regs[GATEWAY_BRINGUP_ECHO_IR] = command;
    input_regs[GATEWAY_BRINGUP_RESPONSE_IR] =
        (uint16_t)(command ^ GATEWAY_BRINGUP_RESPONSE_XOR);
    input_regs[GATEWAY_BRINGUP_COUNTER_IR] = (uint16_t)(uptime_ms / 100U);
    input_regs[GATEWAY_BRINGUP_SIGNATURE_IR] = GATEWAY_BRINGUP_SIGNATURE;
    input_regs[GATEWAY_BRINGUP_VERSION_IR] = w5500_version;
    if (w5500_version == 0x04U) status |= GATEWAY_BRINGUP_STATUS_VERSION_OK;
    if (listening) status |= GATEWAY_BRINGUP_STATUS_LISTENING;
    if (client_connected) status |= GATEWAY_BRINGUP_STATUS_CLIENT_CONNECTED;
    input_regs[GATEWAY_BRINGUP_STATUS_IR] = status;
    map_unlock(locked);
}
bool gateway_io_map_take_heartbeat_event(void)
{
    bool event;
    const bool locked = map_lock(); event = heartbeat_event; heartbeat_event = false; map_unlock(locked); return event;
}
void gateway_io_map_set_calibration(uint8_t ch, int32_t gain_ppm, int32_t offset)
{
    const bool locked = map_lock();
    if (ch < 8U && gain_ppm > 0) { calibration_gain_ppm[ch] = gain_ppm; calibration_offset[ch] = offset; }
    map_unlock(locked);
}
uint32_t gateway_io_map_apply_calibration(uint8_t ch, uint32_t value)
{
    int64_t result;
    int32_t gain;
    int32_t offset;
    const bool locked = map_lock();
    if (ch >= 8U) { map_unlock(locked); return value; }
    gain = calibration_gain_ppm[ch];
    offset = calibration_offset[ch];
    map_unlock(locked);
    /* Take a coherent coefficient pair, then do the expensive 64-bit divide
     * outside the shared-map mutex so communication need not wait for it. */
    result = ((int64_t)value * gain) / 1000000LL + offset;
    return result < 0 ? 0U : (result > 0xFFFFFFFFLL ? 0xFFFFFFFFU : (uint32_t)result);
}
uint16_t gateway_io_map_get_coils(void)
{
    uint16_t value; const bool locked = map_lock(); value = coils; map_unlock(locked); return value;
}
void gateway_io_map_clear_do(void)
{
    const bool locked = map_lock();
    coils = 0U;
    input_regs[GATEWAY_DO_MIRROR_IR] = 0U;
    map_unlock(locked);
}

void gateway_io_map_clear_tag_metadata(void)
{
    const bool locked = map_lock();
    holding[GATEWAY_TAG_SCHEMA_HR] = GATEWAY_TAG_SCHEMA_VERSION;
    memset(&holding[GATEWAY_TAG_SESSION_HR], 0,
           (GATEWAY_TAG_LAST_HR - GATEWAY_TAG_SESSION_HR + 1U) *
               sizeof(holding[0]));
    tag_timestamp_ms = supervisor_uptime_ms;
    tag_capture_reset_locked();
    map_unlock(locked);
}
bool gateway_io_map_get_ao_command(uint8_t ch, uint16_t *value)
{
    if (!value || ch >= 4U) return false;
    const bool locked = map_lock();
    *value = holding[ch];
    map_unlock(locked);
    return true;
}
void gateway_io_map_apply_safe(void)
{
    const bool locked = map_lock();
    /* Preserve the global tag revision so a client can probe it after SAFE. */
    const uint16_t tag_revision = holding[GATEWAY_TAG_REVISION_HR];
    tag_capture_reset_locked();
    coils = 0U;
    input_regs[GATEWAY_DO_MIRROR_IR] = 0U;
    lan_relay_ready = false;
    input_regs[81U] &= (uint16_t)~GATEWAY_STATUS_LAN_RELAY_READY;
    memset(holding, 0, sizeof(holding));
    holding[GATEWAY_TAG_SCHEMA_HR] = GATEWAY_TAG_SCHEMA_VERSION;
    holding[GATEWAY_TAG_REVISION_HR] = tag_revision;
    tag_timestamp_ms = supervisor_uptime_ms;
    holding[2U] = 4000U;
    holding[3U] = 4000U;
    /* The committed pulse image is separate from the Holding-register staging
     * image, so it must be cleared explicitly on timeout. */
    memset(pulse_enable, 0, sizeof(pulse_enable));
    memset(pulse_frequency, 0, sizeof(pulse_frequency));
    memset(pulse_count, 0, sizeof(pulse_count));
    pulse1_mode = 0U;
    pulse1_servo_width_us = 0U;
    map_unlock(locked);
}
bool gateway_io_map_get_pulse(uint8_t ch, uint16_t *enable, uint32_t *frequency_hz, uint32_t *count)
{
    if (ch >= 3U || !enable || !frequency_hz || !count) return false;
    const bool locked = map_lock();
    *enable = pulse_enable[ch]; *frequency_hz = pulse_frequency[ch]; *count = pulse_count[ch];
    map_unlock(locked); return true;
}
bool gateway_io_map_get_pulse_image(uint16_t enable[3],
                                    uint32_t frequency_hz[3],
                                    uint32_t count[3])
{
    if (!enable || !frequency_hz || !count) return false;
    const bool locked = map_lock();
    memcpy(enable, pulse_enable, sizeof(pulse_enable));
    memcpy(frequency_hz, pulse_frequency, sizeof(pulse_frequency));
    memcpy(count, pulse_count, sizeof(pulse_count));
    map_unlock(locked);
    return true;
}

bool gateway_io_map_get_pulse1_servo(uint16_t *mode,
                                     uint16_t *pulse_width_us)
{
    if (!mode || !pulse_width_us) return false;
    const bool locked = map_lock();
    *mode = pulse1_mode;
    *pulse_width_us = pulse1_servo_width_us;
    map_unlock(locked);
    return true;
}

bool gateway_io_map_get_pwm_image(uint32_t frequency_hz[3],
                                  uint16_t duty_x100[3])
{
    if (!frequency_hz || !duty_x100) return false;
    const bool locked = map_lock();
    memcpy(frequency_hz, pulse_frequency, sizeof(pulse_frequency));
    memcpy(duty_x100, pwm_duty_x100, sizeof(pwm_duty_x100));
    map_unlock(locked);
    return true;
}

bool gateway_io_map_get_motion_command(gateway_motion_command_t *command)
{
    const bool locked = map_lock();
    if (command == NULL) {
        map_unlock(locked);
        return false;
    }
    command->sequence = holding[GATEWAY_MOTION_COMMAND_SEQUENCE_HR];
    command->command = holding[GATEWAY_MOTION_COMMAND_CODE_HR];
    command->acceleration = holding[GATEWAY_MOTION_ACCELERATION_HR];
    command->speed_rpm = holding[GATEWAY_MOTION_SPEED_RPM_HR];
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        command->axis_speed_rpm[axis] =
            holding[GATEWAY_MOTION_SPEED_AXIS1_HR + axis];
        if (command->axis_speed_rpm[axis] == 0U)
            command->axis_speed_rpm[axis] = command->speed_rpm;
    }
    command->target_counts[0] = (int32_t)get32(holding, GATEWAY_MOTION_J1_TARGET_HR);
    command->target_counts[1] = (int32_t)get32(holding, GATEWAY_MOTION_J2_TARGET_HR);
    command->target_counts[2] = (int32_t)get32(holding, GATEWAY_MOTION_J3_TARGET_HR);
    command->timeout_ms = get32(holding, GATEWAY_MOTION_TIMEOUT_HR);
    command->axis_mask = holding[GATEWAY_MOTION_AXIS_MASK_HR];
    map_unlock(locked);
    return true;
}

void gateway_io_map_publish_motion(uint16_t accepted_sequence,
                                   uint32_t now_ms,
                                   uint16_t state, uint16_t fault,
                                   uint16_t online_mask,
                                   const int32_t target_counts[3],
                                   const uint16_t axis_status[3],
                                   const int16_t axis_speed_rpm[3],
                                   const uint16_t position_age_ms[3],
                                   const uint16_t speed_age_ms[3],
                                   const uint16_t status_age_ms[3],
                                   uint16_t speed_valid_mask,
                                   uint16_t stop_success_mask,
                                   uint16_t stop_failure_mask,
                                   uint16_t command_age_ms,
                                   uint16_t active_command)
{
    const bool locked = map_lock();
    uint32_t publication_lag_ms = 0U;
    const bool publication_clock_valid =
        motion_publication_lag(now_ms, &publication_lag_ms);
    tag_capture_update_motion_locked(accepted_sequence, state, active_command, fault);
    input_regs[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR] = accepted_sequence;
    input_regs[GATEWAY_MOTION_STATE_IR] = state;
    input_regs[GATEWAY_MOTION_FAULT_IR] = fault;
    input_regs[GATEWAY_MOTION_ONLINE_MASK_IR] = online_mask;
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        put32(input_regs, (uint8_t)(GATEWAY_MOTION_J1_ACTUAL_IR + 2U * axis),
              (uint32_t)target_counts[axis]);
        input_regs[GATEWAY_MOTION_STATUS_AXIS1_IR + axis] = axis_status[axis];
        input_regs[GATEWAY_MOTION_SPEED_AXIS1_IR + axis] =
            (uint16_t)axis_speed_rpm[axis];
        input_regs[GATEWAY_MOTION_STATUS_AGE_AXIS1_IR + axis] =
            publication_clock_valid ?
                advance_motion_age(status_age_ms[axis], publication_lag_ms) :
                UINT16_MAX;
        motion_position_age_ms[axis] =
            publication_clock_valid ?
                advance_motion_age(position_age_ms[axis], publication_lag_ms) :
                UINT16_MAX;
        motion_speed_age_ms[axis] =
            publication_clock_valid ?
                advance_motion_age(speed_age_ms[axis], publication_lag_ms) :
                UINT16_MAX;
    }
    update_position_feedback_age_locked();
    motion_speed_valid_mask = speed_valid_mask & 0x0007U;
    for (uint8_t axis = 0U; axis < 3U; ++axis) {
        if (motion_speed_age_ms[axis] == UINT16_MAX)
            motion_speed_valid_mask &= (uint16_t)~(1U << axis);
    }
    input_regs[GATEWAY_MOTION_STOP_SUCCESS_MASK_IR] =
        stop_success_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_STOP_FAILURE_MASK_IR] =
        stop_failure_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_COMMAND_AGE_IR] = command_age_ms;
    input_regs[GATEWAY_MOTION_ACTIVE_COMMAND_IR] = active_command;
    map_unlock(locked);
}

void gateway_io_map_publish_home_config(uint16_t direction_mask,
                                       uint16_t valid_mask,
                                       uint16_t end_limit_mask,
                                       uint16_t no_limit_mask)
{
    const bool locked = map_lock();
    holding[GATEWAY_MOTION_HOME_DIRECTION_HR] = direction_mask & 0x0007U;
    holding[GATEWAY_MOTION_HOME_CONFIG_VALID_HR] = valid_mask & 0x0007U;
    holding[GATEWAY_MOTION_HOME_ENDLIMIT_HR] = end_limit_mask & 0x0007U;
    holding[GATEWAY_MOTION_HOME_NOLIMIT_HR] = no_limit_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_HOME_DIRECTION_IR] = direction_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_HOME_CONFIG_VALID_IR] = valid_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_HOME_ENDLIMIT_IR] = end_limit_mask & 0x0007U;
    input_regs[GATEWAY_MOTION_HOME_NOLIMIT_IR] = no_limit_mask & 0x0007U;
    map_unlock(locked);
}

void gateway_io_map_publish_rtu_diagnostics(uint16_t request_count,
                                            uint16_t success_count,
                                            uint16_t empty_timeout_count,
                                            uint16_t invalid_frame_count,
                                            uint16_t last_rx_length,
                                            uint16_t last_result)
{
    const bool locked = map_lock();
    input_regs[GATEWAY_RTU_REQUEST_COUNT_IR] = request_count;
    input_regs[GATEWAY_RTU_SUCCESS_COUNT_IR] = success_count;
    input_regs[GATEWAY_RTU_EMPTY_TIMEOUT_COUNT_IR] = empty_timeout_count;
    input_regs[GATEWAY_RTU_INVALID_FRAME_COUNT_IR] = invalid_frame_count;
    input_regs[GATEWAY_RTU_LAST_RX_LENGTH_IR] = last_rx_length;
    input_regs[GATEWAY_RTU_LAST_RESULT_IR] = last_result;
    map_unlock(locked);
}

void gateway_io_map_publish_baud_scan(uint16_t state, uint16_t baud_index,
                                      uint32_t result_bits)
{
    const bool locked = map_lock();
    holding[GATEWAY_BAUD_SCAN_STATE_HR] = state;
    holding[GATEWAY_BAUD_SCAN_INDEX_HR] = baud_index;
    holding[GATEWAY_BAUD_SCAN_RESULT_HI_HR] = (uint16_t)(result_bits >> 16U);
    holding[GATEWAY_BAUD_SCAN_RESULT_LO_HR] = (uint16_t)result_bits;
    map_unlock(locked);
}

static void commit_pulse(void)
{
    if (holding[47U] == pulse_commit_sequence) return;
    for (uint8_t ch = 0U; ch < 3U; ++ch) {
        pulse_enable[ch] = holding[32U + ch];
        pulse_frequency[ch] = get32(holding, (uint8_t)(35U + 2U * ch));
        pulse_count[ch] = get32(holding, (uint8_t)(41U + 2U * ch));
    }
    pulse1_mode = holding[49U];
    pulse1_servo_width_us = holding[50U];
    pulse_commit_sequence = holding[47U];
}

/* Generic Frequency + Duty command.  The two-value interface is translated
 * into the legacy atomic pulse image so old consumers remain unchanged. */
static void commit_pwm(void)
{
    if (holding[GATEWAY_PWM_COMMIT_HR] == pwm_commit_sequence) return;
    for (uint8_t ch = 0U; ch < 3U; ++ch) {
        const uint16_t base = (uint16_t)(GATEWAY_PWM_BASE_HR + 3U * ch);
        const uint32_t hz = get32(holding, (uint8_t)base);
        const uint16_t duty = holding[base + 2U];
        if (hz > 50000U || duty > 10000U) return;
        pulse_enable[ch] = hz != 0U ? 1U : 0U;
        pulse_frequency[ch] = hz;
        pulse_count[ch] = 0U;
        pwm_duty_x100[ch] = duty;
    }
    /* At 50 Hz the duty value is the servo high-time.  Convert without
     * floating point: width_us = duty(0.01%) * 1,000,000 / (50*10,000). */
    if (pulse_frequency[0] == 50U && pwm_duty_x100[0] > 0U) {
        pulse1_mode = 1U;
        pulse1_servo_width_us = (uint16_t)(((uint32_t)pwm_duty_x100[0] * 1000U + 250U) / 500U);
    } else {
        pulse1_mode = 0U;
        pulse1_servo_width_us = 0U;
    }
    pwm_commit_sequence = holding[GATEWAY_PWM_COMMIT_HR];
}

/* Validate the coherent HR32..46 image before a changed HR47 sequence can
 * make it visible to the three independent TCPWM consumers. V1 supports
 * continuous 20-50 kHz operation on every channel. */
static bool pulse_image_is_valid(const uint16_t image[19])
{
    const uint16_t pulse1_staged_mode = image[17U];
    const uint16_t servo_width_us = image[18U];

    if (pulse1_staged_mode > 1U) return false;
    for (uint8_t ch = 0U; ch < 3U; ++ch) {
        const uint16_t enable = image[ch];
        const uint32_t frequency_hz = get32(image, (uint8_t)(3U + 2U * ch));
        const uint32_t count = get32(image, (uint8_t)(9U + 2U * ch));

        if (enable > 1U) return false;
        if (ch == 0U && pulse1_staged_mode == 1U) {
            if (frequency_hz != 50U || count != 0U) return false;
            if (servo_width_us < 500U || servo_width_us > 2500U)
                return false;
            continue;
        }
        if (frequency_hz != 0U &&
            (frequency_hz < 20000U || frequency_hz > 50000U)) return false;
        if (enable != 0U && frequency_hz == 0U) return false;
        if (count != 0U) return false; /* finite count needs a hardware cascade */
    }
    return true;
}

static bool pulse_write_is_valid(uint16_t start, uint16_t count,
                                 const uint8_t *register_bytes)
{
    uint16_t image[19];
    uint16_t sequence = holding[47U];

    memcpy(image, &holding[32U], sizeof(image)); /* HR32..50 */
    for (uint16_t i = 0U; i < count; ++i) {
        const uint16_t index = (uint16_t)(start + i);
        const uint16_t value = modbus_get_be16(&register_bytes[2U * i]);
        if (index >= 32U && index <= 50U) image[index - 32U] = value;
        if (index == 47U) sequence = value;
    }
    return sequence == pulse_commit_sequence || pulse_image_is_valid(image);
}

static bool read_bits(uint8_t fn, uint16_t bits, const uint8_t *p, uint8_t *out, size_t cap, size_t *len)
{
    const uint16_t start = modbus_get_be16(p);
    const uint16_t count = modbus_get_be16(p + 2U);
    const uint16_t available_bits = fn == MODBUS_FC_READ_COILS ?
        GATEWAY_IO_DO_COUNT : 16U;
    size_t bytes;
    if (count == 0U || count > 16U) return exception(fn, MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if ((uint32_t)start + count > available_bits) return exception(fn, MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    bytes = (count + 7U) / 8U; if (cap < bytes + 2U) return false; out[0] = fn; out[1] = (uint8_t)bytes;
    memset(out + 2U, 0, bytes); for (uint16_t i = 0U; i < count; ++i) if ((bits >> (start + i)) & 1U) out[2U + i / 8U] |= (uint8_t)(1U << (i % 8U));
    *len = bytes + 2U; return true;
}

/* Validate before commit so a multi-register write is all-or-nothing. */
static bool holding_value_is_valid(uint16_t index, uint16_t value)
{
    if (index < 2U) return value <= 10000U; /* AO1..2 voltage in mV. */
    if (index < 4U) return value >= 4000U && value <= 20000U; /* AO3..4 in uA. */
    if (index >= 32U && index <= 34U) return value <= 1U;
    if (index == 49U) return value <= 1U;
    if (index == 50U)
        return value == 0U || (value >= 500U && value <= 2500U);
    if (index >= GATEWAY_PWM_BASE_HR && index < GATEWAY_PWM_COMMIT_HR)
        return ((index - GATEWAY_PWM_BASE_HR) % 3U) == 2U ? value <= 10000U : true;
    return true;
}

static bool read_registers(uint8_t fn, const uint8_t *pdu,
                           uint8_t *out, size_t cap, size_t *len)
{
    const bool holding_read = fn == MODBUS_FC_READ_HOLDING_REGISTERS;
    const uint16_t *source = holding_read ? holding : input_regs;
    const uint32_t source_count = holding_read ? HOLDING_COUNT :
                                  INPUT_TOTAL_COUNT;
    const uint16_t start = modbus_get_be16(&pdu[1]);
    const uint16_t count = modbus_get_be16(&pdu[3]);
    const size_t byte_count = (size_t)count * 2U;
    uint16_t inference_words[PAYLOAD_INFERENCE_RESULT_WORDS];

    /* The optional inference suffix is addressed independently from the
     * unchanged 125-word base image. Every individual FC04 request remains
     * within the Modbus 125-register limit. */
    if (count == 0U || count > 125U)
        return exception(fn, MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if ((uint32_t)start + count > source_count)
        return exception(fn, MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    if (cap < byte_count + 2U) return false;

    if (!holding_read &&
        (uint32_t)start + count > GATEWAY_IO_INPUT_COUNT)
        payload_result_encode_locked(inference_words);

    out[0] = fn;
    out[1] = (uint8_t)byte_count;
    for (uint16_t i = 0U; i < count; ++i) {
        const uint32_t offset = (uint32_t)start + i;
        const uint16_t value = (!holding_read &&
                                offset >= GATEWAY_IO_INPUT_COUNT) ?
            inference_words[offset - GATEWAY_IO_INPUT_COUNT] : source[offset];
        put16(&out[2U + 2U * i], value);
    }
    *len = byte_count + 2U;
    return true;
}

static bool write_single_coil(const uint8_t *pdu, uint8_t *out, size_t cap,
                              size_t *len,
                              gateway_io_map_write_admission_fn admission)
{
    const uint16_t address = modbus_get_be16(&pdu[1]);
    const uint16_t value = modbus_get_be16(&pdu[3]);
    if (address >= GATEWAY_IO_DO_COUNT)
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    if (value != 0x0000U && value != 0xFF00U)
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if (cap < 5U) return false;
    if (!lan_relay_ready)
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);
    if (admission != NULL && !admission())
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);

    if (value == 0xFF00U) coils |= (uint16_t)(1U << address);
    else coils &= (uint16_t)~(1U << address);
    input_regs[GATEWAY_DO_MIRROR_IR] = coils;
    memcpy(out, pdu, 5U); /* FC05 response echoes address and value. */
    *len = 5U;
    return true;
}

static bool write_multiple_coils(const uint8_t *pdu, size_t n,
                                 uint8_t *out, size_t cap, size_t *len,
                                 gateway_io_map_write_admission_fn admission)
{
    const uint16_t start = modbus_get_be16(&pdu[1]);
    const uint16_t count = modbus_get_be16(&pdu[3]);
    const size_t byte_count = pdu[5];
    if (count == 0U || count > 16U || byte_count != (count + 7U) / 8U ||
        n != byte_count + 6U)
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if ((uint32_t)start + count > GATEWAY_IO_DO_COUNT)
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    if (cap < 5U) return false;
    if (!lan_relay_ready)
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);
    if (admission != NULL && !admission())
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);

    for (uint16_t i = 0U; i < count; ++i) {
        if ((pdu[6U + i / 8U] & (1U << (i % 8U))) != 0U)
            coils |= (uint16_t)(1U << (start + i));
        else
            coils &= (uint16_t)~(1U << (start + i));
    }
    input_regs[GATEWAY_DO_MIRROR_IR] = coils;
    memcpy(out, pdu, 5U); /* FC0F response echoes start and quantity. */
    *len = 5U;
    return true;
}

static bool holding_address_is_writable(uint16_t start, uint16_t count)
{
    if ((uint32_t)start + count > HOLDING_COUNT) return false;
    if (start <= GATEWAY_TAG_LAST_HR &&
        (uint32_t)start + count > GATEWAY_TAG_BASE_HR)
        return false;
    if (start <= GATEWAY_MASKED_DO_VALUE_HR &&
        (uint32_t)start + count > GATEWAY_MASKED_DO_MASK_HR)
        return false;
    if (start <= GATEWAY_MOTION_HOME_NOLIMIT_HR &&
        (uint32_t)start + count > GATEWAY_MOTION_HOME_DIRECTION_HR)
        return false;
    if (start <= GATEWAY_BAUD_SCAN_RESULT_LO_HR &&
        (uint32_t)start + count > GATEWAY_BAUD_SCAN_STATE_HR)
        return false;
    /* Raw DAC offsets 16..23 are deliberately hidden in production. */
    if (!GATEWAY_COMMISSIONING_MODE && start < 24U && (uint32_t)start + count > 16U)
        return false;
    return true;
}

static bool tag_payload_is_valid(const uint8_t *payload)
{
    const uint16_t schema = modbus_get_be16(&payload[0]);
    const uint16_t revision = modbus_get_be16(&payload[2]);
    const uint32_t session_id =
        ((uint32_t)modbus_get_be16(&payload[4]) << 16U) |
        modbus_get_be16(&payload[6]);
    const uint32_t trial_id =
        ((uint32_t)modbus_get_be16(&payload[8]) << 16U) |
        modbus_get_be16(&payload[10]);
    const uint16_t phase = modbus_get_be16(&payload[12]);
    const uint16_t flags = modbus_get_be16(&payload[14]);
    const uint32_t mass_mg =
        ((uint32_t)modbus_get_be16(&payload[16]) << 16U) |
        modbus_get_be16(&payload[18]);
    const uint16_t reserved0 = modbus_get_be16(&payload[20]);
    const uint16_t reserved1 = modbus_get_be16(&payload[22]);

    if (schema != GATEWAY_TAG_SCHEMA_VERSION || revision == 0U ||
        (flags & (uint16_t)~GATEWAY_TAG_ALLOWED_FLAGS) != 0U ||
        mass_mg > GATEWAY_TAG_MAX_MASS_MG || reserved0 != 0U ||
        reserved1 != 0U)
        return false;

    if (phase == GATEWAY_TAG_PHASE_CLEAR)
        return session_id == 0U && trial_id == 0U && flags == 0U &&
               mass_mg == 0U;

    if (phase > GATEWAY_TAG_PHASE_ABORTED || session_id == 0U ||
        trial_id == 0U)
        return false;
    if ((flags & GATEWAY_TAG_FLAG_INFERENCE) != 0U &&
        (flags & GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) == 0U)
        return false;
    if ((flags & GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) != 0U &&
        phase != GATEWAY_TAG_PHASE_PICKING)
        return false;
    if ((flags & GATEWAY_TAG_FLAG_MASS_KNOWN) == 0U && mass_mg != 0U)
        return false;
    return true;
}

static bool tag_capture_arm_is_blocked(const uint8_t *payload)
{
    const uint16_t phase = modbus_get_be16(&payload[12U]);
    const uint16_t flags = modbus_get_be16(&payload[14U]);
    const uint32_t session_id =
        ((uint32_t)modbus_get_be16(&payload[4U]) << 16U) |
        modbus_get_be16(&payload[6U]);
    const uint32_t trial_id =
        ((uint32_t)modbus_get_be16(&payload[8U]) << 16U) |
        modbus_get_be16(&payload[10U]);

    if (phase != GATEWAY_TAG_PHASE_PICKING ||
        (flags & GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) == 0U)
        return false;

    if (tag_capture_state == TAG_CAPTURE_ARMED ||
        tag_capture_state == TAG_CAPTURE_BOUND)
        return true;
    if (tag_capture_state == TAG_CAPTURE_TERMINAL &&
        session_id == tag_capture_session_id &&
        trial_id == tag_capture_trial_id)
        return true;
    return false;
}

static bool write_single_register(const uint8_t *pdu,
                                  uint8_t *out, size_t cap, size_t *len,
                                  gateway_io_map_write_admission_fn admission)
{
    const uint16_t address = modbus_get_be16(&pdu[1]);
    const uint16_t value = modbus_get_be16(&pdu[3]);
    if (!holding_address_is_writable(address, 1U))
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    if (!holding_value_is_valid(address, value))
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if (address == 47U && value != pulse_commit_sequence &&
        !pulse_image_is_valid(&holding[32U]))
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if (cap < 5U) return false;
    if (admission != NULL && !admission())
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);

    if ((address == 48U || address == GATEWAY_BRINGUP_COMMAND_HR) &&
        holding[address] != value)
        heartbeat_event = true;
    holding[address] = value;
    if (address == 47U) commit_pulse();
    if (address == GATEWAY_PWM_COMMIT_HR) commit_pwm();
    memcpy(out, pdu, 5U);
    *len = 5U;
    return true;
}

static bool write_multiple_registers(const uint8_t *pdu, size_t n,
                                     uint8_t *out, size_t cap, size_t *len,
                                     gateway_io_map_write_admission_fn admission)
{
    const uint16_t start = modbus_get_be16(&pdu[1]);
    const uint16_t count = modbus_get_be16(&pdu[3]);
    const size_t byte_count = pdu[5];
    bool heartbeat_changed = false;

    if (count == 0U || count > 32U || byte_count != (size_t)count * 2U ||
        n != byte_count + 6U)
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);

    /* The metadata mailbox is one atomic, self-versioned Unit-100 payload.
     * It has no path to motion, I/O outputs, RTU forwarding, or heartbeats. */
    if (start <= GATEWAY_TAG_LAST_HR &&
        (uint32_t)start + count > GATEWAY_TAG_BASE_HR) {
        bool changed = false;
        uint16_t request_phase;
        uint16_t request_flags;
        if (start != GATEWAY_TAG_BASE_HR || count != GATEWAY_TAG_WORDS)
            return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS,
                             out, cap, len);
        if (!tag_payload_is_valid(&pdu[6U]))
            return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE,
                             out, cap, len);
        request_phase = modbus_get_be16(&pdu[18U]);
        request_flags = modbus_get_be16(&pdu[20U]);
        if (cap < 5U) return false;
        for (uint16_t i = 0U; i < GATEWAY_TAG_WORDS; ++i) {
            const uint16_t value =
                modbus_get_be16(&pdu[6U + 2U * i]);
            const uint16_t index = (uint16_t)(GATEWAY_TAG_BASE_HR + i);
            if (holding[index] != value) changed = true;
        }
        if (changed && tag_capture_arm_is_blocked(&pdu[6U]))
            return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY,
                             out, cap, len);
        if (admission != NULL && !admission())
            return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY,
                             out, cap, len);
        if (changed) {
            for (uint16_t i = 0U; i < GATEWAY_TAG_WORDS; ++i) {
                const uint16_t value =
                    modbus_get_be16(&pdu[6U + 2U * i]);
                const uint16_t index = (uint16_t)(GATEWAY_TAG_BASE_HR + i);
                holding[index] = value;
            }
            if (request_phase == GATEWAY_TAG_PHASE_PICKING &&
                (request_flags & GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z) != 0U) {
                tag_capture_state = TAG_CAPTURE_ARMED;
                tag_capture_baseline_sequence =
                    input_regs[GATEWAY_MOTION_ACCEPTED_SEQUENCE_IR];
                tag_capture_bound_sequence = 0U;
                tag_capture_auto_phase = GATEWAY_TAG_PHASE_PICKING;
                tag_capture_session_id = get32(holding,
                                               GATEWAY_TAG_SESSION_HR);
                tag_capture_trial_id = get32(holding,
                                             GATEWAY_TAG_TRIAL_HR);
            } else {
                tag_capture_reset_locked();
            }
            tag_timestamp_ms = supervisor_uptime_ms;
        }
        memcpy(out, pdu, 5U);
        *len = 5U;
        return true;
    }

    /* HR120..121 are an indivisible masked-DO operation. No FC06 or other
     * FC16 range may write any part of the extension. */
    if (start <= GATEWAY_MASKED_DO_VALUE_HR &&
        (uint32_t)start + count > GATEWAY_MASKED_DO_MASK_HR) {
        uint16_t mask;
        uint16_t value;

        if (start != GATEWAY_MASKED_DO_MASK_HR || count != 2U)
            return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS,
                             out, cap, len);
        mask = modbus_get_be16(&pdu[6U]);
        value = modbus_get_be16(&pdu[8U]);
        if (mask == 0U ||
            (mask & (uint16_t)~GATEWAY_MASKED_DO_ALLOWED_MASK) != 0U ||
            (value & (uint16_t)~mask) != 0U)
            return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE,
                             out, cap, len);
        if (cap < 5U) return false;
        if (!lan_relay_ready)
            return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY,
                             out, cap, len);
        if (admission != NULL && !admission())
            return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY,
                             out, cap, len);

        coils = (uint16_t)(((coils & (uint16_t)~mask) | value) &
                           GATEWAY_MASKED_DO_ALLOWED_MASK);
        input_regs[GATEWAY_DO_MIRROR_IR] = coils;
        holding[GATEWAY_MASKED_DO_MASK_HR] = mask;
        holding[GATEWAY_MASKED_DO_VALUE_HR] = value;
        memcpy(out, pdu, 5U);
        *len = 5U;
        return true;
    }
    if (!holding_address_is_writable(start, count))
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_ADDRESS, out, cap, len);
    if (cap < 5U) return false;

    /* Validation pass: do not modify the live output image yet. */
    for (uint16_t i = 0U; i < count; ++i) {
        const uint16_t value = modbus_get_be16(&pdu[6U + 2U * i]);
        if (!holding_value_is_valid((uint16_t)(start + i), value))
            return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    }
    if (start <= 47U && (uint32_t)start + count > 47U &&
        !pulse_write_is_valid(start, count, &pdu[6U]))
        return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
    if (admission != NULL && !admission())
        return exception(pdu[0], MODBUS_EX_SERVER_DEVICE_BUSY, out, cap, len);
    /* Commit pass: every value is valid, so the request is atomic. */
    for (uint16_t i = 0U; i < count; ++i) {
        const uint16_t index = (uint16_t)(start + i);
        const uint16_t value = modbus_get_be16(&pdu[6U + 2U * i]);
        if ((index == 48U || index == GATEWAY_BRINGUP_COMMAND_HR) &&
            holding[index] != value)
            heartbeat_changed = true;
        holding[index] = value;
    }
    if (heartbeat_changed) heartbeat_event = true;
    if (start <= 47U && (uint32_t)start + count > 47U) commit_pulse();
    if (start <= GATEWAY_PWM_COMMIT_HR &&
        (uint32_t)start + count > GATEWAY_PWM_COMMIT_HR)
        commit_pwm();
    memcpy(out, pdu, 5U);
    *len = 5U;
    return true;
}

static bool process_unlocked(const uint8_t *pdu, size_t n,
                             uint8_t *out, size_t cap, size_t *len,
                             gateway_io_map_write_admission_fn admission)
{
    if (!pdu || n < 1U || !out || !len) return false;

    switch (pdu[0]) {
    case MODBUS_FC_READ_COILS:
    case MODBUS_FC_READ_DISCRETE_INPUTS:
        if (n != 5U) break;
        return read_bits(pdu[0], pdu[0] == MODBUS_FC_READ_COILS ? coils : discrete_inputs,
                         &pdu[1], out, cap, len);
    case MODBUS_FC_READ_HOLDING_REGISTERS:
        if (n != 5U) break;
        return read_registers(pdu[0], pdu, out, cap, len);
    case MODBUS_FC_READ_INPUT_REGISTERS:
        if (n != 5U) break;
        refresh_motion_ages_from_kernel_locked();
        return read_registers(pdu[0], pdu, out, cap, len);
    case MODBUS_FC_WRITE_SINGLE_COIL:
        if (n != 5U) break;
        return write_single_coil(pdu, out, cap, len, admission);
    case MODBUS_FC_WRITE_SINGLE_REGISTER:
        if (n != 5U) break;
        return write_single_register(pdu, out, cap, len, admission);
    case MODBUS_FC_WRITE_MULTIPLE_COILS:
        if (n < 6U) break;
        return write_multiple_coils(pdu, n, out, cap, len, admission);
    case MODBUS_FC_WRITE_MULTIPLE_REGISTERS:
        if (n < 6U) break;
        return write_multiple_registers(pdu, n, out, cap, len, admission);
    default:
        return exception(pdu[0], MODBUS_EX_ILLEGAL_FUNCTION, out, cap, len);
    }
    /* A supported function with the wrong PDU length has illegal data. */
    return exception(pdu[0], MODBUS_EX_ILLEGAL_DATA_VALUE, out, cap, len);
}

bool gateway_io_map_process(const uint8_t *pdu, size_t n,
                            uint8_t *out, size_t cap, size_t *len)
{
    return gateway_io_map_process_with_admission(pdu, n, out, cap, len, NULL);
}

bool gateway_io_map_process_with_admission(
    const uint8_t *pdu, size_t n, uint8_t *out, size_t cap, size_t *len,
    gateway_io_map_write_admission_fn admission)
{
    bool processed;
    const bool locked = map_lock();
    processed = process_unlocked(pdu, n, out, cap, len, admission);
    map_unlock(locked);
    return processed;
}
