/* CM55 single-writer inference result; separate from the stable datalog ABI. */
#ifndef PAYLOAD_INFERENCE_SHARED_H
#define PAYLOAD_INFERENCE_SHARED_H
#include <stdint.h>
#include "cm55_datalog_shared.h"

#define PAYLOAD_INFERENCE_SHARED_OFFSET (0x10000UL)
#define PAYLOAD_INFERENCE_SHARED_ADDRESS (CM55_DATALOG_SHARED_ADDRESS + PAYLOAD_INFERENCE_SHARED_OFFSET)
#define PAYLOAD_INFERENCE_SCHEMA (1U)
#define PAYLOAD_INFERENCE_MODEL_VERSION (3U)
#define PAYLOAD_INFERENCE_TAG_FLAG (1U << 2U)
#define PAYLOAD_INFERENCE_WINDOW_SAMPLES (55U)
/* J3 INA current must be no more than 30 ms old. */
#define PAYLOAD_INFERENCE_MAX_INA_AGE_MS (30U)
#define PAYLOAD_INFERENCE_RESULT_IR (125U)
#define PAYLOAD_INFERENCE_RESULT_WORDS (32U)
#define PAYLOAD_INFERENCE_REGISTER_MAGIC (0x504CU)
#define PAYLOAD_INFERENCE_CAPABILITY (1U << 8U)

enum {
    PAYLOAD_INFERENCE_IDLE = 0,
    PAYLOAD_INFERENCE_COLLECTING = 1,
    PAYLOAD_INFERENCE_WAIT_COMPLETION = 2,
    PAYLOAD_INFERENCE_VALID = 3,
    PAYLOAD_INFERENCE_ABORTED = 4,
    PAYLOAD_INFERENCE_ERROR = 5
};
enum {
    PAYLOAD_INFERENCE_REASON_NONE = 0,
    PAYLOAD_INFERENCE_REASON_QUALITY = 1,
    PAYLOAD_INFERENCE_REASON_GAP = 2,
    PAYLOAD_INFERENCE_REASON_SHORT = 3,
    PAYLOAD_INFERENCE_REASON_MOTION = 4,
    PAYLOAD_INFERENCE_REASON_RUNTIME = 5,
    PAYLOAD_INFERENCE_REASON_NONFINITE = 6,
    PAYLOAD_INFERENCE_REASON_BOOT = 7,
    PAYLOAD_INFERENCE_REASON_OVERRUN = 8
};

typedef struct {
    uint32_t generation; /* odd while publishing; even nonzero when committed */
    uint32_t schema;
    uint32_t producer_boot; /* CM33 datalog producer boot identity */
    uint32_t session_id;
    uint32_t trial_id;
    uint32_t first_sequence;
    uint32_t last_sequence;
    uint32_t timestamp_ms;
    int32_t mass_mg; /* meaningful only in VALID; do not clamp negative model output */
    uint32_t duration_us;
    uint16_t tag_revision;
    uint16_t motion_sequence;
    uint16_t state;
    uint16_t reason;
    uint16_t sample_count;
    uint16_t model_version;
    uint32_t reserved[3];
} payload_inference_result_t;

_Static_assert(sizeof(payload_inference_result_t) == 64U, "Result occupies two cache lines");
_Static_assert(sizeof(cm55_datalog_mailbox_t) <= PAYLOAD_INFERENCE_SHARED_OFFSET, "Result overlaps datalog");
_Static_assert(PAYLOAD_INFERENCE_SHARED_OFFSET + sizeof(payload_inference_result_t)
               <= CM55_DATALOG_SHARED_REGION_BYTES, "Result exceeds reserved memory");
#endif
