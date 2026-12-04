"""Named unit conversions at the program/legacy protocol boundaries."""

from __future__ import annotations

import math


def _round_half_away_from_zero(value: float) -> int:
    if not math.isfinite(value):
        raise ValueError("Coordinate must be finite")
    return math.floor(value + 0.5) if value >= 0 else math.ceil(value - 0.5)


def millimetres_to_micrometres(value_mm: float) -> int:
    """Convert document millimetres to protocol signed micrometres."""
    value = _round_half_away_from_zero(value_mm * 1000.0)
    if not -0x80000000 <= value <= 0x7FFFFFFF:
        raise ValueError("Coordinate is outside the protocol DINT range")
    return value


def micrometres_to_millimetres(value_um: int) -> float:
    """Convert protocol micrometres to document millimetres."""
    if not isinstance(value_um, int) or not -0x80000000 <= value_um <= 0x7FFFFFFF:
        raise ValueError("Micrometre value must fit a signed DINT")
    return value_um / 1000.0


def millimetres_to_legacy_xy_milli_cm(value_mm: float) -> int:
    """Convert mm to the legacy XY mailbox's integer representation (cm × 1000)."""
    value = _round_half_away_from_zero(value_mm * 100.0)
    if not -0x80000000 <= value <= 0x7FFFFFFF:
        raise ValueError("Coordinate is outside the legacy DINT range")
    return value


def legacy_xy_milli_cm_to_millimetres(value: int) -> float:
    """Convert the legacy XY mailbox's signed cm×1000 value back to mm."""
    if not isinstance(value, int) or not -0x80000000 <= value <= 0x7FFFFFFF:
        raise ValueError("Legacy XY value must fit a signed DINT")
    return value / 100.0
