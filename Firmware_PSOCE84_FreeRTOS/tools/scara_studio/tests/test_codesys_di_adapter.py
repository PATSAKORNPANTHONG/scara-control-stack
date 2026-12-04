from __future__ import annotations

import pytest

from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_VERSION,
    ControlFrameTracker,
)
from scara_studio.sfc.codesys_di_adapter import adapt_codesys_di_observation
from scara_studio.sfc.di_adapter import DIObservationUnavailable


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _frame(owner_session_id: int):
    words = [0] * FRAME_WORDS
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    _put_u32(words, 2, 2)
    _put_u32(words, 4, owner_session_id)
    words[15] = 0  # current PSoC source receipt age
    direct = [0] * 125
    direct[6:10] = [0xFEDC, 0xBA98, 0x7654, 0x3210]
    _put_u32(direct, 10, 7)
    _put_u32(direct, 12, 1000)
    direct[14] = 0x0003
    direct[15] = 1
    direct[71] = 1
    direct[80] = 8
    direct[90] = 40
    words[16:141] = direct
    _put_u32(words, 158, 2)
    return ControlFrameTracker(clock=lambda: 100.0).observe(
        words, observed_monotonic_s=100.0
    )


def test_codesys_di_adapter_requires_the_exact_control_owner_when_supplied() -> None:
    frame = _frame(0x12345678)
    with pytest.raises(DIObservationUnavailable, match="exact CODESYS owner"):
        adapt_codesys_di_observation(
            frame, session_id="codesys-owner-unspecified", received_at_ms=100_000,
        )
    observation = adapt_codesys_di_observation(
        frame,
        session_id="codesys-owner-12345678",
        received_at_ms=100_000,
        expected_owner_session_id=0x12345678,
    )
    assert observation.valid

    with pytest.raises(DIObservationUnavailable, match="owner session"):
        adapt_codesys_di_observation(
            frame,
            session_id="codesys-owner-87654321",
            received_at_ms=100_000,
            expected_owner_session_id=0x87654321,
        )

    for unavailable_owner in (None, 0, True, 0x1_0000_0000):
        with pytest.raises(DIObservationUnavailable, match="exact CODESYS owner"):
            adapt_codesys_di_observation(
                frame,
                session_id="codesys-owner-unavailable",
                received_at_ms=100_000,
                expected_owner_session_id=unavailable_owner,
            )
