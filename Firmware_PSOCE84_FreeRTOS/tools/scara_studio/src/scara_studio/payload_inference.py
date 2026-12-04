"""Immutable decoder for the optional CM55 payload inference result ABI."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

PAYLOAD_INFERENCE_RESULT_IR = 125
PAYLOAD_INFERENCE_RESULT_WORDS = 32
PAYLOAD_INFERENCE_MAGIC = 0x504C
PAYLOAD_INFERENCE_SCHEMA = 1
PAYLOAD_INFERENCE_MODEL_VERSION = 3
PAYLOAD_INFERENCE_WINDOW_SAMPLES = 55
PAYLOAD_OFFSET_DEFAULT_MG = -60_000
PAYLOAD_OFFSET_MIN_MG = -(1 << 31)
PAYLOAD_OFFSET_MAX_MG = (1 << 31) - 1
_MODEL_SAMPLE_COUNTS = {
    1: 150,
    2: 75,
    3: 55,
}

PAYLOAD_INFERENCE_IDLE = 0
PAYLOAD_INFERENCE_COLLECTING = 1
PAYLOAD_INFERENCE_WAIT_COMPLETION = 2
PAYLOAD_INFERENCE_VALID = 3
PAYLOAD_INFERENCE_ABORTED = 4
PAYLOAD_INFERENCE_ERROR = 5
PAYLOAD_INFERENCE_TERMINAL_STATES = frozenset(
    (PAYLOAD_INFERENCE_VALID, PAYLOAD_INFERENCE_ABORTED, PAYLOAD_INFERENCE_ERROR)
)
PAYLOAD_INFERENCE_REASON_MAX = 8
PAYLOAD_INFERENCE_REASON_SHORT = 3
PAYLOAD_INFERENCE_REASON_LABELS = {
    0: "none",
    1: "quality validation failed",
    2: "sample gap",
    PAYLOAD_INFERENCE_REASON_SHORT: "lift window was too short",
    4: "motion correlation failed",
    5: "inference runtime failed",
    6: "model output was nonfinite",
    7: "producer boot changed",
    8: "sample window overran",
}


def _u32(words: Sequence[int], offset: int) -> int:
    return (words[offset] << 16) | words[offset + 1]


def _i32(words: Sequence[int], offset: int) -> int:
    value = _u32(words, offset)
    return value - 0x1_0000_0000 if value & 0x8000_0000 else value


@dataclass(frozen=True, slots=True)
class PayloadInferenceResult:
    """Decoded result image; ``mass_g`` is present only for a validated VALID result."""

    state: int
    reason: int
    model_version: int
    sample_count: int
    tag_revision: int
    motion_sequence: int
    producer_boot: int
    session_id: int
    trial_id: int
    mass_mg: int
    first_sequence: int
    last_sequence: int
    timestamp_ms: int
    duration_us: int
    generation: int
    _schema: int = field(default=PAYLOAD_INFERENCE_SCHEMA, repr=False, compare=False)

    @property
    def valid(self) -> bool:
        return bool(
            self._schema == PAYLOAD_INFERENCE_SCHEMA
            and self.state == PAYLOAD_INFERENCE_VALID
            and self.reason == 0
            and _MODEL_SAMPLE_COUNTS.get(self.model_version) == self.sample_count
            and 1 <= self.tag_revision <= 0xFFFF
            and 1 <= self.motion_sequence <= 0xFFFF
            and 1 <= self.producer_boot <= 0xFFFF_FFFF
            and 1 <= self.session_id <= 0xFFFF_FFFF
            and 1 <= self.trial_id <= 0xFFFF_FFFF
            and -(1 << 31) <= self.mass_mg < (1 << 31)
            and 0 <= self.first_sequence <= 0xFFFF_FFFF
            and 0 <= self.last_sequence <= 0xFFFF_FFFF
            and 0 <= self.timestamp_ms <= 0xFFFF_FFFF
            and 0 <= self.duration_us <= 0xFFFF_FFFF
            and 0 < self.generation <= 0xFFFF_FFFF
            and self.generation % 2 == 0
        )

    @property
    def terminal(self) -> bool:
        return self.state in PAYLOAD_INFERENCE_TERMINAL_STATES

    @property
    def reason_label(self) -> str:
        return PAYLOAD_INFERENCE_REASON_LABELS.get(self.reason, "unknown inference reason")

    @property
    def mass_g(self) -> float | None:
        return self.mass_mg / 1000.0 if self.valid else None

    def matches_request(
        self,
        *,
        tag_revision: int,
        motion_sequence: int,
        session_id: int,
        trial_id: int,
        producer_boot: int | None = None,
    ) -> bool:
        """Check result ownership against the exact tag, move, and known boot."""

        return bool(
            self.terminal
            and self.state in PAYLOAD_INFERENCE_TERMINAL_STATES
            and self.tag_revision == tag_revision
            and self.motion_sequence == motion_sequence
            and self.session_id == session_id
            and self.trial_id == trial_id
            and self.producer_boot > 0
            and (producer_boot is None or self.producer_boot == producer_boot)
        )


def decode_payload_inference_words(
    words: object,
) -> PayloadInferenceResult | None:
    """Decode the 32-word high-word-first IR125 extension or return unavailable.

    Non-VALID lifecycle states are returned for runner correlation, but never
    expose their mass as a measurement. Unknown model versions, invalid v1
    schema/reserved data, and odd generations are rejected so unsupported or
    partially published images cannot escape.
    """

    if type(words) not in (tuple, list) or len(words) != PAYLOAD_INFERENCE_RESULT_WORDS:
        return None
    if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in words):
        return None
    if words[0] != PAYLOAD_INFERENCE_MAGIC or words[1] != PAYLOAD_INFERENCE_SCHEMA:
        return None
    if words[2] not in range(PAYLOAD_INFERENCE_ERROR + 1):
        return None
    if words[3] > PAYLOAD_INFERENCE_REASON_MAX:
        return None
    if words[4] not in _MODEL_SAMPLE_COUNTS:
        return None
    if any(words[26:]):
        return None

    generation = _u32(words, 24)
    if generation & 1:
        return None
    result = PayloadInferenceResult(
        state=words[2],
        reason=words[3],
        model_version=words[4],
        sample_count=words[5],
        tag_revision=words[6],
        motion_sequence=words[7],
        producer_boot=_u32(words, 8),
        session_id=_u32(words, 10),
        trial_id=_u32(words, 12),
        mass_mg=_i32(words, 14),
        first_sequence=_u32(words, 16),
        last_sequence=_u32(words, 18),
        timestamp_ms=_u32(words, 20),
        duration_us=_u32(words, 22),
        generation=generation,
    )
    if result.state == PAYLOAD_INFERENCE_VALID and not result.valid:
        return None
    return result


__all__ = [
    "PAYLOAD_INFERENCE_RESULT_IR",
    "PAYLOAD_INFERENCE_RESULT_WORDS",
    "PAYLOAD_INFERENCE_MAGIC",
    "PAYLOAD_INFERENCE_SCHEMA",
    "PAYLOAD_INFERENCE_MODEL_VERSION",
    "PAYLOAD_INFERENCE_WINDOW_SAMPLES",
    "PAYLOAD_INFERENCE_IDLE",
    "PAYLOAD_INFERENCE_COLLECTING",
    "PAYLOAD_INFERENCE_WAIT_COMPLETION",
    "PAYLOAD_INFERENCE_VALID",
    "PAYLOAD_INFERENCE_ABORTED",
    "PAYLOAD_INFERENCE_ERROR",
    "PAYLOAD_INFERENCE_TERMINAL_STATES",
    "PAYLOAD_INFERENCE_REASON_LABELS",
    "PayloadInferenceResult",
    "decode_payload_inference_words",
]
