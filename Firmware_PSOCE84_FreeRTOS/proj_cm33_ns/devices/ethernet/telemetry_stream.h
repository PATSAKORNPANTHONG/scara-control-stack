/* Low-priority read-only telemetry stream on the reserved W5500 socket. */
#ifndef TELEMETRY_STREAM_H
#define TELEMETRY_STREAM_H

#include <stdint.h>

/* TLM1 schema 2 keeps the 120 holding / 121 input WORD framing, and requires
 * map v8 at IR80. Schema-1 decoders must explicitly reject the new schema. */

void telemetry_stream_init(void);
void telemetry_stream_tick(uint32_t now_ms);
uint32_t telemetry_stream_sequence(void);
uint32_t telemetry_stream_dropped_frames(void);

#endif
