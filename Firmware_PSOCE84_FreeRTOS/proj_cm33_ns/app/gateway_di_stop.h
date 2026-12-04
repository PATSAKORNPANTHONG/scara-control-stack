/* Latched NC digital-input software-stop state machine. */
#ifndef GATEWAY_DI_STOP_H
#define GATEWAY_DI_STOP_H

#include <stdbool.h>
#include <stdint.h>

typedef struct {
    bool ready;
    bool latched;
} gateway_di_stop_t;

/* Initialization starts a new MCU/board-reset epoch. */
void gateway_di_stop_init(gateway_di_stop_t *stop);

/* sample_valid must include both source quality and freshness. An unavailable
 * startup sample keeps the interlock unarmed; after arming, unavailable data
 * latches the stop. Returns true while the stop remains latched. */
bool gateway_di_stop_update(gateway_di_stop_t *stop, bool sample_valid,
                            uint16_t logical_inputs);
/* Only the explicit control re-arm path calls this after verifying SAFE. */
bool gateway_di_stop_acknowledge(gateway_di_stop_t *stop, uint16_t logical_inputs);
bool gateway_di_stop_is_ready(const gateway_di_stop_t *stop);
bool gateway_di_stop_is_latched(const gateway_di_stop_t *stop);

#endif
