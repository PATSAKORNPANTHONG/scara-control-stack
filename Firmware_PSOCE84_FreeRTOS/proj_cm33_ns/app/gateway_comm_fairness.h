#ifndef GATEWAY_COMM_FAIRNESS_H
#define GATEWAY_COMM_FAIRNESS_H

#include <stdbool.h>
#include <stdint.h>

/* Bound uninterrupted W5500 completion chains while keeping the normal
 * immediate-completion path free of a delay for the first 23 operations. */
#define GATEWAY_COMM_FAIRNESS_COMPLETION_BUDGET (24U)

typedef struct {
    uint32_t consecutive_completions;
} gateway_comm_fairness_state_t;

/* Return true when the caller must block for one tick to let lower-priority
 * tasks run. A timeout already blocked the caller and starts a new streak. */
static inline bool gateway_comm_fairness_record_wait_result(
    gateway_comm_fairness_state_t *state, bool notification_received)
{
    if (!notification_received) {
        state->consecutive_completions = 0U;
        return false;
    }

    state->consecutive_completions++;
    if (state->consecutive_completions <
        GATEWAY_COMM_FAIRNESS_COMPLETION_BUDGET)
        return false;

    state->consecutive_completions = 0U;
    return true;
}

static inline void gateway_comm_fairness_reset(
    gateway_comm_fairness_state_t *state)
{
    state->consecutive_completions = 0U;
}

#endif /* GATEWAY_COMM_FAIRNESS_H */
