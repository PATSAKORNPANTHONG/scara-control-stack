#include "payload_inference_task.h"

#include <FreeRTOS.h>
#include <task.h>

#include "cy_pdl.h"
#include "cm55_datalog.h"
#include "payload_inference_machine.h"
#include "model/payload_model.h"

_Static_assert(PAYLOAD_DATA_IN_COUNT == PAYLOAD_INFERENCE_WINDOW_SAMPLES,
               "CM55 sample window must match the CNN input");

#define PAYLOAD_INFERENCE_TASK_STACK_WORDS (2048U)
#define PAYLOAD_INFERENCE_TASK_PRIORITY (1U)

static bool model_ready;

static cm55_payload_inference_machine_t inference_machine;

static volatile payload_inference_result_t *const result_mailbox =
    (volatile payload_inference_result_t *)(uintptr_t)
        PAYLOAD_INFERENCE_SHARED_ADDRESS;
static uint32_t committed_generation;
static bool generation_initialized;

static void cache_clean(const void *address, uint32_t size)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
    const uintptr_t start = (uintptr_t)address &
                            ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    const uintptr_t end = ((uintptr_t)address + size +
                           CM55_DATALOG_CACHE_LINE_BYTES - 1U) &
                          ~(uintptr_t)(CM55_DATALOG_CACHE_LINE_BYTES - 1U);
    SCB_CleanDCache_by_Addr((void *)start, (int32_t)(end - start));
#else
    (void)address;
    (void)size;
#endif
}

static void cache_invalidate(const void *address, uint32_t size)
{
#if defined(__DCACHE_PRESENT) && (__DCACHE_PRESENT == 1U)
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

static void initialize_generation(void)
{
    uint32_t previous;

    if (generation_initialized) return;
    cache_invalidate((const void *)&result_mailbox->generation,
                     sizeof(result_mailbox->generation));
    __DMB();
    previous = result_mailbox->generation;
    committed_generation = (previous != 0U && (previous & 1U) == 0U) ?
                           previous : 0U;
    generation_initialized = true;
}

static void publish_result(const payload_inference_result_t *result)
{
    uint32_t next_generation;

    initialize_generation();
    next_generation = committed_generation + 2U;
    if (next_generation == 0U) next_generation = 2U;

    result_mailbox->generation = next_generation - 1U;
    cache_clean((const void *)&result_mailbox->generation,
                sizeof(result_mailbox->generation));
    __DMB();

    result_mailbox->schema = result->schema;
    result_mailbox->producer_boot = result->producer_boot;
    result_mailbox->session_id = result->session_id;
    result_mailbox->trial_id = result->trial_id;
    result_mailbox->first_sequence = result->first_sequence;
    result_mailbox->last_sequence = result->last_sequence;
    result_mailbox->timestamp_ms = result->timestamp_ms;
    result_mailbox->mass_mg = result->mass_mg;
    result_mailbox->duration_us = result->duration_us;
    result_mailbox->tag_revision = result->tag_revision;
    result_mailbox->motion_sequence = result->motion_sequence;
    result_mailbox->state = result->state;
    result_mailbox->reason = result->reason;
    result_mailbox->sample_count = result->sample_count;
    result_mailbox->model_version = PAYLOAD_INFERENCE_MODEL_VERSION;
    result_mailbox->reserved[0] = 0U;
    result_mailbox->reserved[1] = 0U;
    result_mailbox->reserved[2] = 0U;
    cache_clean((const void *)result_mailbox, sizeof(*result_mailbox));
    __DMB();

    result_mailbox->generation = next_generation;
    cache_clean((const void *)&result_mailbox->generation,
                sizeof(result_mailbox->generation));
    __DMB();
    committed_generation = next_generation;
}

static int model_compute(
    const float input[PAYLOAD_INFERENCE_WINDOW_SAMPLES],
    float *mass_g,
    uint32_t *duration_us,
    void *context)
{
    uint32_t start_tick;
    uint32_t end_tick;
    int compute_status;

    (void)context;
    if (duration_us == NULL) return -1;
    *duration_us = 0U;
    if (!model_ready || mass_g == NULL) return -1;

    start_tick = (uint32_t)xTaskGetTickCount();
    compute_status = PAYLOAD_compute(input, mass_g);
    end_tick = (uint32_t)xTaskGetTickCount();
    (void)cm55_payload_inference_duration_from_ticks(
        start_tick, end_tick, (uint32_t)configTICK_RATE_HZ, duration_us);
    return compute_status;
}

static void payload_inference_task(void *argument)
{
    cm55_datalog_diagnostics_t diagnostics;
    uint32_t after_sequence = 0U;
    bool has_after_sequence = false;

    (void)argument;
    cm55_payload_inference_machine_init(&inference_machine, 0U);
    /* Commit IDLE before model initialization or any datalog reads so an old
     * shared VALID result cannot survive a CM55-only restart. */
    publish_result(&inference_machine.result);

    cm55_datalog_get_diagnostics(&diagnostics);
    if (cm55_payload_inference_machine_boot(
            &inference_machine, diagnostics.producer_boot_count))
        publish_result(&inference_machine.result);
    if (diagnostics.producer_boot_count != 0U) {
        cm55_datalog_sample_t latest;
        if (cm55_datalog_peek_latest(&latest)) {
            after_sequence = latest.sequence;
            has_after_sequence = true;
        }
    }


    model_ready = PAYLOAD_init() == PAYLOAD_RET_SUCCESS;
    for (;;) {
        cm55_datalog_sample_t sample;

        cm55_datalog_get_diagnostics(&diagnostics);
        if (cm55_payload_inference_machine_boot(
                &inference_machine, diagnostics.producer_boot_count)) {
            has_after_sequence = false;
            publish_result(&inference_machine.result);
        }

        if (diagnostics.producer_boot_count == 0U ||
            !cm55_datalog_peek_after(after_sequence, has_after_sequence,
                                     &sample)) {
            vTaskDelay(pdMS_TO_TICKS(1U));
            continue;
        }

        /* A producer reboot can race the history peek. Re-read its boot
         * identity before consuming the copied row. */
        cm55_datalog_get_diagnostics(&diagnostics);
        if (diagnostics.producer_boot_count !=
            inference_machine.producer_boot) {
            if (cm55_payload_inference_machine_boot(
                    &inference_machine, diagnostics.producer_boot_count))
                publish_result(&inference_machine.result);
            has_after_sequence = false;
            continue;
        }

        after_sequence = sample.sequence;
        has_after_sequence = true;
        if (cm55_payload_inference_machine_sample(
                &inference_machine, &sample, model_compute, NULL))
            publish_result(&inference_machine.result);
    }
}

bool cm55_payload_inference_start(void)
{
    return xTaskCreate(payload_inference_task, "payload_infer",
                       PAYLOAD_INFERENCE_TASK_STACK_WORDS, NULL,
                       PAYLOAD_INFERENCE_TASK_PRIORITY, NULL) == pdPASS;
}
