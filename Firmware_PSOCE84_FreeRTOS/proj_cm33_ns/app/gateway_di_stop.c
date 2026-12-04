#include "gateway_di_stop.h"

#include "gateway_config.h"

#include <stddef.h>

#if GATEWAY_SOFTWARE_STOP_DI_CHANNEL < 1U || \
    GATEWAY_SOFTWARE_STOP_DI_CHANNEL > 16U
#error "GATEWAY_SOFTWARE_STOP_DI_CHANNEL must select DI1 through DI16"
#endif

#define GATEWAY_SOFTWARE_STOP_DI_MASK \
    ((uint16_t)(1U << (GATEWAY_SOFTWARE_STOP_DI_CHANNEL - 1U)))

void gateway_di_stop_init(gateway_di_stop_t *stop)
{
    if (stop == NULL) return;
    stop->ready = false;
    stop->latched = false;
}

bool gateway_di_stop_update(gateway_di_stop_t *stop, bool sample_valid,
                            uint16_t logical_inputs)
{
    if (stop == NULL) return true;
    if (stop->latched) {
        stop->ready = sample_valid &&
            (logical_inputs & GATEWAY_SOFTWARE_STOP_DI_MASK) != 0U;
        return true;
    }

    if (!sample_valid) {
        if (stop->ready) stop->latched = true;
        return stop->latched;
    }

    /* NC contact normal is logical ON. An OFF input is a stop request. */
    if ((logical_inputs & GATEWAY_SOFTWARE_STOP_DI_MASK) == 0U) {
        stop->latched = true;
        stop->ready = false;
        return true;
    }

    stop->ready = true;
    return false;
}

bool gateway_di_stop_acknowledge(gateway_di_stop_t *stop, uint16_t logical_inputs)
{
    if (stop == NULL || !stop->latched || !stop->ready ||
        (logical_inputs & GATEWAY_SOFTWARE_STOP_DI_MASK) == 0U) return false;
    stop->latched = false;
    stop->ready = true;
    return true;
}

bool gateway_di_stop_is_ready(const gateway_di_stop_t *stop)
{
    return stop != NULL && stop->ready && !stop->latched;
}

bool gateway_di_stop_is_latched(const gateway_di_stop_t *stop)
{
    return stop == NULL || stop->latched;
}
