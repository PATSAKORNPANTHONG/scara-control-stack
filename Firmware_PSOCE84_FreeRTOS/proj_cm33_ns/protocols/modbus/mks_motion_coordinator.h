/* Deterministic command executor for three MKS Modbus-RTU axes.
 *
 * CODESYS owns Cartesian/SCARA inverse kinematics.  It writes a coherent
 * joint-count command image to Unit 100; this module is the only local owner
 * that translates the image into MKS FC06/FC10 frames on the shared RS-485
 * bus.  The legacy transparent Unit IDs 1..3 remain available. */
#ifndef MKS_MOTION_COORDINATOR_H
#define MKS_MOTION_COORDINATOR_H

#include <stdbool.h>
#include <stdint.h>

void mks_motion_coordinator_init(void);
void mks_motion_coordinator_tick(uint32_t now_ms);
void mks_motion_coordinator_apply_safe(void);
/* Print at most one queued trace item from the lower-priority logger task. */
bool mks_motion_coordinator_trace_logger_step(void);

#endif
