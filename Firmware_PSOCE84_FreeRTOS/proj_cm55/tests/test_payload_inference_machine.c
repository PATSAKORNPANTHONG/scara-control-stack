/* Native-focused checks for the CM55 payload inference state machine. */
#if defined(CM55_PAYLOAD_INFERENCE_TEST)

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "../inference/payload_inference_machine.h"

#define CHECK(condition, description) \
    do { \
        if (!(condition)) { \
            (void)fprintf(stderr, "FAIL: %s (line %d)\n", \
                          description, __LINE__); \
            return 1; \
        } \
    } while (0)

#define TEST_BOOT_ID (9U)
#define TEST_REVISION (12U)
#define TEST_SESSION_ID (0x10203040U)
#define TEST_TRIAL_ID (0x50607080U)
#define TEST_MOTION_SEQUENCE (37U)
#define TEST_PICK_SEQUENCE (1U)
#define TEST_FIRST_LIFT_SEQUENCE (2U)
#define TEST_NOMINAL_RAW_WINDOW_ROWS \
    (2U * (PAYLOAD_INFERENCE_WINDOW_SAMPLES - 1U) + 1U)

typedef struct {
    unsigned calls;
    bool input_matches;
    int32_t expected_first_ua;
    int32_t expected_step_ua;
    float mass_g;
    uint32_t duration_us;
} compute_context_t;

static void set_motion(cm55_datalog_sample_t *sample, bool done)
{
    sample->valid_mask = (uint16_t)(CM55_DATALOG_VALID_INA(2U) |
                                    CM55_DATALOG_VALID_MOTION);
    sample->motion_command_sequence = TEST_MOTION_SEQUENCE;
    sample->motion_accepted_sequence = TEST_MOTION_SEQUENCE;
    sample->motion_command_code = CM55_PAYLOAD_MOTION_MOVE_J;
    sample->motion_state = done ? CM55_PAYLOAD_MOTION_STATE_DONE : 1U;
    sample->motion_axis_mask = CM55_PAYLOAD_J3_AXIS_MASK;
    sample->motion_active_command = CM55_PAYLOAD_MOTION_MOVE_J;
    sample->motion_command_valid = 1U;
}

static void make_sample(cm55_datalog_sample_t *sample,
                        uint32_t sequence,
                        uint16_t phase)
{
    memset(sample, 0, sizeof(*sample));
    sample->sequence = sequence;
    sample->timestamp_ms = sequence * CM55_DATALOG_SAMPLE_PERIOD_MS;
    sample->tag_schema = PAYLOAD_INFERENCE_SCHEMA;
    sample->tag_revision = TEST_REVISION;
    sample->tag_session_id = TEST_SESSION_ID;
    sample->tag_trial_id = TEST_TRIAL_ID;
    sample->tag_phase = phase;
    sample->tag_flags = (uint16_t)(CM55_PAYLOAD_TAG_FLAG_CAPTURE |
                                   CM55_PAYLOAD_TAG_FLAG_INFERENCE);
    sample->ina_status[2] = 1U; /* VALID */
    sample->ina_age_ms[2] = 10U;
    if (sequence >= TEST_FIRST_LIFT_SEQUENCE) {
        sample->ina_current_ua[2] =
            250000 + (int32_t)(sequence - TEST_FIRST_LIFT_SEQUENCE) * 1000;
    }
    set_motion(sample, phase == CM55_PAYLOAD_TAG_PHASE_FINISHED);
}

static void make_sample_at(cm55_datalog_sample_t *sample,
                           uint32_t sequence,
                           uint32_t timestamp_ms,
                           uint16_t phase)
{
    make_sample(sample, sequence, phase);
    sample->timestamp_ms = timestamp_ms;
}

static void set_linear_current(cm55_datalog_sample_t *sample,
                               uint32_t anchor_timestamp_ms)
{
    const uint32_t elapsed_ms = sample->timestamp_ms - anchor_timestamp_ms;
    sample->ina_current_ua[2] = 250000 + (int32_t)elapsed_ms * 100;
}

static bool begin_inference(cm55_payload_inference_machine_t *machine,
                            cm55_datalog_sample_t *sample)
{
    cm55_payload_inference_machine_init(machine, TEST_BOOT_ID);
    make_sample(sample, TEST_PICK_SEQUENCE, CM55_PAYLOAD_TAG_PHASE_PICKING);
    return cm55_payload_inference_machine_sample(machine, sample, NULL, NULL);
}

static int compute_mass(const float input[PAYLOAD_INFERENCE_WINDOW_SAMPLES],
                        float *mass_g,
                        uint32_t *duration_us,
                        void *context)
{
    compute_context_t *state = (compute_context_t *)context;
    unsigned index;

    if (state == NULL || mass_g == NULL || duration_us == NULL) return -1;
    state->calls++;
    state->input_matches = true;
    for (index = 0U; index < PAYLOAD_INFERENCE_WINDOW_SAMPLES; ++index) {
        const int32_t expected_ua = state->expected_first_ua +
                                    (int32_t)index * state->expected_step_ua;
        const float expected_a = (float)expected_ua * 0.000001F;
        if (fabsf(input[index] - expected_a) > 0.000001F) {
            state->input_matches = false;
            break;
        }
    }
    *mass_g = state->mass_g;
    *duration_us = state->duration_us;
    return 0;
}

static int test_duration_ticks_convert_without_inventing_resolution(void)
{
    uint32_t duration_us = 99U;

    CHECK(cm55_payload_inference_duration_from_ticks(
              10U, 11U, 1000U, &duration_us) && duration_us == 1000U,
          "one 1 kHz tick is reported as exactly one millisecond");
    CHECK(cm55_payload_inference_duration_from_ticks(
              UINT32_MAX - 1U, 1U, 1000U, &duration_us) &&
              duration_us == 3000U,
          "tick subtraction remains valid across uint32 rollover");
    CHECK(!cm55_payload_inference_duration_from_ticks(
              7U, 7U, 1000U, &duration_us) && duration_us == 0U,
          "sub-tick durations remain unavailable instead of being rounded up");
    CHECK(!cm55_payload_inference_duration_from_ticks(
              1U, 2U, 0U, &duration_us) && duration_us == 0U,
          "an invalid tick rate does not produce a duration");
    CHECK(!cm55_payload_inference_duration_from_ticks(
              0U, 5000U, 1U, &duration_us) && duration_us == 0U,
          "a value outside the shared ABI range is unavailable");
    return 0;
}

static int test_v2_window_interpolates_75_points_and_waits_for_done(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    compute_context_t compute = {
        0U, false, 250000, 2000, -1.2346F, 84000U
    };
    uint32_t index;

    CHECK(PAYLOAD_INFERENCE_MODEL_VERSION == 2U &&
              PAYLOAD_INFERENCE_WINDOW_SAMPLES == 75U &&
              PAYLOAD_INFERENCE_MAX_INA_AGE_MS == 30U,
          "shared constants select model v2's 75-point and 30 ms contract");
    CHECK(sizeof(payload_inference_result_t) == 64U,
          "the shared result ABI remains unchanged");
    CHECK(begin_inference(&machine, &sample),
          "picking phase arms the inference request");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_IDLE &&
              machine.request_armed &&
              machine.result.model_version == PAYLOAD_INFERENCE_MODEL_VERSION,
          "armed request remains idle until correlated lifting begins");

    for (index = 0U; index < TEST_NOMINAL_RAW_WINDOW_ROWS; ++index) {
        make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        CHECK(cm55_payload_inference_machine_sample(
                  &machine, &sample, compute_mass, &compute),
              "each contiguous 100 Hz lifting row advances the window");
    }

    CHECK(machine.result.state == PAYLOAD_INFERENCE_WAIT_COMPLETION,
          "75 resampled points wait for correlated motion completion");
    CHECK(machine.result.sample_count == PAYLOAD_INFERENCE_WINDOW_SAMPLES,
          "the model receives exactly 75 grid points");
    CHECK(machine.result.duration_us == compute.duration_us,
          "the measured duration is retained with the pending model result");
    CHECK(machine.result.first_sequence == TEST_FIRST_LIFT_SEQUENCE &&
              machine.result.last_sequence ==
                  TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS - 1U,
          "result records source rows bracketing the 0..1480 ms grid");
    CHECK(compute.calls == 1U && compute.input_matches,
          "the callback runs once with 75 ordered INA2 amperes");
    CHECK(machine.result.mass_mg == 0,
          "computed mass remains unpublished before motion completion");

    /* Additional 100 Hz rows are still consumed while the model waits. */
    for (index = 0U; index < 4U; ++index) {
        make_sample(&sample,
                    TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        CHECK(cm55_payload_inference_machine_sample(
                  &machine, &sample, compute_mass, &compute),
              "waiting state consumes each subsequent source row");
        CHECK(machine.result.sample_count == PAYLOAD_INFERENCE_WINDOW_SAMPLES &&
                  compute.calls == 1U,
              "full window does not append past 75 or rerun the model");
    }

    make_sample(&sample,
                TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS + 4U,
                CM55_PAYLOAD_TAG_PHASE_FINISHED);
    CHECK(cm55_payload_inference_machine_sample(
              &machine, &sample, compute_mass, &compute),
          "a contiguous correlated DONE row publishes the pending result");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_VALID &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_NONE,
          "completed motion makes the inference valid");
    CHECK(machine.result.mass_mg == -1235,
          "valid inference preserves and rounds negative model output");
    CHECK(machine.result.duration_us == compute.duration_us,
          "the measured duration survives correlated motion completion");
    CHECK(compute.calls == 1U,
          "completion does not invoke the model a second time");
    return 0;
}

static int test_50hz_decimator_jitter_is_interpolated_on_exact_grid(void)
{
    static const uint32_t raw_intervals_ms[] = {15U, 15U, 10U, 10U};
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    compute_context_t compute = {
        0U, false, 250000, 2000, 4.25F, 50000U
    };
    uint32_t timestamp_ms = 1000U;
    uint32_t sequence = TEST_FIRST_LIFT_SEQUENCE;
    bool saw_20_ms_emission = false;
    bool saw_30_ms_emission = false;
    uint32_t index;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    for (index = 0U; index < 300U &&
                      machine.result.state != PAYLOAD_INFERENCE_WAIT_COMPLETION;
         ++index) {
        uint32_t before_emitted_timestamp = machine.last_50hz_timestamp_ms;

        if (index != 0U) {
            timestamp_ms += raw_intervals_ms[(index - 1U) % 4U];
            ++sequence;
        }
        make_sample_at(&sample, sequence, timestamp_ms,
                       CM55_PAYLOAD_TAG_PHASE_LIFTING);
        set_linear_current(&sample, 1000U);
        CHECK(cm55_payload_inference_machine_sample(
                  &machine, &sample, compute_mass, &compute),
              "jittered source row is consumed");

        if (machine.last_50hz_timestamp_ms != before_emitted_timestamp ||
            (index == 0U && machine.has_50hz_anchor)) {
            if (index != 0U) {
                const uint32_t emitted_delta =
                    machine.last_50hz_timestamp_ms -
                    before_emitted_timestamp;
                saw_20_ms_emission |= emitted_delta == 20U;
                saw_30_ms_emission |= emitted_delta == 30U;
            }
        }
    }

    CHECK(machine.result.state == PAYLOAD_INFERENCE_WAIT_COMPLETION &&
              machine.result.sample_count == 75U,
          "jittered source fills exactly the complete model window");
    CHECK(saw_20_ms_emission && saw_30_ms_emission,
          "the USB decimator accepts both 20 ms and 30 ms emitted intervals");
    CHECK(compute.calls == 1U && compute.input_matches,
          "linear interpolation recovers every exact 20 ms ramp value");
    CHECK(machine.grid_anchor_timestamp_ms == 1000U,
          "the first lifting row anchors the model grid");
    return 0;
}

static int test_short_motion_does_not_pad_or_infer(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    compute_context_t compute = {0U, false, 250000, 2000, 8.0F, 10U};
    uint32_t index;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    for (index = 0U; index < TEST_NOMINAL_RAW_WINDOW_ROWS - 2U; ++index) {
        make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        CHECK(cm55_payload_inference_machine_sample(
                  &machine, &sample, compute_mass, &compute),
              "short trial source rows are collected");
    }
    make_sample(&sample,
                TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS - 2U,
                CM55_PAYLOAD_TAG_PHASE_FINISHED);
    CHECK(cm55_payload_inference_machine_sample(
              &machine, &sample, compute_mass, &compute),
          "finished short trial is rejected");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ABORTED &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_SHORT,
          "fewer than 75 grid points produce SHORT abort");
    CHECK(machine.result.sample_count == PAYLOAD_INFERENCE_WINDOW_SAMPLES - 1U &&
              machine.result.mass_mg == 0 && compute.calls == 0U,
          "74 points are not padded and cannot publish a mass");
    return 0;
}

static int test_sequence_gap_fails_closed(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    make_sample_at(&sample, TEST_FIRST_LIFT_SEQUENCE, 1000U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first lifting sample anchors the window");
    make_sample_at(&sample, TEST_FIRST_LIFT_SEQUENCE + 2U, 1010U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "non-contiguous source sample is consumed as a failure");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_GAP,
          "a source sequence gap invalidates the trial");
    CHECK(machine.result.sample_count == 1U && machine.result.mass_mg == 0,
          "a source gap cannot create samples or a mass result");
    return 0;
}

static int check_source_interval(uint32_t interval_ms, bool should_accept)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    make_sample_at(&sample, TEST_FIRST_LIFT_SEQUENCE, 1000U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    set_linear_current(&sample, 1000U);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first lifting row seeds the grid");
    make_sample_at(&sample, TEST_FIRST_LIFT_SEQUENCE + 1U,
                   1000U + interval_ms, CM55_PAYLOAD_TAG_PHASE_LIFTING);
    set_linear_current(&sample, 1000U);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "second lifting row is checked against the source timing contract");
    if (should_accept) {
        CHECK(machine.result.state == PAYLOAD_INFERENCE_COLLECTING &&
                  machine.result.sample_count == 1U,
              "valid 5..15 ms source interval is decimated before another point");
        CHECK(fabsf(machine.window[0] - 0.25F) < 0.000001F,
              "a skipped raw row is not inserted into the model window");
    } else {
        CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
                  machine.result.reason == PAYLOAD_INFERENCE_REASON_GAP &&
                  machine.result.sample_count == 1U,
              "out-of-range source interval fails closed without a new point");
    }
    return 0;
}

static int test_source_interval_bounds(void)
{
    CHECK(check_source_interval(4U, false) == 0,
          "4 ms is below the source acceptance bound");
    CHECK(check_source_interval(5U, true) == 0,
          "5 ms is the inclusive lower source bound");
    CHECK(check_source_interval(9U, true) == 0,
          "9 ms source intervals are accepted");
    CHECK(check_source_interval(10U, true) == 0,
          "nominal 10 ms source intervals are accepted");
    CHECK(check_source_interval(11U, true) == 0,
          "11 ms source intervals are accepted");
    CHECK(check_source_interval(15U, true) == 0,
          "15 ms is the inclusive upper source bound");
    CHECK(check_source_interval(16U, false) == 0,
          "16 ms is above the source acceptance bound");
    return 0;
}

static int check_bad_source_pair(uint32_t second_sequence,
                                 uint32_t second_timestamp_ms,
                                 const char *description)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    make_sample_at(&sample, TEST_FIRST_LIFT_SEQUENCE, 1000U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first lifting row seeds the time grid");
    make_sample_at(&sample, second_sequence, second_timestamp_ms,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          description);
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_GAP &&
              machine.result.sample_count == 1U,
          "invalid source pair fails closed without adding a point");
    return 0;
}

static int test_duplicate_and_nonmonotonic_source_rejected(void)
{
    CHECK(check_bad_source_pair(TEST_FIRST_LIFT_SEQUENCE + 2U, 1010U,
                                "missing sequence is consumed") == 0,
          "missing source sequence is rejected");
    CHECK(check_bad_source_pair(TEST_FIRST_LIFT_SEQUENCE, 1010U,
                                "duplicate sequence is consumed") == 0,
          "duplicate source sequence is rejected");
    CHECK(check_bad_source_pair(TEST_FIRST_LIFT_SEQUENCE + 1U, 1000U,
                                "duplicate timestamp is consumed") == 0,
          "duplicate source timestamp is rejected");
    CHECK(check_bad_source_pair(TEST_FIRST_LIFT_SEQUENCE + 1U, 999U,
                                "nonmonotonic timestamp is consumed") == 0,
          "nonmonotonic source timestamp is rejected");
    return 0;
}

static int test_uint32_source_and_grid_wrap_are_contiguous(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    const uint32_t first_timestamp = UINT32_MAX - 19U;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    make_sample_at(&sample, UINT32_MAX, first_timestamp,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.ina_current_ua[2] = 250000;
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first sample near uint32 wrap starts capture");
    make_sample_at(&sample, 0U, first_timestamp + 10U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.ina_current_ua[2] = 251000;
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first 10 ms source interval is skipped by the decimator");
    make_sample_at(&sample, 1U, first_timestamp + 20U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.ina_current_ua[2] = 252000;
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "20 ms grid point after timestamp wrap is interpolated");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_COLLECTING &&
              machine.result.sample_count == 2U &&
              machine.result.first_sequence == UINT32_MAX &&
              machine.result.last_sequence == 1U,
          "sequence wrap preserves the original source identities");
    CHECK(fabsf(machine.window[0] - 0.25F) < 0.000001F &&
              fabsf(machine.window[1] - 0.252F) < 0.000001F,
          "timestamp wrap still yields exact grid-aligned current");
    return 0;
}

static int test_explicit_abort_and_stop_fail_closed(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    uint32_t index;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    for (index = 0U; index < 4U; ++index) {
        make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
              "pre-abort source row is consumed");
    }
    make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + 4U,
                CM55_PAYLOAD_TAG_PHASE_ABORTED);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "explicit aborted phase is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ABORTED &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_MOTION,
          "aborted phase terminates inference as a motion abort");
    CHECK(machine.result.sample_count == 2U && machine.result.mass_mg == 0,
          "aborted trial publishes no mass");

    CHECK(begin_inference(&machine, &sample), "new request arms before lift");
    make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "first lifting row is collected before STOP");
    make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + 1U,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.motion_active_command = CM55_PAYLOAD_MOTION_STOP;
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "STOP interruption is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ABORTED &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_MOTION &&
              machine.result.mass_mg == 0,
          "STOP retains priority and aborts the pending inference");
    return 0;
}

static int check_current_quality(uint16_t age_ms,
                                 uint16_t status,
                                 bool should_accept)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.ina_age_ms[2] = age_ms;
    sample.ina_status[2] = status;
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "INA current row is consumed through the quality gate");
    if (should_accept) {
        CHECK(machine.result.state == PAYLOAD_INFERENCE_COLLECTING &&
                  machine.result.sample_count == 1U,
              "30 ms is the inclusive fresh-current limit");
    } else {
        CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
                  machine.result.reason == PAYLOAD_INFERENCE_REASON_QUALITY,
              "stale, invalid, or overrange INA current rejects the trial");
        CHECK(machine.result.sample_count == 0U && machine.result.mass_mg == 0,
              "invalid current never enters the model window");
    }
    return 0;
}

static int test_current_quality_age_and_status_fail_closed(void)
{
    const uint16_t valid_status = 1U;
    const uint16_t overrange_status = (uint16_t)(1U | (1U << 1U));
    const uint16_t stale_status = (uint16_t)(1U | (1U << 3U));

    CHECK(check_current_quality(30U, valid_status, true) == 0,
          "current age exactly 30 ms is accepted");
    CHECK(check_current_quality(31U, valid_status, false) == 0,
          "current older than 30 ms is rejected");
    CHECK(check_current_quality(10U, stale_status, false) == 0,
          "INA stale status is rejected even with a young age");
    CHECK(check_current_quality(10U, overrange_status, false) == 0,
          "INA overrange status is rejected");
    CHECK(check_current_quality(10U, 0U, false) == 0,
          "INA invalid status is rejected");
    return 0;
}

static int fill_nominal_window(cm55_payload_inference_machine_t *machine,
                               cm55_datalog_sample_t *sample,
                               compute_context_t *compute)
{
    uint32_t index;

    if (!begin_inference(machine, sample)) return 1;
    for (index = 0U; index < TEST_NOMINAL_RAW_WINDOW_ROWS; ++index) {
        make_sample(sample, TEST_FIRST_LIFT_SEQUENCE + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        if (!cm55_payload_inference_machine_sample(
                machine, sample, compute_mass, compute))
            return 1;
    }
    return machine->result.state == PAYLOAD_INFERENCE_WAIT_COMPLETION ? 0 : 1;
}

static int test_wait_completion_keeps_source_quality_gap_and_motion_gates(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    compute_context_t compute = {0U, false, 250000, 2000, 1.0F, 100U};

    CHECK(fill_nominal_window(&machine, &sample, &compute) == 0,
          "complete grid enters wait-for-DONE state");
    make_sample(&sample,
                TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.ina_age_ms[2] = PAYLOAD_INFERENCE_MAX_INA_AGE_MS + 1U;
    CHECK(cm55_payload_inference_machine_sample(
              &machine, &sample, compute_mass, &compute),
          "stale source row during terminal wait is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_QUALITY &&
              machine.result.sample_count == 75U &&
              machine.result.mass_mg == 0,
          "stale current during wait invalidates the pending inference");

    CHECK(fill_nominal_window(&machine, &sample, &compute) == 0,
          "new complete grid enters wait-for-DONE state");
    make_sample_at(&sample,
                   TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS + 1U,
                   (TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS) *
                       CM55_DATALOG_SAMPLE_PERIOD_MS + 10U,
                   CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(
              &machine, &sample, compute_mass, &compute),
          "source sequence gap during terminal wait is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_GAP &&
              machine.result.mass_mg == 0,
          "source loss during wait invalidates the pending inference");

    CHECK(fill_nominal_window(&machine, &sample, &compute) == 0,
          "another complete grid enters wait-for-DONE state");
    make_sample(&sample,
                TEST_FIRST_LIFT_SEQUENCE + TEST_NOMINAL_RAW_WINDOW_ROWS,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    sample.motion_state = CM55_PAYLOAD_MOTION_STATE_STOPPING;
    CHECK(cm55_payload_inference_machine_sample(
              &machine, &sample, compute_mass, &compute),
          "motion interruption during terminal wait is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ABORTED &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_MOTION &&
              machine.result.mass_mg == 0,
          "motion loss during wait prevents publication");
    return 0;
}

static int test_reboot_invalidates_active_inference(void)
{
    cm55_payload_inference_machine_t machine;
    cm55_datalog_sample_t sample;
    uint32_t index;

    CHECK(begin_inference(&machine, &sample), "request arms before lift");
    for (index = 0U; index < 5U; ++index) {
        make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + index,
                    CM55_PAYLOAD_TAG_PHASE_LIFTING);
        CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
              "pre-reboot source row is consumed");
    }
    CHECK(cm55_payload_inference_machine_boot(&machine, TEST_BOOT_ID + 1U),
          "changed producer boot is detected");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.reason == PAYLOAD_INFERENCE_REASON_BOOT,
          "reboot invalidates the active trial with BOOT reason");
    CHECK(machine.result.sample_count == 3U && machine.result.mass_mg == 0,
          "reboot preserves only the three collected grid points");

    make_sample(&sample, TEST_FIRST_LIFT_SEQUENCE + 5U,
                CM55_PAYLOAD_TAG_PHASE_LIFTING);
    CHECK(cm55_payload_inference_machine_sample(&machine, &sample, NULL, NULL),
          "post-reboot row is consumed");
    CHECK(machine.result.state == PAYLOAD_INFERENCE_ERROR &&
              machine.result.sample_count == 0U && machine.result.mass_mg == 0,
          "post-reboot stream cannot resume the invalidated window");
    return 0;
}

int main(void)
{
    CHECK(test_duration_ticks_convert_without_inventing_resolution() == 0,
          "duration tick conversion scenarios pass");
    CHECK(test_v2_window_interpolates_75_points_and_waits_for_done() == 0,
          "75-point model v2 and correlated completion scenario passes");
    CHECK(test_50hz_decimator_jitter_is_interpolated_on_exact_grid() == 0,
          "50 Hz jitter interpolation scenarios pass");
    CHECK(test_short_motion_does_not_pad_or_infer() == 0,
          "short motion scenario passes");
    CHECK(test_sequence_gap_fails_closed() == 0,
          "source gap scenario passes");
    CHECK(test_source_interval_bounds() == 0,
          "100 Hz source interval bounds pass");
    CHECK(test_duplicate_and_nonmonotonic_source_rejected() == 0,
          "duplicate and nonmonotonic source checks pass");
    CHECK(test_uint32_source_and_grid_wrap_are_contiguous() == 0,
          "uint32 sequence and timestamp wrap scenario passes");
    CHECK(test_explicit_abort_and_stop_fail_closed() == 0,
          "explicit abort and STOP interruption scenarios pass");
    CHECK(test_current_quality_age_and_status_fail_closed() == 0,
          "current freshness, stale, invalid, and overrange scenarios pass");
    CHECK(test_wait_completion_keeps_source_quality_gap_and_motion_gates() == 0,
          "WAIT_COMPLETION continues source safety validation");
    CHECK(test_reboot_invalidates_active_inference() == 0,
          "reboot scenario passes");
    (void)puts("PASS: CM55 payload inference state machine v2");
    return 0;
}

#else

/* Keep firmware source discovery safe unless native tests opt in. */
typedef int cm55_payload_inference_test_build_guard_t;

#endif /* CM55_PAYLOAD_INFERENCE_TEST */
