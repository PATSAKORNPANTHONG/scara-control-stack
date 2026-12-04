/* NC digital-input stop interlock state-machine regression. */
#ifdef GATEWAY_DI_STOP_TEST
#include <assert.h>
#include <stdint.h>

#include "gateway_di_stop.h"
#include "gateway_config.h"

static uint16_t normal_input_mask(void)
{
    return (uint16_t)(1U << (GATEWAY_SOFTWARE_STOP_DI_CHANNEL - 1U));
}

static void test_boot_waits_for_fresh_normal_input(void)
{
    gateway_di_stop_t stop;

    gateway_di_stop_init(&stop);
    assert(!gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_is_latched(&stop));

    /* Missing or stale startup data blocks admission without inventing a
     * logical level. A healthy NC sample arms the interlock. */
    assert(!gateway_di_stop_update(&stop, false, 0U));
    assert(!gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_is_latched(&stop));
    assert(!gateway_di_stop_update(&stop, true, normal_input_mask()));
    assert(gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_is_latched(&stop));
}

static void test_tripped_input_latches_until_explicit_acknowledgement(void)
{
    gateway_di_stop_t stop;

    gateway_di_stop_init(&stop);
    assert(gateway_di_stop_update(&stop, true,
                                  (uint16_t)~normal_input_mask()));
    assert(gateway_di_stop_is_latched(&stop));
    assert(!gateway_di_stop_is_ready(&stop));

    /* Releasing the NC input cannot clear a running-system latch. */
    assert(gateway_di_stop_update(&stop, true, normal_input_mask()));
    assert(gateway_di_stop_is_latched(&stop));

    assert(!gateway_di_stop_acknowledge(&stop, 0U));
    assert(gateway_di_stop_is_latched(&stop));
    assert(gateway_di_stop_acknowledge(&stop, normal_input_mask()));
    assert(gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_is_latched(&stop));

    /* Initialization still requires a new valid input sample. */
    gateway_di_stop_init(&stop);
    assert(!gateway_di_stop_is_latched(&stop));
    assert(!gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_update(&stop, true, normal_input_mask()));
    assert(gateway_di_stop_is_ready(&stop));
}

static void test_stale_input_after_arming_latches(void)
{
    gateway_di_stop_t stop;

    gateway_di_stop_init(&stop);
    assert(!gateway_di_stop_update(&stop, true, normal_input_mask()));
    assert(gateway_di_stop_is_ready(&stop));
    assert(gateway_di_stop_update(&stop, false, normal_input_mask()));
    assert(gateway_di_stop_is_latched(&stop));
}

static void test_another_channel_does_not_trip_selected_input(void)
{
    gateway_di_stop_t stop;
    const uint16_t adjacent_input_mask =
        (uint16_t)(1U << (GATEWAY_SOFTWARE_STOP_DI_CHANNEL % 16U));

    gateway_di_stop_init(&stop);
    assert(!gateway_di_stop_update(&stop, true, normal_input_mask()));
    assert(gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_update(&stop, true,
                                   normal_input_mask() | adjacent_input_mask));
    assert(gateway_di_stop_is_ready(&stop));
    assert(!gateway_di_stop_is_latched(&stop));
}

int main(void)
{
    test_boot_waits_for_fresh_normal_input();
    test_tripped_input_latches_until_explicit_acknowledgement();
    test_stale_input_after_arming_latches();
    test_another_channel_does_not_trip_selected_input();
    return 0;
}
#endif
