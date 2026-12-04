/* CM33 producer for the cache-safe CM55 datalog mailbox. */
#ifndef CM55_DATALOG_PRODUCER_H
#define CM55_DATALOG_PRODUCER_H

#include <stdbool.h>
#include <stdint.h>

void cm55_datalog_producer_init(void);
bool cm55_datalog_producer_publish(uint32_t timestamp_ms);
uint32_t cm55_datalog_producer_dropped(void);
void cm55_datalog_producer_report(void);

#endif /* CM55_DATALOG_PRODUCER_H */
