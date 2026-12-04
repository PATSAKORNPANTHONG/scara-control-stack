/* Native-focused checks for the production CM55 SCARA stream conversion. */
#if defined(CM55_SCARA_STREAM_TEST)

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "../deepcraft/cm55_scara_stream.h"
#include "cm55_datalog_shared.h"

_Static_assert(CM55_DATALOG_SCHEMA_VERSION == 4UL,
               "This stream test expects shared datalog schema v4");
_Static_assert(sizeof(cm55_datalog_sample_t) == 212U,
               "Shared schema v4 sample must be 212 bytes");
_Static_assert(CM55_SCARA_STREAM_STAGING_FEATURE_COUNT == 80U,
               "Legacy DeepCraft staging schema must remain 80 features");
_Static_assert(CM55_SCARA_STREAM_FEATURE_COUNT == 33U,
               "Compact DeepCraft stream schema v3 must contain 33 features");

#define CHECK(condition, description) \
    do { \
        if (!(condition)) { \
            (void)fprintf(stderr, "FAIL: %s (line %d)\n", \
                          description, __LINE__); \
            return 1; \
        } \
    } while (0)

static bool is_value(float actual, float expected)
{
    return fabsf(actual - expected) <= 0.00001F;
}

static void set_valid_tag(cm55_datalog_sample_t *sample)
{
    memset(sample, 0, sizeof(*sample));
    sample->tag_schema = CM55_SCARA_STREAM_TAG_SCHEMA_VERSION;
    sample->tag_revision = 7U;
    sample->tag_session_id = 0x89ABCDEFU;
    sample->tag_trial_id = 0x12345678U;
    sample->tag_mass_mg = 12345U;
    sample->tag_timestamp_ms = 0xFEDCBA98U;
    sample->tag_phase = 2U;
    sample->tag_flags = CM55_SCARA_STREAM_TAG_MASS_KNOWN;
}

int main(void)
{
    cm55_datalog_sample_t sample;
    float frame[CM55_SCARA_STREAM_STAGING_FEATURE_COUNT];
    float compact[CM55_SCARA_STREAM_FEATURE_COUNT];
    const char **labels = cm55_scara_stream_tag_labels();
    const char **feature_labels = cm55_scara_stream_feature_labels();

    CHECK(labels != NULL, "tag feature labels are available");
    CHECK(strcmp(labels[0], "Tag schema version") == 0,
          "feature 68 identifies tag schema");
    CHECK(strcmp(labels[6],
                 "Payload phase (1 armed, 2 active, 3 completed, 4 aborted; auto with flags bit 1)") == 0,
          "feature 74 documents payload phase and auto-capture meaning");
    CHECK(strstr(labels[7], "bit 0: programmed mass known") != NULL &&
              strstr(labels[7], "bit 1: auto-capture next-Z") != NULL,
          "feature 75 documents mass-known and next-Z auto-capture flags");
    CHECK(strstr(labels[8], "use only when tag flags bit 0 is set") != NULL,
          "mass label requires the known-mass flag");
    CHECK(strcmp(labels[11], "Tag metadata valid") == 0,
          "feature 79 identifies tag validity");

    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_STAGING_FEATURE_COUNT; ++index)
        frame[index] = -1234.0F;
    set_valid_tag(&sample);
    CHECK(cm55_scara_stream_tags_are_valid(&sample),
          "schema, revision, identities and in-range phase validate");
    CHECK(cm55_scara_stream_apply_tags(frame, &sample),
          "valid tag metadata converts");
    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_LEGACY_FEATURE_COUNT; ++index) {
        CHECK(frame[index] == -1234.0F,
              "tag conversion preserves all 68 legacy features");
    }
    CHECK(is_value(frame[68], 1.0F) && is_value(frame[69], 7.0F),
          "schema and revision map to indexes 68 and 69");
    CHECK(is_value(frame[70], 0xCDEFU) && is_value(frame[71], 0x89ABU),
          "session ID is split into low and high 16-bit values");
    CHECK(is_value(frame[72], 0x5678U) && is_value(frame[73], 0x1234U),
          "trial ID is split into low and high 16-bit values");
    CHECK(is_value(frame[74], 2.0F) && is_value(frame[75], 1.0F),
          "phase and flags map without changing program intent");
    CHECK(is_value(frame[76], 12.345F),
          "known mass converts from milligrams to grams");
    CHECK(is_value(frame[77], 0xBA98U) && is_value(frame[78], 0xFEDCU),
          "timestamp is split into low and high 16-bit values");
    CHECK(is_value(frame[79], 1.0F), "valid metadata emits tag-valid 1");

    sample.tag_flags = 0U;
    CHECK(cm55_scara_stream_apply_tags(frame, &sample),
          "unknown-mass tag still converts");
    CHECK(is_value(frame[75], 0.0F) && is_value(frame[76], 0.0F),
          "unknown mass is gated by flags and is not presented as a value");
    CHECK(is_value(frame[79], 1.0F),
          "missing optional mass does not invalidate otherwise valid tags");

    sample.tag_schema = 2U;
    CHECK(cm55_scara_stream_apply_tags(frame, &sample) &&
              is_value(frame[79], 0.0F),
          "unsupported tag schema is marked invalid");
    set_valid_tag(&sample);
    sample.tag_revision = 0U;
    CHECK(!cm55_scara_stream_tags_are_valid(&sample),
          "zero revision is invalid");
    set_valid_tag(&sample);
    sample.tag_session_id = 0U;
    CHECK(!cm55_scara_stream_tags_are_valid(&sample),
          "zero session ID is invalid");
    set_valid_tag(&sample);
    sample.tag_trial_id = 0U;
    CHECK(!cm55_scara_stream_tags_are_valid(&sample),
          "zero trial ID is invalid");
    set_valid_tag(&sample);
    sample.tag_phase = 0U;
    CHECK(cm55_scara_stream_apply_tags(frame, &sample) &&
              is_value(frame[79], 0.0F),
          "phase zero clear is invalid");
    set_valid_tag(&sample);
    sample.tag_phase = 5U;
    CHECK(!cm55_scara_stream_tags_are_valid(&sample),
          "phases outside 1 through 4 are invalid");

    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_STAGING_FEATURE_COUNT; ++index)
        frame[index] = 99.0F;
    CHECK(cm55_scara_stream_apply_tags(frame, NULL),
          "synthetic demo source writes invalid tag metadata");
    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_LEGACY_FEATURE_COUNT; ++index) {
        CHECK(frame[index] == 99.0F,
              "demo tag conversion preserves its original telemetry");
    }
    for (uint32_t index = CM55_SCARA_STREAM_LEGACY_FEATURE_COUNT;
         index < CM55_SCARA_STREAM_STAGING_FEATURE_COUNT; ++index) {
        CHECK(frame[index] == 0.0F,
              "demo source exposes no fabricated tag labels or values");
    }

    CHECK(feature_labels != NULL, "compact feature labels are available");
    CHECK(strcmp(feature_labels[0], "J3 current A") == 0 &&
              strcmp(feature_labels[1], "J3 command RPM") == 0 &&
              strcmp(feature_labels[7], "J3 commanded target counts") == 0,
          "compact sensor and command fields have explicit labels");
    CHECK(strcmp(feature_labels[12], "Motion axis mask") == 0 &&
              strcmp(feature_labels[21], "Tag schema version") == 0 &&
              strcmp(feature_labels[32], "Tag metadata valid") == 0,
          "compact source identity and full payload-tag range are labeled");
    CHECK(strstr(feature_labels[0], "J1") == NULL &&
              strstr(feature_labels[0], "J2") == NULL,
          "compact stream exposes no J1 or J2 sensor channels");

    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_STAGING_FEATURE_COUNT; ++index)
        frame[index] = (float)(index + 1U);
    frame[11] = 0.0F;
    frame[31] = 0.0F;
    frame[51] = 1.0F;
    CHECK(cm55_scara_stream_project_compact(compact, frame),
          "legacy 80-feature row projects to compact row");
    CHECK(is_value(compact[0], 41.0F) && is_value(compact[1], 46.0F) &&
              is_value(compact[2], 47.0F),
          "J3 current, requested RPM and acceleration are projected");
    CHECK(is_value(compact[3], 48.0F) && is_value(compact[4], 49.0F) &&
              is_value(compact[5], 50.0F) && is_value(compact[6], 51.0F),
          "requested/active command, state and fault are projected");
    CHECK(is_value(compact[7], 44.0F) && is_value(compact[8], 1.0F) &&
              is_value(compact[9], 53.0F) && is_value(compact[10], 56.0F) &&
              is_value(compact[11], 57.0F),
          "command target, selection, validity and INA age are projected");
    CHECK(is_value(compact[12], 4.0F),
          "J3-only selection emits axis mask 4");
    frame[11] = 1.0F;
    frame[31] = 1.0F;
    CHECK(cm55_scara_stream_project_compact(compact, frame) &&
              is_value(compact[12], 7.0F),
          "XYZ selection emits axis mask 7 distinct from Z-only");
    frame[55] = 0.0F;
    CHECK(cm55_scara_stream_project_compact(compact, frame) &&
              is_value(compact[7], 0.0F),
          "J3 target counts are unavailable when the command is not accepted");
    for (uint32_t index = 0U; index < 8U; ++index)
        CHECK(is_value(compact[13U + index], 61.0F + (float)index),
              "source and command identities retain their legacy values");
    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_TAG_FEATURE_COUNT; ++index)
        CHECK(is_value(compact[21U + index], frame[68U + index]),
              "all payload tag values are retained in the compact row");
    CHECK(!cm55_scara_stream_project_compact(NULL, frame) &&
              !cm55_scara_stream_project_compact(compact, NULL),
          "projection rejects null inputs");

    {
        bool has_emitted = false;
        uint32_t last_emitted_ms = 0U;
        uint32_t skipped = UINT32_MAX;

        CHECK(cm55_scara_stream_decimator_accept(
                  1000U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U,
              "first source row is eligible for a 50 Hz stream");
        CHECK(!cm55_scara_stream_decimator_accept(
                  1010U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U && last_emitted_ms == 1000U,
              "intentional 10 ms source-row decimation is not a stream gap");
        CHECK(cm55_scara_stream_decimator_accept(
                  1020U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U,
              "the next 20 ms source timestamp emits without a gap");
        CHECK(!cm55_scara_stream_decimator_accept(
                  1030U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U,
              "second intentional half-rate source row is consumed silently");
        CHECK(cm55_scara_stream_decimator_accept(
                  1040U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U,
              "50 Hz cadence continues on source timestamps");
        CHECK(cm55_scara_stream_decimator_accept(
                  1100U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 2U,
              "a 60 ms source-time jump reports two missed output frames");
    }
    {
        bool has_emitted = true;
        uint32_t last_emitted_ms = UINT32_C(0xFFFFFFF0);
        uint32_t skipped = UINT32_MAX;
        CHECK(cm55_scara_stream_decimator_accept(
                  4U, &has_emitted, &last_emitted_ms, &skipped) &&
                  skipped == 0U,
              "50 Hz decimation handles timestamp wrap");
    }

    CHECK(cm55_scara_stream_missing_source_rows(10U, 1U) == 0U,
          "normal 10 ms source cadence has no loss");
    CHECK(cm55_scara_stream_missing_source_rows(10U, 2U) == 1U,
          "sequence delta detects a missing mailbox source row");
    CHECK(cm55_scara_stream_missing_source_rows(20U, 1U) == 1U,
          "timestamp cadence detects a skipped producer source period");
    CHECK(cm55_scara_stream_missing_source_rows(30U, 1U) == 2U,
          "timestamp gaps count source-period loss independently");
    CHECK(cm55_scara_stream_missing_source_rows(10U, 3U) == 2U,
          "the larger sequence loss estimate is retained");

    (void)puts("PASS: CM55 compact projection, decimation, source-loss and tags");
    return 0;
}

#else

/* Keep firmware source discovery safe: this file contributes no test entry
 * point unless a native test build explicitly opts in. */
typedef int cm55_scara_stream_test_build_guard_t;

#endif /* CM55_SCARA_STREAM_TEST */
