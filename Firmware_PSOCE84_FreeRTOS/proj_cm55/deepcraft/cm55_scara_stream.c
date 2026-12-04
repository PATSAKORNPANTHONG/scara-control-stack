/* Pure SCARA stream tag conversion and labels, shared by firmware and host tests. */
#include "cm55_scara_stream.h"

#include <stddef.h>
#include <string.h>

_Static_assert(CM55_SCARA_STREAM_TAG_VALID_INDEX + 1U ==
                   CM55_SCARA_STREAM_STAGING_FEATURE_COUNT,
               "SCARA stream tag feature indexes changed");
_Static_assert(CM55_SCARA_STREAM_TAG_SCHEMA_INDEX ==
                   CM55_SCARA_STREAM_LEGACY_FEATURE_COUNT,
               "SCARA stream tag metadata must follow the 68 legacy features");
_Static_assert(CM55_SCARA_STREAM_FEATURE_COUNT == 21U +
                   CM55_SCARA_STREAM_TAG_FEATURE_COUNT,
               "Compact stream output indexes changed");

static const char *tag_feature_labels[CM55_SCARA_STREAM_TAG_FEATURE_COUNT] = {
    "Tag schema version",
    "Tag revision",
    "Tag session ID low 16",
    "Tag session ID high 16",
    "Tag trial ID low 16",
    "Tag trial ID high 16",
    "Payload phase (1 armed, 2 active, 3 completed, 4 aborted; auto with flags bit 1)",
    "Tag flags (bit 0: programmed mass known, bit 1: auto-capture next-Z)",
    "Programmed part mass g (use only when tag flags bit 0 is set)",
    "Tag timestamp ms low 16",
    "Tag timestamp ms high 16",
    "Tag metadata valid"
};

static const char *compact_feature_labels[CM55_SCARA_STREAM_FEATURE_COUNT] = {
    "J3 current A",
    "J3 command RPM",
    "J3 acceleration request",
    "J3 requested command code",
    "J3 active command code",
    "J3 motion state",
    "J3 motion fault mask",
    "J3 commanded target counts",
    "J3 command axis selected",
    "J3 current valid",
    "J3 command valid",
    "J3 INA age ms",
    "Motion axis mask",
    "Source sequence low 16",
    "Source sequence high 16",
    "Source timestamp ms low 16",
    "Source timestamp ms high 16",
    "Source boot generation low 16",
    "Source boot generation high 16",
    "Command sequence",
    "Accepted command sequence"
};

bool cm55_scara_stream_tags_are_valid(const cm55_datalog_sample_t *sample)
{
    return sample != NULL &&
           sample->tag_schema == CM55_SCARA_STREAM_TAG_SCHEMA_VERSION &&
           sample->tag_revision != 0U &&
           sample->tag_session_id != 0U &&
           sample->tag_trial_id != 0U &&
           sample->tag_phase >= 1U && sample->tag_phase <= 4U;
}

bool cm55_scara_stream_apply_tags(
    float frame[CM55_SCARA_STREAM_STAGING_FEATURE_COUNT],
    const cm55_datalog_sample_t *sample)
{
    if (frame == NULL)
        return false;

    memset(&frame[CM55_SCARA_STREAM_TAG_SCHEMA_INDEX], 0,
           sizeof(float) * CM55_SCARA_STREAM_TAG_FEATURE_COUNT);
    if (sample == NULL)
        return true;

    frame[CM55_SCARA_STREAM_TAG_SCHEMA_INDEX] = (float)sample->tag_schema;
    frame[CM55_SCARA_STREAM_TAG_REVISION_INDEX] = (float)sample->tag_revision;
    frame[CM55_SCARA_STREAM_TAG_SESSION_LOW_INDEX] =
        (float)(sample->tag_session_id & 0xFFFFU);
    frame[CM55_SCARA_STREAM_TAG_SESSION_HIGH_INDEX] =
        (float)(sample->tag_session_id >> 16U);
    frame[CM55_SCARA_STREAM_TAG_TRIAL_LOW_INDEX] =
        (float)(sample->tag_trial_id & 0xFFFFU);
    frame[CM55_SCARA_STREAM_TAG_TRIAL_HIGH_INDEX] =
        (float)(sample->tag_trial_id >> 16U);
    frame[CM55_SCARA_STREAM_TAG_PHASE_INDEX] = (float)sample->tag_phase;
    frame[CM55_SCARA_STREAM_TAG_FLAGS_INDEX] = (float)sample->tag_flags;
    frame[CM55_SCARA_STREAM_TAG_MASS_G_INDEX] =
        (sample->tag_flags & CM55_SCARA_STREAM_TAG_MASS_KNOWN) != 0U ?
            (float)sample->tag_mass_mg / 1000.0F : 0.0F;
    frame[CM55_SCARA_STREAM_TAG_TIMESTAMP_LOW_INDEX] =
        (float)(sample->tag_timestamp_ms & 0xFFFFU);
    frame[CM55_SCARA_STREAM_TAG_TIMESTAMP_HIGH_INDEX] =
        (float)(sample->tag_timestamp_ms >> 16U);
    frame[CM55_SCARA_STREAM_TAG_VALID_INDEX] =
        cm55_scara_stream_tags_are_valid(sample) ? 1.0F : 0.0F;
    return true;
}

bool cm55_scara_stream_project_compact(
    float compact[CM55_SCARA_STREAM_FEATURE_COUNT],
    const float staging[CM55_SCARA_STREAM_STAGING_FEATURE_COUNT])
{
    uint16_t axis_mask = 0U;

    if (compact == NULL || staging == NULL)
        return false;

    compact[0] = staging[40]; /* J3 current A */
    compact[1] = staging[45]; /* J3 command RPM */
    compact[2] = staging[46]; /* requested acceleration */
    compact[3] = staging[47]; /* requested command */
    compact[4] = staging[48]; /* active command */
    compact[5] = staging[49]; /* motion state */
    compact[6] = staging[50]; /* motion fault */
    compact[7] = (staging[55] != 0.0F && staging[51] != 0.0F) ?
                      staging[43] : 0.0F; /* accepted J3 target counts */
    compact[8] = staging[51]; /* J3 selected */
    compact[9] = staging[52]; /* J3 INA valid */
    compact[10] = staging[55]; /* command valid */
    compact[11] = staging[56]; /* J3 INA age */

    if (staging[11] != 0.0F)
        axis_mask |= 0x0001U;
    if (staging[31] != 0.0F)
        axis_mask |= 0x0002U;
    if (staging[51] != 0.0F)
        axis_mask |= 0x0004U;
    compact[12] = (float)axis_mask;

    memcpy(&compact[13], &staging[60], 8U * sizeof(float));
    memcpy(&compact[21], &staging[68],
           CM55_SCARA_STREAM_TAG_FEATURE_COUNT * sizeof(float));
    return true;
}

bool cm55_scara_stream_decimator_accept(
    uint32_t timestamp_ms, bool *has_time_anchor, uint32_t *last_timestamp_ms,
    uint32_t *stream_frames_skipped)
{
    uint32_t elapsed_ms;
    uint32_t elapsed_periods;

    if (has_time_anchor == NULL || last_timestamp_ms == NULL ||
        stream_frames_skipped == NULL)
        return false;

    *stream_frames_skipped = 0U;
    if (!*has_time_anchor) {
        *has_time_anchor = true;
        *last_timestamp_ms = timestamp_ms;
        return true;
    }

    elapsed_ms = timestamp_ms - *last_timestamp_ms;
    elapsed_periods = elapsed_ms / CM55_SCARA_STREAM_PERIOD_MS;
    if (elapsed_periods == 0U)
        return false;

    *stream_frames_skipped = elapsed_periods - 1U;
    *last_timestamp_ms = timestamp_ms;
    return true;
}

uint32_t cm55_scara_stream_missing_source_rows(
    uint32_t elapsed_ms, uint32_t sequence_delta)
{
    const uint32_t sequence_missing =
        sequence_delta > 1U ? sequence_delta - 1U : 0U;
    const uint64_t elapsed_slots =
        ((uint64_t)elapsed_ms +
         (CM55_SCARA_STREAM_SOURCE_PERIOD_MS / 2U)) /
        CM55_SCARA_STREAM_SOURCE_PERIOD_MS;
    const uint64_t time_missing =
        elapsed_slots > 1U ? elapsed_slots - 1U : 0U;
    const uint32_t bounded_time_missing =
        time_missing > UINT32_MAX ? UINT32_MAX : (uint32_t)time_missing;

    return sequence_missing > bounded_time_missing ? sequence_missing :
                                                      bounded_time_missing;
}

const char **cm55_scara_stream_tag_labels(void)
{
    return tag_feature_labels;
}

const char **cm55_scara_stream_feature_labels(void)
{
    for (uint32_t index = 0U;
         index < CM55_SCARA_STREAM_TAG_FEATURE_COUNT; ++index) {
        compact_feature_labels[21U + index] = tag_feature_labels[index];
    }
    return compact_feature_labels;
}
