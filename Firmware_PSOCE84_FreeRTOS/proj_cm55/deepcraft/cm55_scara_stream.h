/* Pure SCARA stream tag conversion and labels, shared by firmware and host tests. */
#ifndef CM55_SCARA_STREAM_H
#define CM55_SCARA_STREAM_H

#include <stdbool.h>
#include <stdint.h>

#include "cm55_datalog.h"

#define CM55_SCARA_STREAM_LEGACY_FEATURE_COUNT (68U)
#define CM55_SCARA_STREAM_TAG_FEATURE_COUNT    (12U)
#define CM55_SCARA_STREAM_STAGING_FEATURE_COUNT (80U)
#define CM55_SCARA_STREAM_FEATURE_COUNT        (33U)
#define CM55_SCARA_STREAM_TAG_SCHEMA_VERSION  (1U)
#define CM55_SCARA_STREAM_TAG_MASS_KNOWN       (1U << 0U)
#define CM55_SCARA_STREAM_RATE_HZ              (50U)
#define CM55_SCARA_STREAM_PERIOD_MS            (20U)
#define CM55_SCARA_STREAM_SOURCE_PERIOD_MS     (10U)

enum {
    CM55_SCARA_STREAM_TAG_SCHEMA_INDEX = 68U,
    CM55_SCARA_STREAM_TAG_REVISION_INDEX = 69U,
    CM55_SCARA_STREAM_TAG_SESSION_LOW_INDEX = 70U,
    CM55_SCARA_STREAM_TAG_SESSION_HIGH_INDEX = 71U,
    CM55_SCARA_STREAM_TAG_TRIAL_LOW_INDEX = 72U,
    CM55_SCARA_STREAM_TAG_TRIAL_HIGH_INDEX = 73U,
    CM55_SCARA_STREAM_TAG_PHASE_INDEX = 74U,
    CM55_SCARA_STREAM_TAG_FLAGS_INDEX = 75U,
    CM55_SCARA_STREAM_TAG_MASS_G_INDEX = 76U,
    CM55_SCARA_STREAM_TAG_TIMESTAMP_LOW_INDEX = 77U,
    CM55_SCARA_STREAM_TAG_TIMESTAMP_HIGH_INDEX = 78U,
    CM55_SCARA_STREAM_TAG_VALID_INDEX = 79U
};

/* Append tag metadata to legacy staging features 68..79. A NULL sample writes
 * an all-zero, invalid tag for the synthetic demo source. */
bool cm55_scara_stream_apply_tags(
    float frame[CM55_SCARA_STREAM_STAGING_FEATURE_COUNT],
    const cm55_datalog_sample_t *sample);

/* Project the legacy 80-feature internal row into the compact J3-only output
 * schema. The shared datalog ABI and legacy staging layout remain unchanged. */
bool cm55_scara_stream_project_compact(
    float compact[CM55_SCARA_STREAM_FEATURE_COUNT],
    const float staging[CM55_SCARA_STREAM_STAGING_FEATURE_COUNT]);

/* Accept one timestamp for the nominal 50 Hz stream. Intentional source rows
 * inside the 20 ms interval return false with no missed output frames. The
 * timestamp cursor may be seeded from the latest pre-start source row. */
bool cm55_scara_stream_decimator_accept(
    uint32_t timestamp_ms, bool *has_time_anchor, uint32_t *last_timestamp_ms,
    uint32_t *stream_frames_skipped);

/* Estimate actual missing 10 ms source rows from sequence and time deltas. */
uint32_t cm55_scara_stream_missing_source_rows(
    uint32_t elapsed_ms, uint32_t sequence_delta);

bool cm55_scara_stream_tags_are_valid(const cm55_datalog_sample_t *sample);

/* Returns the twelve payload tag labels corresponding to staging 68..79. */
const char **cm55_scara_stream_tag_labels(void);

/* Returns all labels in the emitted compact 33-feature schema. */
const char **cm55_scara_stream_feature_labels(void);

#endif /* CM55_SCARA_STREAM_H */
