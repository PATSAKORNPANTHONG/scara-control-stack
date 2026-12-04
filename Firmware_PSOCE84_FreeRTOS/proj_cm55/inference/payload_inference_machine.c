#include "payload_inference_machine.h"

#include <limits.h>
#include <math.h>
#include <string.h>

#define CM55_PAYLOAD_TAG_ALLOWED_FLAGS \
    (CM55_PAYLOAD_TAG_FLAG_MASS_KNOWN | CM55_PAYLOAD_TAG_FLAG_CAPTURE | \
     CM55_PAYLOAD_TAG_FLAG_INFERENCE)
#define CM55_PAYLOAD_STATUS_VALID (1U << 0U)
#define CM55_PAYLOAD_STATUS_OVERRANGE (1U << 1U)
#define CM55_PAYLOAD_STATUS_STALE (1U << 3U)
#define CM55_PAYLOAD_SOURCE_MIN_INTERVAL_MS (5U)
#define CM55_PAYLOAD_SOURCE_MAX_INTERVAL_MS (15U)
#define CM55_PAYLOAD_STREAM_PERIOD_MS (20U)
#define CM55_PAYLOAD_STREAM_MIN_INTERVAL_MS (15U)
#define CM55_PAYLOAD_STREAM_MAX_INTERVAL_MS (35U)

static bool same_request(const cm55_payload_inference_machine_t *machine,
                         const cm55_datalog_sample_t *sample)
{
    return machine->request_known &&
           machine->result.producer_boot == machine->producer_boot &&
           machine->result.tag_revision == sample->tag_revision &&
           machine->result.session_id == sample->tag_session_id &&
           machine->result.trial_id == sample->tag_trial_id;
}

static void reset_result(cm55_payload_inference_machine_t *machine,
                         uint16_t revision,
                         uint32_t session_id,
                         uint32_t trial_id)
{
    memset(&machine->result, 0, sizeof(machine->result));
    memset(machine->window, 0, sizeof(machine->window));
    machine->result.schema = PAYLOAD_INFERENCE_SCHEMA;
    machine->result.producer_boot = machine->producer_boot;
    machine->result.session_id = session_id;
    machine->result.trial_id = trial_id;
    machine->result.tag_revision = revision;
    machine->result.model_version = PAYLOAD_INFERENCE_MODEL_VERSION;
    machine->result.state = PAYLOAD_INFERENCE_IDLE;
    machine->pending_mass_mg = 0;
    machine->last_source_sequence = 0U;
    machine->last_source_timestamp_ms = 0U;
    machine->grid_anchor_timestamp_ms = 0U;
    machine->last_50hz_timestamp_ms = 0U;
    machine->last_50hz_current_ua = 0;
    machine->has_last_source = false;
    machine->has_50hz_anchor = false;
    machine->request_armed = false;
}

static bool set_failure(cm55_payload_inference_machine_t *machine,
                        uint16_t state,
                        uint16_t reason)
{
    const bool changed = machine->result.state != state ||
                         machine->result.reason != reason ||
                         machine->result.mass_mg != 0;
    machine->result.state = state;
    machine->result.reason = reason;
    machine->result.mass_mg = 0;
    machine->pending_mass_mg = 0;
    machine->request_armed = false;
    return changed;
}

static bool fail_error(cm55_payload_inference_machine_t *machine,
                       uint16_t reason)
{
    return set_failure(machine, PAYLOAD_INFERENCE_ERROR, reason);
}

static bool fail_aborted(cm55_payload_inference_machine_t *machine,
                         uint16_t reason)
{
    return set_failure(machine, PAYLOAD_INFERENCE_ABORTED, reason);
}

static bool row_has_valid_request(const cm55_datalog_sample_t *sample)
{
    return sample->tag_schema == PAYLOAD_INFERENCE_SCHEMA &&
           sample->tag_phase >= CM55_PAYLOAD_TAG_PHASE_PICKING &&
           sample->tag_phase <= CM55_PAYLOAD_TAG_PHASE_ABORTED &&
           sample->tag_revision != 0U && sample->tag_session_id != 0U &&
           sample->tag_trial_id != 0U;
}

static bool request_flags_are_valid(const cm55_datalog_sample_t *sample)
{
    if ((sample->tag_flags & (uint16_t)~CM55_PAYLOAD_TAG_ALLOWED_FLAGS) != 0U)
        return false;
    if ((sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_INFERENCE) != 0U &&
        (sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_CAPTURE) == 0U)
        return false;
    if ((sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_MASS_KNOWN) == 0U &&
        sample->tag_mass_mg != 0U)
        return false;
    return true;
}

static bool motion_matches(const cm55_datalog_sample_t *sample,
                           uint16_t expected_sequence)
{
    return (sample->valid_mask & CM55_DATALOG_VALID_MOTION) != 0U &&
           sample->motion_command_valid != 0U &&
           sample->motion_command_sequence != 0U &&
           sample->motion_command_sequence ==
               sample->motion_accepted_sequence &&
           sample->motion_accepted_sequence == expected_sequence &&
           sample->motion_command_code == CM55_PAYLOAD_MOTION_MOVE_J &&
           sample->motion_axis_mask == CM55_PAYLOAD_J3_AXIS_MASK &&
           sample->motion_fault == 0U &&
           sample->motion_active_command != CM55_PAYLOAD_MOTION_STOP &&
           sample->motion_state != CM55_PAYLOAD_MOTION_STATE_FAULT &&
           sample->motion_state != CM55_PAYLOAD_MOTION_STATE_STOPPING;
}

static bool current_is_valid(const cm55_datalog_sample_t *sample)
{
    return (sample->valid_mask & CM55_DATALOG_VALID_INA(2U)) != 0U &&
           sample->ina_age_ms[2] <= PAYLOAD_INFERENCE_MAX_INA_AGE_MS &&
           (sample->ina_status[2] & CM55_PAYLOAD_STATUS_VALID) != 0U &&
           (sample->ina_status[2] &
            (CM55_PAYLOAD_STATUS_OVERRANGE | CM55_PAYLOAD_STATUS_STALE)) == 0U;
}

static bool source_is_contiguous(
    const cm55_payload_inference_machine_t *machine,
    const cm55_datalog_sample_t *sample)
{
    const uint32_t sequence_delta =
        sample->sequence - machine->last_source_sequence;
    const uint32_t timestamp_delta =
        sample->timestamp_ms - machine->last_source_timestamp_ms;

    return !machine->has_last_source ||
           (sequence_delta == 1U &&
            timestamp_delta >= CM55_PAYLOAD_SOURCE_MIN_INTERVAL_MS &&
            timestamp_delta <= CM55_PAYLOAD_SOURCE_MAX_INTERVAL_MS);
}

static void remember_source(cm55_payload_inference_machine_t *machine,
                            const cm55_datalog_sample_t *sample)
{
    machine->last_source_sequence = sample->sequence;
    machine->last_source_timestamp_ms = sample->timestamp_ms;
    machine->has_last_source = true;
}

static bool result_is_terminal(const cm55_payload_inference_machine_t *machine)
{
    return machine->result.state == PAYLOAD_INFERENCE_VALID ||
           machine->result.state == PAYLOAD_INFERENCE_ABORTED ||
           machine->result.state == PAYLOAD_INFERENCE_ERROR;
}

static bool set_invalid_unidentified_request(
    cm55_payload_inference_machine_t *machine,
    const cm55_datalog_sample_t *sample)
{
    if (!same_request(machine, sample)) {
        reset_result(machine, sample->tag_revision, sample->tag_session_id,
                     sample->tag_trial_id);
        machine->request_known = true;
        machine->inference_requested = true;
        (void)fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY);
        return true;
    }
    return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY);
}

static bool start_inference(cm55_payload_inference_machine_t *machine,
                            const cm55_datalog_sample_t *sample)
{
    machine->result.state = PAYLOAD_INFERENCE_COLLECTING;
    machine->result.reason = PAYLOAD_INFERENCE_REASON_NONE;
    machine->result.motion_sequence = sample->motion_accepted_sequence;
    machine->result.sample_count = 0U;
    machine->result.first_sequence = 0U;
    machine->result.last_sequence = 0U;
    machine->result.timestamp_ms = 0U;
    machine->result.mass_mg = 0;
    machine->pending_mass_mg = 0;
    memset(machine->window, 0, sizeof(machine->window));
    machine->has_last_source = false;
    machine->has_50hz_anchor = false;
    return true;
}

static void append_model_sample(cm55_payload_inference_machine_t *machine,
                                const cm55_datalog_sample_t *source,
                                float current_a)
{
    const uint16_t index = machine->result.sample_count;
    machine->window[index] = current_a;
    if (index == 0U)
        machine->result.first_sequence = source->sequence;
    machine->result.last_sequence = source->sequence;
    machine->result.timestamp_ms = source->timestamp_ms;
    machine->result.sample_count = (uint16_t)(index + 1U);
}

/* Match the USB stream's first-row acceptance followed by >=20 ms elapsed
 * acceptance. Each accepted 50 Hz source brackets exact 20 ms model-grid
 * timestamps; only complete brackets produce model input points. */
static bool collect_resampled_current(
    cm55_payload_inference_machine_t *machine,
    const cm55_datalog_sample_t *sample)
{
    const int32_t current_ua = sample->ina_current_ua[2];
    uint32_t emitted_interval_ms;
    uint32_t left_offset_ms;
    uint32_t right_offset_ms;

    if (!machine->has_50hz_anchor) {
        machine->has_50hz_anchor = true;
        machine->grid_anchor_timestamp_ms = sample->timestamp_ms;
        machine->last_50hz_timestamp_ms = sample->timestamp_ms;
        machine->last_50hz_current_ua = current_ua;
        append_model_sample(machine, sample, (float)current_ua * 0.000001F);
        return true;
    }

    emitted_interval_ms = sample->timestamp_ms -
                          machine->last_50hz_timestamp_ms;
    if (emitted_interval_ms < CM55_PAYLOAD_STREAM_PERIOD_MS)
        return true;
    if (emitted_interval_ms < CM55_PAYLOAD_STREAM_MIN_INTERVAL_MS ||
        emitted_interval_ms > CM55_PAYLOAD_STREAM_MAX_INTERVAL_MS)
        return false;

    left_offset_ms = machine->last_50hz_timestamp_ms -
                     machine->grid_anchor_timestamp_ms;
    right_offset_ms = sample->timestamp_ms -
                      machine->grid_anchor_timestamp_ms;
    if (right_offset_ms <= left_offset_ms)
        return false;

    while (machine->result.sample_count < PAYLOAD_INFERENCE_WINDOW_SAMPLES) {
        const uint32_t index = machine->result.sample_count;
        const uint32_t target_offset_ms = index * CM55_PAYLOAD_STREAM_PERIOD_MS;
        double fraction;
        double interpolated_current_ua;

        if (target_offset_ms > right_offset_ms)
            break;
        if (target_offset_ms < left_offset_ms)
            return false;

        fraction = (double)(target_offset_ms - left_offset_ms) /
                   (double)emitted_interval_ms;
        interpolated_current_ua =
            (double)machine->last_50hz_current_ua +
            ((double)current_ua - (double)machine->last_50hz_current_ua) *
                fraction;
        append_model_sample(machine, sample,
                            (float)(interpolated_current_ua * 0.000001));
    }

    machine->last_50hz_timestamp_ms = sample->timestamp_ms;
    machine->last_50hz_current_ua = current_ua;
    return true;
}

static bool compute_result(cm55_payload_inference_machine_t *machine,
                           cm55_payload_inference_compute_fn compute,
                           void *compute_context)
{
    float mass_g = 0.0F;
    uint32_t duration_us = 0U;
    double mass_mg;
    double rounded_mass_mg;

    if (compute == NULL)
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_RUNTIME);
    if (compute(machine->window, &mass_g, &duration_us, compute_context) != 0) {
        machine->result.duration_us = duration_us;
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_RUNTIME);
    }
    machine->result.duration_us = duration_us;
    if (!isfinite(mass_g))
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_NONFINITE);

    mass_mg = (double)mass_g * 1000.0;
    if (!isfinite(mass_mg) ||
        mass_mg <= (double)INT32_MIN - 0.5 ||
        mass_mg >= (double)INT32_MAX + 0.5)
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_NONFINITE);
    rounded_mass_mg = mass_mg >= 0.0 ? mass_mg + 0.5 : mass_mg - 0.5;
    machine->pending_mass_mg = (int32_t)rounded_mass_mg;
    machine->result.state = PAYLOAD_INFERENCE_WAIT_COMPLETION;
    machine->result.reason = PAYLOAD_INFERENCE_REASON_NONE;
    machine->result.mass_mg = 0;
    return true;
}

void cm55_payload_inference_machine_init(
    cm55_payload_inference_machine_t *machine,
    uint32_t producer_boot)
{
    if (machine == NULL) return;
    memset(machine, 0, sizeof(*machine));
    machine->producer_boot = producer_boot;
    machine->result.schema = PAYLOAD_INFERENCE_SCHEMA;
    machine->result.producer_boot = producer_boot;
    machine->result.model_version = PAYLOAD_INFERENCE_MODEL_VERSION;
    machine->result.state = PAYLOAD_INFERENCE_IDLE;
}

bool cm55_payload_inference_duration_from_ticks(uint32_t start_tick,
                                                uint32_t end_tick,
                                                uint32_t tick_rate_hz,
                                                uint32_t *duration_us)
{
    const uint32_t elapsed_ticks = end_tick - start_tick;
    uint64_t elapsed_us;

    if (duration_us == NULL) return false;
    *duration_us = 0U;
    if (elapsed_ticks == 0U || tick_rate_hz == 0U) return false;

    elapsed_us = ((uint64_t)elapsed_ticks * 1000000U) / tick_rate_hz;
    if (elapsed_us == 0U || elapsed_us > UINT32_MAX) return false;

    *duration_us = (uint32_t)elapsed_us;
    return true;
}

bool cm55_payload_inference_machine_boot(
    cm55_payload_inference_machine_t *machine,
    uint32_t producer_boot)
{
    bool changed;
    if (machine == NULL || machine->producer_boot == producer_boot)
        return false;

    machine->producer_boot = producer_boot;
    if (machine->request_known && machine->inference_requested) {
        changed = fail_error(machine, PAYLOAD_INFERENCE_REASON_BOOT);
    } else {
        changed = machine->result.producer_boot != producer_boot;
        machine->result.producer_boot = producer_boot;
    }
    machine->request_armed = false;
    machine->has_last_source = false;
    return changed;
}

bool cm55_payload_inference_machine_sample(
    cm55_payload_inference_machine_t *machine,
    const cm55_datalog_sample_t *sample,
    cm55_payload_inference_compute_fn compute,
    void *compute_context)
{
    bool changed = false;
    bool valid_request;
    bool same;

    if (machine == NULL || sample == NULL) return false;

    if (sample->tag_schema == PAYLOAD_INFERENCE_SCHEMA &&
        sample->tag_phase == 0U && sample->tag_session_id == 0U &&
        sample->tag_trial_id == 0U) {
        if (machine->request_known ||
            machine->result.state != PAYLOAD_INFERENCE_IDLE) {
            reset_result(machine, 0U, 0U, 0U);
            machine->request_known = false;
            machine->inference_requested = false;
            return true;
        }
        return false;
    }

    valid_request = row_has_valid_request(sample);
    same = same_request(machine, sample);
    if (!valid_request &&
        (sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_INFERENCE) != 0U)
        return set_invalid_unidentified_request(machine, sample);

    if (!valid_request) return false;

    if (!same) {
        reset_result(machine, sample->tag_revision, sample->tag_session_id,
                     sample->tag_trial_id);
        machine->request_known = true;
        machine->inference_requested =
            (sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_INFERENCE) != 0U;
        changed = true;
    } else if (machine->inference_requested !=
               ((sample->tag_flags & CM55_PAYLOAD_TAG_FLAG_INFERENCE) != 0U)) {
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) || changed;
    }

    if (!request_flags_are_valid(sample))
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) || changed;
    if (!machine->inference_requested) return changed;
    if (result_is_terminal(machine)) return changed;

    switch (sample->tag_phase) {
    case CM55_PAYLOAD_TAG_PHASE_PICKING:
        if (machine->result.state != PAYLOAD_INFERENCE_IDLE) {
            return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_MOTION) ||
                   changed;
        }
        if (!machine->request_armed) {
            machine->request_armed = true;
            changed = true;
        }
        return changed;

    case CM55_PAYLOAD_TAG_PHASE_LIFTING:
        if (machine->result.state == PAYLOAD_INFERENCE_IDLE) {
            if (!machine->request_armed)
                return fail_error(machine, PAYLOAD_INFERENCE_REASON_GAP) ||
                       changed;
            if (!motion_matches(sample, sample->motion_accepted_sequence))
                return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_MOTION) ||
                       changed;
            changed = start_inference(machine, sample) || changed;
        } else if (machine->result.state != PAYLOAD_INFERENCE_COLLECTING &&
                   machine->result.state != PAYLOAD_INFERENCE_WAIT_COMPLETION) {
            return changed;
        }

        if (!motion_matches(sample, machine->result.motion_sequence))
            return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_MOTION) ||
                   changed;
        if (!source_is_contiguous(machine, sample))
            return fail_error(machine, PAYLOAD_INFERENCE_REASON_GAP) || changed;

        if (machine->result.state == PAYLOAD_INFERENCE_WAIT_COMPLETION) {
            if (!current_is_valid(sample))
                return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) ||
                       changed;
            remember_source(machine, sample);
            return true;
        }
        if (!current_is_valid(sample))
            return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) ||
                   changed;

        if (!collect_resampled_current(machine, sample))
            return fail_error(machine, PAYLOAD_INFERENCE_REASON_GAP) || changed;
        remember_source(machine, sample);
        if (machine->result.sample_count == PAYLOAD_INFERENCE_WINDOW_SAMPLES)
            changed = compute_result(machine, compute, compute_context) ||
                      changed;
        return true;

    case CM55_PAYLOAD_TAG_PHASE_FINISHED:
        if (machine->result.state == PAYLOAD_INFERENCE_COLLECTING ||
            machine->result.state == PAYLOAD_INFERENCE_IDLE)
            return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_SHORT) ||
                   changed;
        if (machine->result.state != PAYLOAD_INFERENCE_WAIT_COMPLETION)
            return changed;
        if (!motion_matches(sample, machine->result.motion_sequence) ||
            sample->motion_state != CM55_PAYLOAD_MOTION_STATE_DONE)
            return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_MOTION) ||
                   changed;
        if (!source_is_contiguous(machine, sample))
            return fail_error(machine, PAYLOAD_INFERENCE_REASON_GAP) || changed;
        if (!current_is_valid(sample))
            return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) ||
                   changed;
        remember_source(machine, sample);
        machine->result.state = PAYLOAD_INFERENCE_VALID;
        machine->result.reason = PAYLOAD_INFERENCE_REASON_NONE;
        machine->result.mass_mg = machine->pending_mass_mg;
        return true;

    case CM55_PAYLOAD_TAG_PHASE_ABORTED:
        return fail_aborted(machine, PAYLOAD_INFERENCE_REASON_MOTION) ||
               changed;

    default:
        return fail_error(machine, PAYLOAD_INFERENCE_REASON_QUALITY) ||
               changed;
    }
}
