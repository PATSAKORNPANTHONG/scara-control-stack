#ifndef CM55_PAYLOAD_INFERENCE_MACHINE_H
#define CM55_PAYLOAD_INFERENCE_MACHINE_H

#include <stdbool.h>
#include <stdint.h>

#include "cm55_datalog_shared.h"
#include "payload_inference_shared.h"

#define CM55_PAYLOAD_TAG_PHASE_PICKING  (1U)
#define CM55_PAYLOAD_TAG_PHASE_LIFTING  (2U)
#define CM55_PAYLOAD_TAG_PHASE_FINISHED (3U)
#define CM55_PAYLOAD_TAG_PHASE_ABORTED  (4U)
#define CM55_PAYLOAD_TAG_FLAG_MASS_KNOWN (1U << 0U)
#define CM55_PAYLOAD_TAG_FLAG_CAPTURE    (1U << 1U)
#define CM55_PAYLOAD_TAG_FLAG_INFERENCE  (1U << 2U)

#define CM55_PAYLOAD_MOTION_MOVE_J       (1U)
#define CM55_PAYLOAD_MOTION_STOP         (4U)
#define CM55_PAYLOAD_MOTION_STATE_DONE   (3U)
#define CM55_PAYLOAD_MOTION_STATE_FAULT  (4U)
#define CM55_PAYLOAD_MOTION_STATE_STOPPING (5U)
#define CM55_PAYLOAD_J3_AXIS_MASK        (0x0004U)

typedef int (*cm55_payload_inference_compute_fn)(
    const float input[PAYLOAD_INFERENCE_WINDOW_SAMPLES],
    float *mass_g,
    uint32_t *duration_us,
    void *context);

typedef struct {
    payload_inference_result_t result;
    float window[PAYLOAD_INFERENCE_WINDOW_SAMPLES];
    uint32_t producer_boot;
    uint32_t last_source_sequence;
    uint32_t last_source_timestamp_ms;
    uint32_t grid_anchor_timestamp_ms;
    uint32_t last_50hz_timestamp_ms;
    int32_t last_50hz_current_ua;
    int32_t pending_mass_mg;
    bool has_last_source;
    bool has_50hz_anchor;
    bool request_known;
    bool inference_requested;
    bool request_armed;
} cm55_payload_inference_machine_t;

void cm55_payload_inference_machine_init(
    cm55_payload_inference_machine_t *machine,
    uint32_t producer_boot);

/* Returns true when the visible result changed. On reboot, a pending or
 * completed inference is invalidated and reported with reason BOOT. */
bool cm55_payload_inference_machine_boot(
    cm55_payload_inference_machine_t *machine,
    uint32_t producer_boot);

/* Converts a monotonic RTOS tick delta to ABI microseconds at the tick's actual
 * resolution. Returns false and writes zero when no tick elapsed, the rate is
 * invalid, or the value cannot fit duration_us. Unsigned subtraction handles
 * one tick wrap. */
bool cm55_payload_inference_duration_from_ticks(uint32_t start_tick,
                                                uint32_t end_tick,
                                                uint32_t tick_rate_hz,
                                                uint32_t *duration_us);

/* Consume one unique 100 Hz datalog row. Adjacent source rows must have
 * consecutive uint32 sequences and timestamps 5..15 ms apart. The input
 * window follows the USB stream's >=20 ms source decimator, then is linearly
 * interpolated onto 55 points on a 20 ms grid (0..1080 ms) anchored at the
 * first lifting row. While waiting for correlated terminal DONE, each source
 * row still passes identity, motion, sequence, timing, and current-quality
 * checks. The callback runs on the caller's task stack, never in a critical
 * section; duration_us is zero when timing is unavailable. */
bool cm55_payload_inference_machine_sample(
    cm55_payload_inference_machine_t *machine,
    const cm55_datalog_sample_t *sample,
    cm55_payload_inference_compute_fn compute,
    void *compute_context);

#endif /* CM55_PAYLOAD_INFERENCE_MACHINE_H */
