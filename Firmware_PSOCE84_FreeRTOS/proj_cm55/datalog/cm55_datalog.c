/*
 * CM55 datalog consumer.
 *
 * The shared mailbox absorbs short scheduling differences between cores.  A
 * larger CM55-only rolling buffer then decouples acquisition from the future
 * SD/USB/network writer.  With the default weak storage hook no data leaves
 * RAM; the newest 512 records (5.12 seconds at 100 Hz) remain available.
 */
#include "cm55_datalog.h"
#include "cy_pdl.h"
#include <FreeRTOS.h>
#include <task.h>
#include <string.h>

static volatile cm55_datalog_mailbox_t *const mailbox =
    (volatile cm55_datalog_mailbox_t *)CM55_DATALOG_SHARED_ADDRESS;

static cm55_datalog_sample_t local_ring[CM55_DATALOG_LOCAL_CAPACITY];
static uint32_t local_write_index;
static uint32_t local_read_index;
static uint32_t local_count;
/* Retained history for independent readers such as DeepCraft live streaming.
 * Unlike local_count, this is not decremented when the storage cursor pops. */
static uint32_t local_history_count;
static uint32_t observed_producer_boot;
static uint32_t expected_sequence;
static cm55_datalog_diagnostics_t stats;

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

static bool mailbox_ready(void)
{
    cache_invalidate((const void *)&mailbox->metadata,
                     sizeof(mailbox->metadata));
    return mailbox->metadata.magic == CM55_DATALOG_MAGIC &&
           mailbox->metadata.schema_version == CM55_DATALOG_SCHEMA_VERSION &&
           mailbox->metadata.sample_size == sizeof(cm55_datalog_sample_t) &&
           mailbox->metadata.capacity == CM55_DATALOG_SHARED_CAPACITY;
}

static void local_push(const cm55_datalog_sample_t *sample)
{
    taskENTER_CRITICAL();
    if (local_count == CM55_DATALOG_LOCAL_CAPACITY) {
        local_read_index =
            (local_read_index + 1U) % CM55_DATALOG_LOCAL_CAPACITY;
        mailbox->consumer.local_overrun_count++;
    } else {
        local_count++;
    }

    if (local_history_count == CM55_DATALOG_LOCAL_CAPACITY)
        stats.local_records_overwritten++;
    else
        local_history_count++;

    local_ring[local_write_index] = *sample;
    local_write_index =
        (local_write_index + 1U) % CM55_DATALOG_LOCAL_CAPACITY;
    stats.buffered_records = local_count;
    taskEXIT_CRITICAL();
}

void cm55_datalog_init(void)
{
    memset(local_ring, 0, sizeof(local_ring));
    memset(&stats, 0, sizeof(stats));
    local_write_index = 0U;
    local_read_index = 0U;
    local_count = 0U;
    local_history_count = 0U;
    observed_producer_boot = 0U;
    expected_sequence = 0U;
}

uint32_t cm55_datalog_poll(uint32_t maximum_records)
{
    uint32_t drained = 0U;

    if (maximum_records == 0U || !mailbox_ready())
        return 0U;

    cache_invalidate((const void *)&mailbox->producer,
                     sizeof(mailbox->producer));
    if (observed_producer_boot != mailbox->producer.boot_count) {
        observed_producer_boot = mailbox->producer.boot_count;
        expected_sequence = 0U;
        /* Discard any RAM-only records from a previous CM33 boot. Their
         * timestamps restart at zero and must not share one training run. */
        local_write_index = 0U;
        local_read_index = 0U;
        local_count = 0U;
        local_history_count = 0U;
        mailbox->consumer.read_index = 0U;
        mailbox->consumer.boot_count++;
        cache_clean((const void *)&mailbox->consumer,
                    sizeof(mailbox->consumer));
    }

    while (drained < maximum_records) {
        uint32_t read_index;
        uint32_t write_index;
        cm55_datalog_sample_t sample;

        cache_invalidate((const void *)&mailbox->producer,
                         sizeof(mailbox->producer));
        read_index = mailbox->consumer.read_index;
        write_index = mailbox->producer.write_index;
        if (read_index == write_index)
            break;

        cache_invalidate((const void *)&mailbox->samples[read_index],
                         sizeof(sample));
        __DMB();
        sample = mailbox->samples[read_index];

        if (expected_sequence != 0U && sample.sequence != expected_sequence)
            stats.shared_sequence_gaps += sample.sequence - expected_sequence;
        expected_sequence = sample.sequence + 1U;
        local_push(&sample);
        stats.records_received++;

        mailbox->consumer.read_index =
            (read_index + 1U) % CM55_DATALOG_SHARED_CAPACITY;
        mailbox->consumer.consumed_count++;
        mailbox->consumer.last_sequence = sample.sequence;
        cache_clean((const void *)&mailbox->consumer,
                    sizeof(mailbox->consumer));
        drained++;
    }

    stats.producer_dropped = mailbox->producer.dropped_count;
    stats.buffered_records = local_count;
    stats.producer_boot_count = observed_producer_boot;
    return drained;
}

uint32_t cm55_datalog_service_storage(uint32_t maximum_records)
{
    uint32_t written = 0U;

    /* The default RAM-only build has no backend.  Avoid counting that intended
     * commissioning state as one write failure every millisecond. */
    if (!cm55_datalog_storage_ready())
        return 0U;

    while (written < maximum_records && local_count != 0U) {
        if (!cm55_datalog_storage_write(&local_ring[local_read_index])) {
            stats.storage_write_failures++;
            break;
        }
        (void)cm55_datalog_pop();
        stats.records_persisted++;
        written++;
    }
    return written;
}

bool cm55_datalog_peek(cm55_datalog_sample_t *sample)
{
    bool available;

    if (sample == NULL)
        return false;
    taskENTER_CRITICAL();
    available = local_count != 0U;
    if (available)
        *sample = local_ring[local_read_index];
    taskEXIT_CRITICAL();
    return available;
}

bool cm55_datalog_peek_latest(cm55_datalog_sample_t *sample)
{
    uint32_t latest_index;
    bool available;

    if (sample == NULL)
        return false;
    taskENTER_CRITICAL();
    available = local_history_count != 0U;
    if (available) {
        latest_index = (local_write_index + CM55_DATALOG_LOCAL_CAPACITY - 1U) %
                       CM55_DATALOG_LOCAL_CAPACITY;
        *sample = local_ring[latest_index];
    }
    taskEXIT_CRITICAL();
    return available;
}

bool cm55_datalog_peek_after(uint32_t after_sequence,
                             bool has_after_sequence,
                             cm55_datalog_sample_t *sample)
{
    uint32_t oldest_index;
    bool found = false;

    if (sample == NULL)
        return false;
    taskENTER_CRITICAL();
    oldest_index = (local_write_index + CM55_DATALOG_LOCAL_CAPACITY -
                    local_history_count) % CM55_DATALOG_LOCAL_CAPACITY;
    for (uint32_t offset = 0U; offset < local_history_count; ++offset) {
        const uint32_t index =
            (oldest_index + offset) % CM55_DATALOG_LOCAL_CAPACITY;
        const cm55_datalog_sample_t *candidate = &local_ring[index];

        if (!has_after_sequence ||
            (int32_t)(candidate->sequence - after_sequence) > 0) {
            *sample = *candidate;
            found = true;
            break;
        }
    }
    taskEXIT_CRITICAL();
    return found;
}

bool cm55_datalog_pop(void)
{
    bool available;
    taskENTER_CRITICAL();
    available = local_count != 0U;
    if (!available) {
        taskEXIT_CRITICAL();
        return false;
    }
    local_read_index =
        (local_read_index + 1U) % CM55_DATALOG_LOCAL_CAPACITY;
    local_count--;
    stats.buffered_records = local_count;
    taskEXIT_CRITICAL();
    return true;
}

void cm55_datalog_get_diagnostics(cm55_datalog_diagnostics_t *diagnostics)
{
    if (diagnostics != NULL) {
        taskENTER_CRITICAL();
        stats.buffered_records = local_count;
        *diagnostics = stats;
        taskEXIT_CRITICAL();
    }
}

__WEAK bool cm55_datalog_storage_ready(void)
{
    return false;
}

__WEAK bool cm55_datalog_storage_write(const cm55_datalog_sample_t *sample)
{
    (void)sample;
    return false;
}
