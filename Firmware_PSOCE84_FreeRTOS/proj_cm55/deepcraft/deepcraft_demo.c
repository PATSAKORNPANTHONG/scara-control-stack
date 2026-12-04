/* Live and synthetic SCARA telemetry for DeepCraft Protocol V2. */
#include <math.h>
#include <float.h>
#include <stdio.h>
#include <string.h>

#include <FreeRTOS.h>
#include <task.h>

#include "deepcraft_demo.h"
#include "cm55_datalog.h"
#include "cm55_scara_stream.h"
#include "deepcraft_usb_diag.h"
#include "protocol/pb_encode.h"

#define SCARA_STREAM_RATE_HZ       (CM55_SCARA_STREAM_RATE_HZ)
#define SCARA_PERIOD_MS            (CM55_SCARA_STREAM_PERIOD_MS)
#define SCARA_PERIOD_TICKS         (pdMS_TO_TICKS(CM55_SCARA_STREAM_PERIOD_MS))
#define SCARA_AXIS_COUNT           (3U)
#define SCARA_FEATURES_PER_AXIS    (20U)
#define SCARA_METADATA_FEATURES    (8U)
#define SCARA_STAGING_WIDTH        ((SCARA_AXIS_COUNT * SCARA_FEATURES_PER_AXIS) + \
                                    SCARA_METADATA_FEATURES + \
                                    CM55_SCARA_STREAM_TAG_FEATURE_COUNT)
#define SCARA_FRAME_WIDTH          (CM55_SCARA_STREAM_FEATURE_COUNT)
#define SCARA_CHUNK_FRAMES         (4U)
#define SCARA_FLUSH_TICKS          (pdMS_TO_TICKS(40U))
#define SCARA_BUFFER_BYTES         (SCARA_CHUNK_FRAMES * SCARA_FRAME_WIDTH * sizeof(float))

_Static_assert(sizeof(float) == 4U && FLT_MANT_DIG == 24 &&
               FLT_MAX_EXP == 128,
               "DeepCraft DATA_TYPE_F32 requires IEEE-754 binary32");
_Static_assert((SCARA_STREAM_RATE_HZ * SCARA_PERIOD_MS) == 1000U,
               "DeepCraft nominal rate and stream period must agree");
_Static_assert(SCARA_STAGING_WIDTH == CM55_SCARA_STREAM_STAGING_FEATURE_COUNT,
               "Legacy DeepCraft staging schema changed");
_Static_assert(SCARA_FRAME_WIDTH == CM55_SCARA_STREAM_FEATURE_COUNT,
               "DeepCraft compact feature schema changed");
_Static_assert(SCARA_BUFFER_BYTES == 528U,
               "Four compact SCARA frames must fit the 528-byte payload buffer");

enum {
    SCARA_OPTION_SOURCE = 1,
    SCARA_SOURCE_DEMO = 0,
    SCARA_SOURCE_CM33_CACHE = 1
};

typedef struct {
    TickType_t next_tick;
    TickType_t first_pending_tick;
    uint32_t frames_skipped;
    uint32_t sequence;
    uint32_t last_source_sequence;
    uint32_t source_gap_frames;
    uint32_t source_boot_count;
    uint32_t last_source_timestamp_ms;
    uint32_t last_output_timestamp_ms;
    uint32_t ina_valid_mask;
    uint32_t position_valid_mask;
    uint32_t speed_valid_mask;
    uint32_t start_count;
    uint32_t poll_count;
    uint32_t fresh_frame_count;
    uint32_t no_frame_count;
    uint32_t chunks_sent;
    uint32_t chunk_errors;
    int source;
    float frames[SCARA_CHUNK_FRAMES][SCARA_FRAME_WIDTH];
    uint32_t frame_count;
    bool has_last_source_sequence;
    bool has_output_timestamp;
    bool live_frame_seen;
    bool transmit_error;
    bool stream_active;
} scara_demo_t;

static scara_demo_t demo;

static void publish_live_diagnostics(void)
{
    cm55_datalog_diagnostics_t datalog_stats;
    memset(&datalog_stats, 0, sizeof(datalog_stats));
    if (demo.source == SCARA_SOURCE_CM33_CACHE)
        cm55_datalog_get_diagnostics(&datalog_stats);

    cm55_usb_diag_publish_live(
        (uint32_t)demo.source, demo.start_count, demo.poll_count,
        demo.fresh_frame_count, demo.no_frame_count, demo.chunks_sent,
        demo.chunk_errors, demo.last_source_sequence,
        demo.source_gap_frames, datalog_stats.local_records_overwritten,
        demo.source_boot_count, demo.last_source_timestamp_ms,
        demo.ina_valid_mask, demo.position_valid_mask, demo.speed_valid_mask);
}

static float wave(float amplitude, float offset, float frequency_hz,
                  float phase, float seconds)
{
    return offset + amplitude * sinf((2.0F * 3.14159265F * frequency_hz * seconds) + phase);
}

static void set_metadata_features(float frame[SCARA_STAGING_WIDTH],
                                  uint32_t source_sequence,
                                  uint32_t source_timestamp_ms,
                                  uint32_t source_boot_count,
                                  uint16_t command_sequence,
                                  uint16_t accepted_sequence)
{
    const uint32_t base = SCARA_AXIS_COUNT * SCARA_FEATURES_PER_AXIS;
    frame[base + 0U] = (float)(source_sequence & 0xFFFFU);
    frame[base + 1U] = (float)(source_sequence >> 16U);
    frame[base + 2U] = (float)(source_timestamp_ms & 0xFFFFU);
    frame[base + 3U] = (float)(source_timestamp_ms >> 16U);
    frame[base + 4U] = (float)(source_boot_count & 0xFFFFU);
    frame[base + 5U] = (float)(source_boot_count >> 16U);
    frame[base + 6U] = (float)command_sequence;
    frame[base + 7U] = (float)accepted_sequence;
}

static bool make_demo_frame(float frame[SCARA_FRAME_WIDTH])
{
    float staging[SCARA_STAGING_WIDTH];
    const float seconds = (float)demo.sequence / (float)SCARA_STREAM_RATE_HZ;
    const float w1 = 2.0F * 3.14159265F * 0.08F;
    const float w2 = 2.0F * 3.14159265F * 0.06F;
    const float wz = 2.0F * 3.14159265F * 0.10F;
    const float p1 = wave(82.5F, -37.5F, 0.08F, 0.0F, seconds);
    const float v1 = 82.5F * w1 * cosf(w1 * seconds);
    const float a1 = -82.5F * w1 * w1 * sinf(w1 * seconds);
    const float p2 = wave(120.0F, 0.0F, 0.06F, 0.70F, seconds);
    const float v2 = 120.0F * w2 * cosf((w2 * seconds) + 0.70F);
    const float a2 = -120.0F * w2 * w2 * sinf((w2 * seconds) + 0.70F);
    const float pz = wave(50.0F, 70.0F, 0.10F, 1.50F, seconds);
    const float vz = 50.0F * wz * cosf((wz * seconds) + 1.50F);
    const float az = -50.0F * wz * wz * sinf((wz * seconds) + 1.50F);
    const float current[SCARA_AXIS_COUNT] = {
        0.20F + (0.0040F * fabsf(v1)) + (0.045F * fabsf(a1)),
        0.16F + (0.0035F * fabsf(v2)) + (0.040F * fabsf(a2)),
        0.10F + (0.0100F * fabsf(vz)) + (0.080F * fabsf(az))
    };
    const float rpm[SCARA_AXIS_COUNT] = {
        v1 * (30.044F / 6.0F), v2 * (30.044F / 6.0F), vz * 15.0F
    };
    const float counts[SCARA_AXIS_COUNT] = {
        p1 * (16384.0F * 30.044F / 360.0F),
        p2 * (16384.0F * 30.044F / 360.0F),
        pz * (16384.0F * 2.0F / 8.0F)
    };
    const float accel[SCARA_AXIS_COUNT] = {a1, a2, az};

    memset(staging, 0, sizeof(float) * SCARA_STAGING_WIDTH);
    for (uint32_t axis = 0U; axis < SCARA_AXIS_COUNT; ++axis) {
        const uint32_t base = axis * SCARA_FEATURES_PER_AXIS;
        staging[base + 0U] = current[axis];
        staging[base + 1U] = rpm[axis];
        staging[base + 2U] = counts[axis];
        staging[base + 3U] = counts[axis];
        staging[base + 4U] = 0.0F;
        staging[base + 6U] = accel[axis];
        /* Demo values are synthetic. Keep physical measurement-valid flags
         * low so they can never be mistaken for controller measurements. */
        staging[base + 12U] = 0.0F;
        staging[base + 13U] = 0.0F;
        staging[base + 14U] = 0.0F;
        staging[base + 15U] = 0.0F;
        staging[base + 16U] = (float)UINT16_MAX;
        staging[base + 17U] = (float)UINT16_MAX;
        staging[base + 18U] = (float)UINT16_MAX;
        staging[base + 19U] = (float)UINT16_MAX;
    }
    demo.sequence++;
    set_metadata_features(staging, demo.sequence,
                          demo.sequence * SCARA_PERIOD_MS,
                          demo.source_boot_count, 0U, 0U);
    (void)cm55_scara_stream_apply_tags(staging, NULL);
    return cm55_scara_stream_project_compact(frame, staging);
}

static bool make_shared_cache_frame(const cm55_datalog_sample_t *sample,
                                    float frame[SCARA_FRAME_WIDTH])
{
    float staging[SCARA_STAGING_WIDTH];

    if (sample == NULL || frame == NULL)
        return false;

    for (uint32_t axis = 0U; axis < SCARA_AXIS_COUNT; ++axis) {
        const uint32_t base = axis * SCARA_FEATURES_PER_AXIS;
        const uint16_t axis_bit = (uint16_t)(1U << axis);
        const bool ina_valid =
            (sample->valid_mask & CM55_DATALOG_VALID_INA(axis)) != 0U;
        const bool position_valid =
            (sample->valid_mask & CM55_DATALOG_VALID_MKS(axis)) != 0U &&
            (sample->mks_online_mask & axis_bit) != 0U &&
            sample->mks_position_age_ms[axis] <
                CM55_DATALOG_MKS_MAX_AGE_MS;
        const bool speed_valid =
            (sample->mks_speed_valid_mask & axis_bit) != 0U;
        const bool command_valid = sample->motion_command_valid != 0U;
        const bool axis_selected =
            (sample->motion_axis_mask & axis_bit) != 0U;
        const bool error_valid =
            command_valid && axis_selected && position_valid;
        const int64_t position_error =
            (int64_t)sample->motion_target_counts[axis] -
            (int64_t)sample->mks_position[axis];

        staging[base + 0U] = (float)sample->ina_current_ua[axis] / 1000000.0F;
        staging[base + 1U] = (float)sample->mks_speed[axis];
        staging[base + 2U] = (float)sample->mks_position[axis];
        staging[base + 3U] =
            (command_valid && axis_selected) ?
                (float)sample->motion_target_counts[axis] : 0.0F;
        staging[base + 4U] = error_valid ? (float)position_error : 0.0F;
        staging[base + 5U] = (float)sample->motion_axis_speed_rpm[axis];
        staging[base + 6U] = (float)sample->motion_acceleration;
        staging[base + 7U] = (float)sample->motion_command_code;
        staging[base + 8U] = (float)sample->motion_active_command;
        staging[base + 9U] = (float)sample->motion_state;
        staging[base + 10U] = (float)sample->motion_fault;
        staging[base + 11U] = axis_selected ? 1.0F : 0.0F;
        staging[base + 12U] = ina_valid ? 1.0F : 0.0F;
        staging[base + 13U] = position_valid ? 1.0F : 0.0F;
        staging[base + 14U] = speed_valid ? 1.0F : 0.0F;
        staging[base + 15U] = command_valid ? 1.0F : 0.0F;
        staging[base + 16U] = (float)sample->ina_age_ms[axis];
        staging[base + 17U] = (float)sample->mks_position_age_ms[axis];
        staging[base + 18U] = (float)sample->mks_speed_age_ms[axis];
        staging[base + 19U] = (float)sample->motion_status_age_ms[axis];
    }
    set_metadata_features(staging, sample->sequence, sample->timestamp_ms,
                          demo.source_boot_count,
                          sample->motion_command_sequence,
                          sample->motion_accepted_sequence);
    if (!cm55_scara_stream_apply_tags(staging, sample))
        return false;
    return cm55_scara_stream_project_compact(frame, staging);
}

static bool write_payload(protocol_t *protocol, int device, int stream,
                          int frame_count, int total_bytes,
                          pb_ostream_t *ostream, void *argument)
{
    (void)protocol;
    (void)device;
    (void)argument;
    if (stream != 0 || frame_count <= 0 ||
        frame_count > (int)SCARA_CHUNK_FRAMES ||
        total_bytes != frame_count * (int)SCARA_FRAME_WIDTH *
                           (int)sizeof(float) ||
        total_bytes > (int)SCARA_BUFFER_BYTES) {
        return false;
    }
    return pb_write(ostream, (const pb_byte_t *)demo.frames,
                    (size_t)total_bytes);
}

static bool configure(protocol_t *protocol, int device, void *argument)
{
    const char **feature_labels = cm55_scara_stream_feature_labels();
    int selected_source;
    int stream;

    (void)argument;
    if (protocol_get_option_oneof(protocol, device, SCARA_OPTION_SOURCE,
                                  &selected_source) != PROTOCOL_STATUS_SUCCESS ||
        (selected_source != SCARA_SOURCE_DEMO &&
         selected_source != SCARA_SOURCE_CM33_CACHE)) {
        (void)protocol_set_device_status(
            protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ERROR,
            "Invalid telemetry source selection.");
        return false;
    }
    if (demo.stream_active) {
        if (selected_source != demo.source) {
            (void)protocol_set_option_oneof(protocol, device,
                                            SCARA_OPTION_SOURCE,
                                            demo.source);
            (void)protocol_set_device_status(
                protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ACTIVE,
                "Stop the active stream before changing its data source.");
            return false;
        }
        return true;
    }

    if (protocol_clear_streams(protocol, device) != PROTOCOL_STATUS_SUCCESS) {
        return false;
    }
    stream = protocol_add_stream(
        protocol, device, "SCARA J3 compact telemetry v3",
        protocol_StreamDirection_STREAM_DIRECTION_OUTPUT,
        protocol_DataType_DATA_TYPE_F32, (float)SCARA_STREAM_RATE_HZ,
        SCARA_CHUNK_FRAMES,
        "schema 3; F32; 33 features; 50 Hz; J3 current/command plus source and payload tags; max four-row payload 528 bytes; tags describe program intent, not physical success");
    if (stream < 0 ||
        protocol_add_stream_rank(protocol, device, stream, "Feature",
                                 SCARA_FRAME_WIDTH, feature_labels) !=
            PROTOCOL_STATUS_SUCCESS) {
        (void)protocol_set_device_status(
            protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ERROR,
            "Failed to configure schema-v3 compact 33-feature J3 stream.");
        return false;
    }
    demo.source = selected_source;
    if (protocol_set_device_status(
            protocol, device, protocol_DeviceStatus_DEVICE_STATUS_READY,
            "Ready: one coherent J3 current/command row at nominal 50 Hz; quality, source identity and payload tags are included.") !=
        PROTOCOL_STATUS_SUCCESS) {
        return false;
    }
    publish_live_diagnostics();
    return true;
}

static bool send_pending(protocol_t *protocol, int device,
                         pb_ostream_t *ostream)
{
    int result;

    if (demo.frame_count == 0U)
        return true;
    result = protocol_send_data_chunk(
        protocol, device, 0, (int)demo.frame_count,
        (int)demo.frames_skipped, ostream, write_payload);
    if (result != PROTOCOL_STATUS_SUCCESS) {
        char status_message[96];
        (void)snprintf(status_message, sizeof(status_message),
                       "Synchronized DataChunk failed: status=%d", result);
        (void)protocol_set_device_status(
            protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ERROR,
            status_message);
        demo.transmit_error = true;
        demo.stream_active = false;
        demo.chunk_errors++;
        return false;
    }
    demo.chunks_sent++;
    demo.frame_count = 0U;
    demo.frames_skipped = 0U;
    return true;
}

static void start(protocol_t *protocol, int device, pb_ostream_t *ostream,
                  void *argument)
{
    cm55_datalog_diagnostics_t datalog_stats;

    (void)ostream;
    (void)argument;
    demo.frame_count = 0U;
    demo.frames_skipped = 0U;
    demo.sequence = 0U;
    demo.last_source_sequence = 0U;
    demo.source_gap_frames = 0U;
    demo.last_source_timestamp_ms = 0U;
    demo.last_output_timestamp_ms = 0U;
    demo.ina_valid_mask = 0U;
    demo.position_valid_mask = 0U;
    demo.speed_valid_mask = 0U;
    demo.fresh_frame_count = 0U;
    demo.no_frame_count = 0U;
    demo.chunks_sent = 0U;
    demo.chunk_errors = 0U;
    demo.has_last_source_sequence = false;
    demo.has_output_timestamp = false;
    demo.live_frame_seen = false;
    demo.transmit_error = false;
    demo.stream_active = true;
    demo.next_tick = xTaskGetTickCount();
    demo.first_pending_tick = demo.next_tick;
    demo.start_count++;

    if (demo.source == SCARA_SOURCE_CM33_CACHE) {
        cm55_datalog_sample_t latest;
        cm55_datalog_get_diagnostics(&datalog_stats);
        demo.source_boot_count = datalog_stats.producer_boot_count;
        if (cm55_datalog_peek_latest(&latest)) {
            demo.last_source_sequence = latest.sequence;
            demo.last_source_timestamp_ms = latest.timestamp_ms;
            demo.last_output_timestamp_ms = latest.timestamp_ms;
            demo.has_last_source_sequence = true;
            demo.has_output_timestamp = true;
        }
    } else {
        demo.source_boot_count = 0U;
    }

    (void)protocol_set_device_status(
        protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ACTIVE,
        demo.source == SCARA_SOURCE_DEMO ?
            "Streaming synthetic schema-v3 J3 frames at nominal 50 Hz; physical validity flags remain false." :
            "Waiting for new CM33 samples; schema-v3 J3 stream excludes buffered pre-start rows.");
    publish_live_diagnostics();
}

static void stop(protocol_t *protocol, int device, pb_ostream_t *ostream,
                 void *argument)
{
    (void)argument;
    if (!demo.transmit_error && demo.frame_count != 0U &&
        !send_pending(protocol, device, ostream)) {
        demo.stream_active = false;
        publish_live_diagnostics();
        return;
    }
    demo.frame_count = 0U;
    demo.frames_skipped = 0U;
    demo.live_frame_seen = false;
    demo.transmit_error = false;
    demo.stream_active = false;
    (void)protocol_set_device_status(protocol, device,
                                     protocol_DeviceStatus_DEVICE_STATUS_READY,
                                     "Stream stopped.");
    publish_live_diagnostics();
}

static void fail_source_restart(protocol_t *protocol, int device)
{
    demo.transmit_error = true;
    demo.stream_active = false;
    demo.chunk_errors++;
    demo.frame_count = 0U;
    (void)protocol_set_device_status(
        protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ERROR,
        "CM33 source rebooted during capture; stop this dataset and restart capture.");
}

static void poll_demo(protocol_t *protocol, int device, pb_ostream_t *ostream,
                      TickType_t now)
{
    const TickType_t period = SCARA_PERIOD_TICKS;
    uint32_t due;
    uint32_t generated = 0U;

    if (period == 0U || (int32_t)(now - demo.next_tick) < 0)
        return;
    due = (uint32_t)(now - demo.next_tick) / period + 1U;
    while (generated < due && demo.frame_count < SCARA_CHUNK_FRAMES) {
        float frame[SCARA_FRAME_WIDTH];
        if (make_demo_frame(frame)) {
            if (demo.frame_count == 0U)
                demo.first_pending_tick = now;
            memcpy(demo.frames[demo.frame_count], frame, sizeof(frame));
            demo.frame_count++;
            generated++;
        }
    }

    demo.next_tick += (TickType_t)(due * period);
    if (demo.frame_count >= SCARA_CHUNK_FRAMES &&
        !send_pending(protocol, device, ostream))
        return;
    if (generated < due) {
        const uint32_t skipped = due - generated;
        if (demo.frame_count != 0U &&
            !send_pending(protocol, device, ostream))
            return;
        if (skipped > (uint32_t)(INT32_MAX - (int32_t)demo.frames_skipped))
            demo.frames_skipped = (uint32_t)INT32_MAX;
        else
            demo.frames_skipped += skipped;
        demo.sequence += skipped;
    }
}

static bool live_source_ready(protocol_t *protocol, int device)
{
    cm55_datalog_diagnostics_t datalog_stats;

    cm55_datalog_get_diagnostics(&datalog_stats);
    if (datalog_stats.producer_boot_count == 0U) {
        demo.no_frame_count++;
        return false;
    }
    if (demo.source_boot_count == 0U) {
        cm55_datalog_sample_t latest;
        demo.source_boot_count = datalog_stats.producer_boot_count;
        if (cm55_datalog_peek_latest(&latest)) {
            demo.last_source_sequence = latest.sequence;
            demo.last_source_timestamp_ms = latest.timestamp_ms;
            demo.last_output_timestamp_ms = latest.timestamp_ms;
            demo.has_last_source_sequence = true;
            demo.has_output_timestamp = true;
        }
        demo.no_frame_count++;
        return false;
    }
    if (datalog_stats.producer_boot_count != demo.source_boot_count) {
        fail_source_restart(protocol, device);
        return false;
    }
    return true;
}

static void poll_live(protocol_t *protocol, int device, pb_ostream_t *ostream,
                      TickType_t now)
{
    uint32_t consumed = 0U;

    if (!live_source_ready(protocol, device))
        return;

    while (demo.frame_count < SCARA_CHUNK_FRAMES) {
        cm55_datalog_sample_t sample;
        uint32_t delta = 1U;

        if (!cm55_datalog_peek_after(demo.last_source_sequence,
                                     demo.has_last_source_sequence,
                                     &sample)) {
            break;
        }
        if (demo.has_last_source_sequence) {
            const int32_t signed_delta =
                (int32_t)(sample.sequence - demo.last_source_sequence);
            if (signed_delta <= 0) {
                break;
            }
            delta = (uint32_t)signed_delta;
            demo.source_gap_frames += cm55_scara_stream_missing_source_rows(
                sample.timestamp_ms - demo.last_source_timestamp_ms, delta);
        }

        /* Advance the source cursor for every row, including the intentionally
         * decimated 100 Hz rows. Source loss is counted independently from
         * the 50 Hz output frame counter. */
        demo.last_source_sequence = sample.sequence;
        demo.last_source_timestamp_ms = sample.timestamp_ms;
        demo.has_last_source_sequence = true;
        consumed++;
        demo.ina_valid_mask = (sample.valid_mask >> 4U) & 0x0007U;
        demo.position_valid_mask = (sample.valid_mask >> 8U) & 0x0007U;
        demo.speed_valid_mask = sample.mks_speed_valid_mask & 0x0007U;

        {
            uint32_t skipped_output_frames = 0U;
            if (!cm55_scara_stream_decimator_accept(
                    sample.timestamp_ms, &demo.has_output_timestamp,
                    &demo.last_output_timestamp_ms, &skipped_output_frames)) {
                continue;
            }
            if (skipped_output_frames != 0U) {
                if (demo.frame_count != 0U &&
                    !send_pending(protocol, device, ostream)) {
                    publish_live_diagnostics();
                    return;
                }
                if (skipped_output_frames >
                    (uint32_t)(INT32_MAX - (int32_t)demo.frames_skipped)) {
                    demo.frames_skipped = (uint32_t)INT32_MAX;
                } else {
                    demo.frames_skipped += skipped_output_frames;
                }
            }
        }

        if (!make_shared_cache_frame(&sample, demo.frames[demo.frame_count]))
            break;
        if (demo.frame_count == 0U)
            demo.first_pending_tick = now;
        demo.frame_count++;
        demo.fresh_frame_count++;
    }

    if (consumed == 0U)
        demo.no_frame_count++;
    if (demo.frame_count >= SCARA_CHUNK_FRAMES ||
        (demo.frame_count != 0U &&
         (TickType_t)(now - demo.first_pending_tick) >= SCARA_FLUSH_TICKS)) {
        if (!send_pending(protocol, device, ostream)) {
            publish_live_diagnostics();
            return;
        }
    }
    if (demo.source == SCARA_SOURCE_CM33_CACHE &&
        !demo.live_frame_seen && !demo.transmit_error &&
        demo.fresh_frame_count != 0U) {
        demo.live_frame_seen = true;
        (void)protocol_set_device_status(
            protocol, device, protocol_DeviceStatus_DEVICE_STATUS_ACTIVE,
            "Live CM33 J3 frames flowing at nominal 50 Hz; current quality and age identify stale measurements.");
    }
}

static void poll(protocol_t *protocol, int device, pb_ostream_t *ostream,
                 void *argument)
{
    const TickType_t now = xTaskGetTickCount();

    (void)argument;
    demo.poll_count++;
    if (demo.transmit_error) {
        publish_live_diagnostics();
        return;
    }
    if (demo.source == SCARA_SOURCE_CM33_CACHE)
        poll_live(protocol, device, ostream, now);
    else
        poll_demo(protocol, device, ostream, now);
    publish_live_diagnostics();
}

bool deepcraft_demo_register(protocol_t *protocol)
{
    static const char *sources[] = {"Demo", "CM33 shared cache (live)"};
    const device_manager_t manager = {
        .arg = &demo, .configure_streams = configure, .start = start,
        .stop = stop, .poll = poll, .data_received = NULL
    };
    int device;

    memset(&demo, 0, sizeof(demo));
    device = protocol_add_device(protocol, protocol_DeviceType_DEVICE_TYPE_SENSOR,
                                 "SCARA_LIVE",
                                 "DeepCraft USB schema v3: compact 33-feature J3 current/command stream at 50 Hz, source identity and payload tags; incompatible with earlier DeepCraft stream definitions.",
                                 manager);
    if (device < 0 || protocol_add_option_oneof(protocol, device, SCARA_OPTION_SOURCE,
                                  "Data source",
                                  "Live CM33 shared cache is default. Demo values are synthetic and physical validity flags remain false; v3 requires a matching DeepCraft stream/training project.",
                                  SCARA_SOURCE_CM33_CACHE, sources, 2) != PROTOCOL_STATUS_SUCCESS) {
        return false;
    }
    return configure(protocol, device, &demo);
}
