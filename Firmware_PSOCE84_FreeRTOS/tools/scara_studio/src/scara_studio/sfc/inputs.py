"""DI acquisition evidence, separate from transport frame generations.

Legacy map-v7 frames cannot construct this evidence: the acquisition identity
must originate at the DI producer and remain bound to image and quality.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


_DIAGNOSTIC_INTEGER_LIMIT = 0xFFFFFFFF


def _diagnostic_integer(value: int | None) -> str:
    """Render one bounded integer without including raw DI data."""
    if value is None:
        return "n/a"
    if value > _DIAGNOSTIC_INTEGER_LIMIT:
        return f">{_DIAGNOSTIC_INTEGER_LIMIT}"
    if value < -_DIAGNOSTIC_INTEGER_LIMIT:
        return f"<{-_DIAGNOSTIC_INTEGER_LIMIT}"
    return str(value)


@dataclass(frozen=True)
class DIObservation:
    """Coherent source sample with a conservative age at local receipt.

    source_age_ms includes the raw source age plus a bounded transport delay
    (for a request/response adapter, the full request RTT). Raw IR90 alone is
    insufficient: post-eligibility guards must exclude buffered older samples.
    Adapters without a defensible delay bound cannot construct trusted evidence.
    """
    session_id: str
    boot_epoch: str
    sample_sequence: int
    source_timestamp_ms: int
    image: int
    valid: bool
    source_age_ms: int
    received_at_ms: int
    map_version: int
    source_schema_version: int = 1

    def __post_init__(self) -> None:
        for name in ("session_id", "boot_epoch"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a nonempty identity")
        for name in ("sample_sequence", "source_timestamp_ms"):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
                raise ValueError(f"{name} must be UINT32")
        if type(self.image) is not int or not 0 <= self.image <= 0xFFFF:
            raise ValueError("DI image must be UINT16")
        if type(self.valid) is not bool:
            raise ValueError("valid must be boolean")
        for name in ("source_age_ms", "received_at_ms"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 0:
                raise ValueError(f"{name} must be nonnegative integer milliseconds")
        for name in ("map_version", "source_schema_version"):
            if type(getattr(self, name)) is not int or not 1 <= getattr(self, name) <= 0xFFFF:
                raise ValueError(f"{name} must be a positive UINT16 version")

    def level(self, channel: int) -> bool:
        if type(channel) is not int or not 1 <= channel <= 16:
            raise ValueError("DI channel must be 1..16")
        return bool(self.image & (1 << (channel - 1)))


class ObservationStatus(str, Enum):
    NEW = "new"
    DUPLICATE = "duplicate"
    UNAVAILABLE = "unavailable"
    IDENTITY_CHANGED = "identity_changed"


@dataclass(frozen=True)
class ObservationResult:
    status: ObservationStatus
    reason: str
    observation: DIObservation | None = None


class InputTracker:
    """Reject replay and broken observation continuity before guard evaluation.

    UNAVAILABLE clears continuity; the runtime must fault/stop, not recover the
    same run. Reset is only for an explicitly started new run/session.
    """

    def __init__(self, *, expected_map_version: int, max_age_ms: int = 700, max_gap_ms: int = 250):
        if type(expected_map_version) is not int or not 1 <= expected_map_version <= 0xFFFF:
            raise ValueError("expected_map_version must be explicitly negotiated")
        self.expected_map_version = expected_map_version
        for value in (max_age_ms, max_gap_ms):
            if type(value) is not int or value <= 0:
                raise ValueError("input budgets must be positive integer milliseconds")
        self.max_age_ms = max_age_ms
        self.max_gap_ms = max_gap_ms
        self._last: DIObservation | None = None
        self._identity: tuple[str, str] | None = None
        self._faulted = False

    def reset(self) -> None:
        self._last = None
        self._identity = None
        self._faulted = False

    def _diagnostic_context(
        self,
        cause: str,
        *,
        previous: DIObservation | None,
        sample: DIObservation | None,
        now_ms: int,
    ) -> str:
        old_elapsed = now_ms - previous.received_at_ms if previous is not None else None
        new_elapsed = now_ms - sample.received_at_ms if sample is not None else None
        receipt_gap = (
            sample.received_at_ms - previous.received_at_ms
            if previous is not None and sample is not None
            else None
        )
        sequence_delta = (
            (sample.sample_sequence - previous.sample_sequence) & 0xFFFFFFFF
            if previous is not None and sample is not None
            else None
        )
        source_gap = (
            (sample.source_timestamp_ms - previous.source_timestamp_ms) & 0xFFFFFFFF
            if previous is not None and sample is not None
            else None
        )
        old_age = previous.source_age_ms + old_elapsed if previous is not None else None
        new_age = sample.source_age_ms + new_elapsed if sample is not None else None

        fields = (
            ("cause", cause),
            ("old_seq", _diagnostic_integer(previous.sample_sequence if previous else None)),
            ("new_seq", _diagnostic_integer(sample.sample_sequence if sample else None)),
            ("seq_delta", _diagnostic_integer(sequence_delta)),
            ("seq_wrap", str(int(previous is not None and sample is not None and sample.sample_sequence < previous.sample_sequence))),
            ("old_source_ms", _diagnostic_integer(previous.source_timestamp_ms if previous else None)),
            ("new_source_ms", _diagnostic_integer(sample.source_timestamp_ms if sample else None)),
            ("source_gap_ms", _diagnostic_integer(source_gap)),
            ("source_wrap", str(int(previous is not None and sample is not None and sample.source_timestamp_ms < previous.source_timestamp_ms))),
            ("old_source_age_ms", _diagnostic_integer(previous.source_age_ms if previous else None)),
            ("new_source_age_ms", _diagnostic_integer(sample.source_age_ms if sample else None)),
            ("old_elapsed_ms", _diagnostic_integer(old_elapsed)),
            ("new_elapsed_ms", _diagnostic_integer(new_elapsed)),
            ("old_age_ms", _diagnostic_integer(old_age)),
            ("new_age_ms", _diagnostic_integer(new_age)),
            ("receipt_gap_ms", _diagnostic_integer(receipt_gap)),
            ("receipt_gap_limit_ms", _diagnostic_integer(self.max_gap_ms)),
            ("source_gap_limit_ms", _diagnostic_integer(self.max_gap_ms)),
            ("age_limit_ms", _diagnostic_integer(self.max_age_ms)),
        )
        return "DI continuity [" + ";".join(f"{name}={value}" for name, value in fields) + "]"

    def _reject(
        self,
        status: ObservationStatus,
        reason: str,
        *,
        cause: str,
        now_ms: int,
        sample: DIObservation | None = None,
    ) -> ObservationResult:
        reason = f"{reason}; {self._diagnostic_context(cause, previous=self._last, sample=sample, now_ms=now_ms)}"
        self._last = None
        self._faulted = True
        return ObservationResult(status, reason)

    def check(self, *, now_ms: int) -> ObservationResult:
        """Expire the last acquisition even when no transport frame arrives."""
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be monotonic integer milliseconds")
        if self._faulted:
            return ObservationResult(ObservationStatus.UNAVAILABLE, "input history invalidated; new run required")
        if self._last is None:
            return ObservationResult(ObservationStatus.UNAVAILABLE, "no acquisition available")
        elapsed = now_ms - self._last.received_at_ms
        if elapsed < 0 or elapsed > self.max_gap_ms or self._last.source_age_ms + elapsed >= self.max_age_ms:
            cause = "future_receipt" if elapsed < 0 else "receipt_gap" if elapsed > self.max_gap_ms else "age"
            return self._reject(
                ObservationStatus.UNAVAILABLE,
                "DI acquisition expired without a new sample",
                cause=cause,
                now_ms=now_ms,
            )
        return ObservationResult(ObservationStatus.DUPLICATE, "waiting for new acquisition")

    def accept(self, sample: DIObservation, *, now_ms: int) -> ObservationResult:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be monotonic integer milliseconds")
        if self._faulted:
            return ObservationResult(ObservationStatus.UNAVAILABLE, "input history invalidated; new run required")
        identity = (sample.session_id, sample.boot_epoch)
        if sample.map_version != self.expected_map_version or sample.source_schema_version != 1:
            return self._reject(
                ObservationStatus.UNAVAILABLE,
                "DI map/source schema version mismatch",
                cause="map_schema",
                now_ms=now_ms,
                sample=sample,
            )
        if self._identity is not None and identity != self._identity:
            return self._reject(
                ObservationStatus.IDENTITY_CHANGED,
                "DI boot/session changed",
                cause="identity_change",
                now_ms=now_ms,
                sample=sample,
            )
        elapsed = now_ms - sample.received_at_ms
        if not sample.valid or elapsed < 0 or sample.source_age_ms + elapsed >= self.max_age_ms:
            cause = "quality" if not sample.valid else "future_receipt" if elapsed < 0 else "age"
            return self._reject(
                ObservationStatus.UNAVAILABLE,
                "DI quality/age unavailable",
                cause=cause,
                now_ms=now_ms,
                sample=sample,
            )
        previous = self._last
        if previous is not None:
            receipt_gap = sample.received_at_ms - previous.received_at_ms
            if receipt_gap < 0 or receipt_gap > self.max_gap_ms:
                cause = "receipt_order" if receipt_gap < 0 else "receipt_gap"
                return self._reject(
                    ObservationStatus.UNAVAILABLE,
                    "DI receipt gap exceeded",
                    cause=cause,
                    now_ms=now_ms,
                    sample=sample,
                )
            sequence_delta = (sample.sample_sequence - previous.sample_sequence) & 0xFFFFFFFF
            if sequence_delta == 0:
                if (sample.source_timestamp_ms, sample.image) != (previous.source_timestamp_ms, previous.image):
                    return self._reject(
                        ObservationStatus.UNAVAILABLE,
                        "DI identity reused with different data",
                        cause="duplicate_conflict",
                        now_ms=now_ms,
                        sample=sample,
                    )
                if now_ms - previous.received_at_ms > self.max_gap_ms:
                    return self._reject(
                        ObservationStatus.UNAVAILABLE,
                        "no new DI acquisition within gap budget",
                        cause="duplicate_timeout",
                        now_ms=now_ms,
                        sample=sample,
                    )
                return ObservationResult(ObservationStatus.DUPLICATE, "repeated acquisition; no guard progress")
            if sequence_delta > 0x7FFFFFFF:
                return self._reject(
                    ObservationStatus.UNAVAILABLE,
                    "old or ambiguous DI sequence",
                    cause="sequence_order",
                    now_ms=now_ms,
                    sample=sample,
                )
            source_gap = (sample.source_timestamp_ms - previous.source_timestamp_ms) & 0xFFFFFFFF
            if source_gap == 0 or source_gap > self.max_gap_ms:
                cause = "source_timestamp_duplicate" if source_gap == 0 else "source_gap"
                return self._reject(
                    ObservationStatus.UNAVAILABLE,
                    "DI acquisition time gap exceeded",
                    cause=cause,
                    now_ms=now_ms,
                    sample=sample,
                )
        self._identity = identity
        self._last = sample
        return ObservationResult(ObservationStatus.NEW, "new coherent acquisition", sample)
