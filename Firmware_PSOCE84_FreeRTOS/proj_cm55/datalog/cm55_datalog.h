/* CM55 local rolling logger and future persistent-storage boundary. */
#ifndef CM55_DATALOG_H
#define CM55_DATALOG_H

#include "cm55_datalog_shared.h"
#include <stdbool.h>
#include <stdint.h>

#define CM55_DATALOG_LOCAL_CAPACITY (512U)

typedef struct
{
    uint32_t records_received;
    uint32_t shared_sequence_gaps;
    uint32_t local_records_overwritten;
    uint32_t records_persisted;
    uint32_t storage_write_failures;
    uint32_t producer_dropped;
    uint32_t buffered_records;
    uint32_t producer_boot_count;
} cm55_datalog_diagnostics_t;

void cm55_datalog_init(void);
uint32_t cm55_datalog_poll(uint32_t maximum_records);
uint32_t cm55_datalog_service_storage(uint32_t maximum_records);
bool cm55_datalog_peek(cm55_datalog_sample_t *sample);
/* Read the newest staged row without consuming it (for live telemetry). */
bool cm55_datalog_peek_latest(cm55_datalog_sample_t *sample);
/* Return the oldest retained-history row newer than after_sequence. If
 * has_after_sequence is false, return the oldest retained row. Storage pops do
 * not move this history window, so independent readers cannot steal rows. */
bool cm55_datalog_peek_after(uint32_t after_sequence,
                             bool has_after_sequence,
                             cm55_datalog_sample_t *sample);
bool cm55_datalog_pop(void);
void cm55_datalog_get_diagnostics(cm55_datalog_diagnostics_t *diagnostics);

/* Override this weak function in a future SD/USB/flash backend.  Return true
 * only after the complete record has been accepted by durable/buffered media. */
bool cm55_datalog_storage_ready(void);
bool cm55_datalog_storage_write(const cm55_datalog_sample_t *sample);

#endif /* CM55_DATALOG_H */
