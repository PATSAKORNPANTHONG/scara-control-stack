"""DI evidence from the validated OPC UA control frame, never legacy monitor I/O."""

from __future__ import annotations

import math

from ..opcua_control import OpcUaControlFrame, OpcUaControlSchemaError, decode_control_frame
from .di_adapter import DIObservationUnavailable, adapt_direct_di_observation
from .inputs import DIObservation

def adapt_codesys_di_observation(
    frame: OpcUaControlFrame, *, session_id: str, received_at_ms: int,
    expected_owner_session_id: int | None = None,
) -> DIObservation:
    """Include PLC cache and complete UA response residence exactly once.

    ControlFrameTracker stamps the request-start clock and backdates the raw
    receipt by gateway_age_ms. For unchanged generations that timestamp stays
    fixed. Using its elapsed age at current receipt gives a conservative bound
    even when the response arrived later; it must never be restamped as fresh.
    """
    if not isinstance(frame, OpcUaControlFrame):
        raise DIObservationUnavailable("a validated CODESYS control frame is required")
    if (
        type(expected_owner_session_id) is not int
        or not 1 <= expected_owner_session_id <= 0xFFFF_FFFF
    ):
        raise DIObservationUnavailable("the exact CODESYS owner session id is unavailable")
    if frame.owner_session != expected_owner_session_id:
        raise DIObservationUnavailable(
            "CODESYS frame owner session does not match the captured owner"
        )
    if type(received_at_ms) is not int or received_at_ms < 0:
        raise DIObservationUnavailable("receipt time must be monotonic milliseconds")
    try:
        words = decode_control_frame(frame.words)
    except OpcUaControlSchemaError as exc:
        raise DIObservationUnavailable(f"invalid CODESYS control frame: {exc}") from exc
    generation = (words[2] << 16) | words[3]
    if generation != frame.generation:
        raise DIObservationUnavailable("CODESYS frame generation metadata does not match")
    raw_time = frame.raw_received_monotonic_s
    changed_time = frame.outer_changed_monotonic_s
    gateway_age = frame.gateway_age_ms
    if gateway_age is None or raw_time is None or any(
        type(value) not in (int, float) or not math.isfinite(value)
        for value in (raw_time, changed_time)
    ):
        raise DIObservationUnavailable("CODESYS source receipt age is unavailable")
    if raw_time > changed_time or abs((changed_time - raw_time) * 1000 - gateway_age) > 1:
        raise DIObservationUnavailable("CODESYS source receipt metadata is inconsistent")
    # floor/ceil conservatively include sub-millisecond request-start residence.
    elapsed_ms = received_at_ms - math.floor(raw_time * 1000)
    if received_at_ms < math.floor(changed_time * 1000) or elapsed_ms < 0:
        raise DIObservationUnavailable("CODESYS source receipt is ahead of the local clock")
    return adapt_direct_di_observation(
        dict(enumerate(frame.raw_words)),
        session_id=session_id,
        received_at_ms=received_at_ms,
        transport_age_bound_ms=max(1, elapsed_ms),
    )
