"""Strict adapter from a coherent Direct FC04 image to SFC DI evidence.

Mappings passed here must be trusted copies of one complete, coherent 125-word
FC04 frame. A plain mapping has no timing metadata, so this module cannot prove
that the caller assembled it atomically; callers must preserve that contract.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

from ..psoc_direct import (
    DIRECT_INPUT_WORDS,
    FEEDBACK_MAX_AGE_MS,
    DirectPsocSnapshot,
)
from .inputs import DIObservation

DIRECT_DI_MAP_VERSION = 8
DI_SOURCE_SCHEMA_VERSION = 1
DI_SOURCE_IDENTITY_VALID = 0x0001
DI_SOURCE_SAMPLE_VALID = 0x0002
DI_QUALITY_VALID = 0x0001

_DI_IMAGE_IR = 4
_DI_BOOT_NONCE_IR = 6
_DI_SEQUENCE_IR = 10
_DI_SOURCE_TIME_IR = 12
_DI_SOURCE_FLAGS_IR = 14
_DI_SOURCE_SCHEMA_IR = 15
_DI_QUALITY_IR = 71
_MAP_VERSION_IR = 80
_DI_SOURCE_AGE_IR = 90


class DIObservationUnavailable(ValueError):
    """The source image cannot establish a fresh, trusted DI observation."""


def adapt_direct_di_observation(
    source: DirectPsocSnapshot | Mapping[int, int],
    *,
    session_id: str,
    received_at_ms: int,
    transport_age_bound_ms: int,
) -> DIObservation:
    """Build SFC evidence from map v8 and an explicit total transport-age bound.

    ``transport_age_bound_ms`` is a positive upper bound for the complete
    source-to-receipt residence, including request RTT and any PLC/OPC UA cache
    residence. If a Direct snapshot includes its measured FC04 RTT, that RTT
    must fit inside the supplied bound. The bound is added to IR90 and the
    result must remain below the existing 700 ms DI freshness limit.

    ``received_at_ms`` is the local monotonic receipt time of this exact image
    and must use the same clock as the SFC input tracker.

    The session is supplied by the transport owner. The source boot identity,
    acquisition sequence, and source timestamp are read only from IR6..13;
    no per-read counter or synthetic boot identity is generated here.
    """
    if not isinstance(session_id, str) or not session_id.strip():
        raise DIObservationUnavailable("transport session identity is unavailable")
    if type(received_at_ms) is not int or received_at_ms < 0:
        raise DIObservationUnavailable("receipt time must be nonnegative monotonic milliseconds")
    if type(transport_age_bound_ms) is not int or transport_age_bound_ms <= 0:
        raise DIObservationUnavailable("a positive bounded transport/cache age is required")

    words = _read_words(source, transport_age_bound_ms)
    if isinstance(source, DirectPsocSnapshot):
        source_receipt_ms = math.floor(source.input_word_received_monotonic_s[0] * 1000)
        if abs(received_at_ms - source_receipt_ms) > 1:
            raise DIObservationUnavailable("receipt time does not match the coherent FC04 image")
    if words[_MAP_VERSION_IR] != DIRECT_DI_MAP_VERSION:
        raise DIObservationUnavailable("SFC DI evidence requires Direct map version 8")

    flags = words[_DI_SOURCE_FLAGS_IR]
    if flags != (DI_SOURCE_IDENTITY_VALID | DI_SOURCE_SAMPLE_VALID):
        raise DIObservationUnavailable("DI source identity/acquisition flags are invalid")
    if words[_DI_SOURCE_SCHEMA_IR] != DI_SOURCE_SCHEMA_VERSION:
        raise DIObservationUnavailable("DI source schema version is unsupported")

    nonce = _u64(words, _DI_BOOT_NONCE_IR)
    if nonce == 0:
        raise DIObservationUnavailable("DI boot nonce is invalid")
    sequence = _u32(words, _DI_SEQUENCE_IR)
    source_time = _u32(words, _DI_SOURCE_TIME_IR)

    # A DI quality word has validity only; reserved, stale, overrange, and
    # calibration bits cannot be used as evidence for a digital input image.
    if words[_DI_QUALITY_IR] != DI_QUALITY_VALID:
        raise DIObservationUnavailable("DI source quality is invalid or stale")
    source_age = words[_DI_SOURCE_AGE_IR]
    if source_age == 0xFFFF:
        raise DIObservationUnavailable("DI source age is unavailable")
    bounded_age = source_age + transport_age_bound_ms
    if bounded_age >= FEEDBACK_MAX_AGE_MS:
        raise DIObservationUnavailable("DI source age exceeds the freshness limit")

    return DIObservation(
        session_id=session_id,
        boot_epoch=f"{nonce:016x}",
        sample_sequence=sequence,
        source_timestamp_ms=source_time,
        image=words[_DI_IMAGE_IR],
        valid=True,
        source_age_ms=bounded_age,
        received_at_ms=received_at_ms,
        map_version=DIRECT_DI_MAP_VERSION,
        source_schema_version=DI_SOURCE_SCHEMA_VERSION,
    )


def _read_words(
    source: DirectPsocSnapshot | Mapping[int, int],
    transport_age_bound_ms: int,
) -> tuple[int, ...]:
    if isinstance(source, DirectPsocSnapshot):
        words = source.words
        if len(words) != DIRECT_INPUT_WORDS:
            raise DIObservationUnavailable("Direct snapshot must contain exactly 125 FC04 words")
        receive_times = source.input_word_received_monotonic_s
        if (
            len(receive_times) != DIRECT_INPUT_WORDS
            or any(value is None for value in receive_times)
            or any(value != receive_times[0] for value in receive_times[1:])
        ):
            raise DIObservationUnavailable("Direct snapshot is not one coherent 125-word read")
        rtt_ms = source.fc04_elapsed_ms
        if rtt_ms is not None and (
            type(rtt_ms) not in (int, float)
            or not math.isfinite(rtt_ms)
            or rtt_ms < 0
            or rtt_ms > transport_age_bound_ms
        ):
            raise DIObservationUnavailable("Direct FC04 RTT exceeds the transport-age bound")
    elif isinstance(source, Mapping):
        keys = tuple(source.keys())
        if (
            len(keys) != DIRECT_INPUT_WORDS
            or any(type(key) is not int for key in keys)
            or set(keys) != set(range(DIRECT_INPUT_WORDS))
        ):
            raise DIObservationUnavailable("raw DI map must contain exactly offsets 0..124")
        try:
            words = tuple(source[offset] for offset in range(DIRECT_INPUT_WORDS))
        except (KeyError, TypeError) as exc:
            raise DIObservationUnavailable("raw DI map is incomplete") from exc
    else:
        raise DIObservationUnavailable("expected a Direct snapshot or raw register mapping")

    if len(words) != DIRECT_INPUT_WORDS or any(
        type(word) is not int or not 0 <= word <= 0xFFFF for word in words
    ):
        raise DIObservationUnavailable("raw DI map must contain exactly 125 UINT16 words")
    return tuple(words)


def _u32(words: tuple[int, ...], offset: int) -> int:
    return (words[offset] << 16) | words[offset + 1]


def _u64(words: tuple[int, ...], offset: int) -> int:
    return (words[offset] << 48) | (words[offset + 1] << 32) | (
        words[offset + 2] << 16
    ) | words[offset + 3]
