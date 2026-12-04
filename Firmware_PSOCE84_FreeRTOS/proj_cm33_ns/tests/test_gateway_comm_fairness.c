#ifdef GATEWAY_COMM_FAIRNESS_TEST
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#include "../app/gateway_comm_fairness.h"

int main(void)
{
    gateway_comm_fairness_state_t state = {0U};

    for (uint32_t completion = 1U;
         completion < GATEWAY_COMM_FAIRNESS_COMPLETION_BUDGET;
         ++completion) {
        assert(!gateway_comm_fairness_record_wait_result(&state, true));
    }
    assert(state.consecutive_completions ==
           GATEWAY_COMM_FAIRNESS_COMPLETION_BUDGET - 1U);
    assert(gateway_comm_fairness_record_wait_result(&state, true));
    assert(state.consecutive_completions == 0U);

    /* A timed notification wait already blocked, so the next streak starts
     * fresh without requesting an extra delay. */
    for (uint32_t completion = 0U; completion < 7U; ++completion)
        assert(!gateway_comm_fairness_record_wait_result(&state, true));
    assert(!gateway_comm_fairness_record_wait_result(&state, false));
    assert(state.consecutive_completions == 0U);

    /* An idle delay is also a guaranteed lower-priority opportunity. */
    for (uint32_t completion = 0U; completion < 7U; ++completion)
        assert(!gateway_comm_fairness_record_wait_result(&state, true));
    gateway_comm_fairness_reset(&state);
    assert(state.consecutive_completions == 0U);
    for (uint32_t completion = 0U; completion < 7U; ++completion)
        assert(!gateway_comm_fairness_record_wait_result(&state, true));

    /* Even a continuously successful notification stream is capped. */
    gateway_comm_fairness_reset(&state);
    for (uint32_t block = 0U; block < 4U; ++block) {
        for (uint32_t completion = 1U;
             completion < GATEWAY_COMM_FAIRNESS_COMPLETION_BUDGET;
             ++completion) {
            assert(!gateway_comm_fairness_record_wait_result(&state, true));
        }
        assert(gateway_comm_fairness_record_wait_result(&state, true));
        assert(state.consecutive_completions == 0U);
    }

    puts("PASS: communication fairness bounds consecutive SPI completions and resets after a block or idle delay");
    return 0;
}
#endif /* GATEWAY_COMM_FAIRNESS_TEST */
