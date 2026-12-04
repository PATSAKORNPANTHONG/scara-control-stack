"""Classify a validated payload estimate for display or telemetry."""

import math
from enum import IntEnum


class PayloadRange(IntEnum):
    UNAVAILABLE = 0
    UNDERLOAD = 1
    GOOD = 2
    OVERSIZE = 3
    OVERLOAD = 4


DEFAULT_OVERLOAD_G = 400.0


def classify_payload(
    mass_g: float,
    target_g: float,
    tolerance_g: float,
    overload_g: float = DEFAULT_OVERLOAD_G,
) -> PayloadRange:
    """Classify a mass using inclusive Good bounds and an inclusive overload limit.

    The optional overload keeps legacy three-argument callers working with the
    Studio default. An invalid threshold makes the complete classification
    unavailable rather than silently folding overload into oversize.
    """
    if not all(map(math.isfinite, (mass_g, target_g, tolerance_g, overload_g))):
        return PayloadRange.UNAVAILABLE
    if min(target_g, tolerance_g, overload_g) < 0:
        return PayloadRange.UNAVAILABLE

    lower_good_g = target_g - tolerance_g
    upper_good_g = target_g + tolerance_g
    if not math.isfinite(upper_good_g) or overload_g <= upper_good_g:
        return PayloadRange.UNAVAILABLE
    if mass_g < lower_good_g:
        return PayloadRange.UNDERLOAD
    if mass_g <= upper_good_g:
        return PayloadRange.GOOD
    if mass_g >= overload_g:
        return PayloadRange.OVERLOAD
    return PayloadRange.OVERSIZE
