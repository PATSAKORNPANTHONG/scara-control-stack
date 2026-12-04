/* Host test for the real CM33 cross-core datalog producer. */
#ifdef CM55_DATALOG_PRODUCER_TEST
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "../../shared/cm55_datalog_shared.h"
#include "../services/cm55_datalog_producer.c"

_Static_assert(CM55_DATALOG_MKS_MAX_AGE_MS == 700U,
               "Cross-core MKS freshness cutoff must be 700 ms");

static int32_t test_positions[3] = {101, -202, 303};
static int16_t test_speeds[3] = {11, -22, 33};
static uint16_t test_position_ages[3];
static uint16_t test_speed_ages[3];
static uint16_t test_online_mask;
static uint16_t test_ina_status[3];
static gateway_io_map_tag_snapshot_t test_tag = {
    .schema_version = GATEWAY_TAG_SCHEMA_VERSION,
    .revision = 0U,
    .session_id = 0U,
    .trial_id = 0U,
    .phase = GATEWAY_TAG_PHASE_CLEAR,
    .flags = 0U,
    .mass_mg = 0U,
    .timestamp_ms = 0U
};

bool gateway_io_map_snapshot_datalog_with_tags(
    uint16_t *holding_destination, size_t holding_capacity,
    uint16_t *input_destination, size_t input_capacity,
    uint16_t *coil_bits, uint16_t *discrete_input_bits,
    int32_t actual_counts[3], int16_t speed_rpm[3],
    uint16_t position_age_ms[3], uint16_t speed_age_ms[3],
    uint16_t *online_mask, uint16_t *speed_valid_mask,
    gateway_io_map_tag_snapshot_t *tag_snapshot)
{
    if (holding_destination == NULL || input_destination == NULL ||
        holding_capacity < GATEWAY_IO_HOLDING_COUNT ||
        input_capacity < GATEWAY_IO_INPUT_COUNT || coil_bits == NULL ||
        discrete_input_bits == NULL || actual_counts == NULL ||
        speed_rpm == NULL || position_age_ms == NULL || speed_age_ms == NULL ||
        online_mask == NULL || speed_valid_mask == NULL ||
        tag_snapshot == NULL)
        return false;

    memset(holding_destination, 0,
           holding_capacity * sizeof(*holding_destination));
    memset(input_destination, 0,
           input_capacity * sizeof(*input_destination));
    for (uint32_t channel = 0U; channel < 3U; ++channel)
        input_destination[68U + channel] = test_ina_status[channel];
    memcpy(actual_counts, test_positions, sizeof(test_positions));
    memcpy(speed_rpm, test_speeds, sizeof(test_speeds));
    memcpy(position_age_ms, test_position_ages, sizeof(test_position_ages));
    memcpy(speed_age_ms, test_speed_ages, sizeof(test_speed_ages));
    *coil_bits = 0U;
    *discrete_input_bits = 0U;
    *online_mask = test_online_mask;
    *speed_valid_mask = 0U;
    *tag_snapshot = test_tag;
    return true;
}

static const cm55_datalog_sample_t *last_published_sample(void)
{
    const uint32_t index =
        (shared_mailbox.producer.write_index +
         CM55_DATALOG_SHARED_CAPACITY - 1U) % CM55_DATALOG_SHARED_CAPACITY;
    return &shared_mailbox.samples[index];
}

static void test_position_ages_enforce_freshness_cutoff(void)
{
    const cm55_datalog_sample_t *sample;

    test_position_ages[0] = 699U;
    test_position_ages[1] = 700U;
    test_position_ages[2] = 701U;
    test_online_mask = 0x0007U;
    assert(cm55_datalog_producer_publish(10U));
    sample = last_published_sample();
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(0U)) != 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(1U)) == 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(2U)) == 0U);
    assert(sample->mks_online_mask == 0x0007U);
    assert(sample->mks_position_age_ms[0] == 699U);
    assert(sample->mks_position_age_ms[1] == 700U);
    assert(sample->mks_position_age_ms[2] == 701U);
    assert(sample->mks_position[0] == 101);
    assert(sample->mks_position[1] == -202);
    assert(sample->mks_position[2] == 303);
}

static void test_unavailable_age_and_online_mask_are_independent(void)
{
    const cm55_datalog_sample_t *sample;

    test_position_ages[0] = UINT16_MAX;
    test_position_ages[1] = 699U;
    test_position_ages[2] = 699U;
    test_online_mask = 0x0007U;
    assert(cm55_datalog_producer_publish(20U));
    sample = last_published_sample();
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(0U)) == 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(1U)) != 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(2U)) != 0U);
    assert(sample->mks_position_age_ms[0] == UINT16_MAX);
    assert(sample->mks_position[0] == 101);

    test_position_ages[0] = 699U;
    test_online_mask = 0x0005U;
    assert(cm55_datalog_producer_publish(30U));
    sample = last_published_sample();
    assert(sample->mks_online_mask == 0x0005U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(0U)) != 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(1U)) == 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_MKS(2U)) != 0U);
    assert(sample->mks_position_age_ms[1] == 699U);
    assert(sample->mks_position[1] == -202);
}

static void test_tags_are_copied_into_the_shared_sample(void)
{
    const cm55_datalog_sample_t *sample;

    test_tag.revision = 0x4321U;
    test_tag.session_id = 0x12345678U;
    test_tag.trial_id = 0x9ABCDEF0U;
    test_tag.phase = GATEWAY_TAG_PHASE_LIFTING;
    test_tag.flags = GATEWAY_TAG_FLAG_MASS_KNOWN |
                     GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z;
    test_tag.mass_mg = 2500000U;
    test_tag.timestamp_ms = 0x76543210U;
    assert(cm55_datalog_producer_publish(40U));
    sample = last_published_sample();
    assert(sample->tag_schema == GATEWAY_TAG_SCHEMA_VERSION);
    assert(sample->tag_revision == 0x4321U);
    assert(sample->tag_session_id == 0x12345678U);
    assert(sample->tag_trial_id == 0x9ABCDEF0U);
    assert(sample->tag_phase == GATEWAY_TAG_PHASE_LIFTING);
    assert(sample->tag_flags == (GATEWAY_TAG_FLAG_MASS_KNOWN |
                                 GATEWAY_TAG_FLAG_CAPTURE_NEXT_Z));
    assert(sample->tag_mass_mg == 2500000U);
    assert(sample->tag_timestamp_ms == 0x76543210U);
}

static void test_ina_validity_requires_calibrated_fresh_in_range_status(void)
{
    const cm55_datalog_sample_t *sample;

    /* A calibrated zero is a real measurement and remains valid. */
    test_ina_status[0U] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
    test_ina_status[1U] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED |
                          GATEWAY_STATUS_STALE;
    test_ina_status[2U] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED |
                          GATEWAY_STATUS_OVERRANGE;
    assert(cm55_datalog_producer_publish(50U));
    sample = last_published_sample();
    assert(sample->ina_current_ua[0U] == 0);
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(0U)) != 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(1U)) == 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(2U)) == 0U);

    /* VALID alone is insufficient when calibration quality is unavailable. */
    test_ina_status[0U] = GATEWAY_STATUS_VALID;
    test_ina_status[1U] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
    test_ina_status[2U] = GATEWAY_STATUS_VALID | GATEWAY_STATUS_CALIBRATED;
    assert(cm55_datalog_producer_publish(60U));
    sample = last_published_sample();
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(0U)) == 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(1U)) != 0U);
    assert((sample->valid_mask & CM55_DATALOG_VALID_INA(2U)) != 0U);
}

int main(void)
{
    cm55_datalog_producer_init();
    test_position_ages_enforce_freshness_cutoff();
    test_unavailable_age_and_online_mask_are_independent();
    test_ina_validity_requires_calibrated_fresh_in_range_status();
    test_tags_are_copied_into_the_shared_sample();
    return 0;
}
#endif
