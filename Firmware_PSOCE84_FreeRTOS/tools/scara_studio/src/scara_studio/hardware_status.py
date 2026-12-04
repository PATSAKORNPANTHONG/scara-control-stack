"""User-reported hardware status used to gate Direct PSoC DO commands."""

from __future__ import annotations

from collections.abc import Iterable

PHYSICAL_DO_CHANNELS = frozenset(range(1, 5))
PHYSICAL_DO_CHANNEL_COUNT = len(PHYSICAL_DO_CHANNELS)
DEFAULT_DAMAGED_DO_CHANNELS = frozenset()
# Preferences written before the LAN relay migration stored this inferred
# MCP23017 status as if it were a user report. Settings migration recognizes
# this exact old default while preserving any other saved annotation.
LEGACY_DEFAULT_DAMAGED_DO_CHANNELS = frozenset((*range(1, 9), 11, 14))


def normalize_damaged_do_channels(channels: Iterable[int]) -> frozenset[int]:
    """Validate one-based DO numbers and return an immutable status set."""
    if isinstance(channels, (str, bytes)):
        raise ValueError("Damaged DO channels must be one-based integers from 1 through 16")
    try:
        values = tuple(channels)
    except TypeError as exc:
        raise ValueError(
            "Damaged DO channels must be one-based integers from 1 through 16"
        ) from exc
    if any(type(channel) is not int or not 1 <= channel <= 16 for channel in values):
        raise ValueError("Damaged DO channels must be one-based integers from 1 through 16")
    if len(set(values)) != len(values):
        raise ValueError("Damaged DO channels must not contain duplicates")
    return frozenset(values)
