"""Explicit, read-only access to the CODESYS visual-program status endpoint.

Construction has no side effects. The caller must opt in with ``connect`` and
must run this synchronous service from a worker thread. This class exposes no
Modbus write method, command mailbox, upload, or robot operation.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Protocol

from .protocol import ControlResult, RuntimeSnapshot
from .runtime_event_journal import EventJournalHeader, EventJournalRecord

UNAVAILABLE_SNAPSHOT_AGE_MS = float(0xFFFF_FFFF)


class ReadOnlyTransport(Protocol):
    def connect(self) -> None: ...

    def close(self) -> None: ...

    def read_extension_snapshot(self) -> tuple[ControlResult, RuntimeSnapshot]: ...


class LiveStatusError(RuntimeError):
    """Status is unavailable, incompatible, or internally inconsistent."""


@dataclass(frozen=True)
class LiveStatus:
    control: ControlResult
    runtime: RuntimeSnapshot
    received_monotonic_s: float
    generation_changed_monotonic_s: float | None = None
    control_generation_changed_monotonic_s: float | None = None
    event_journal_supported: bool = False
    event_journal_header: EventJournalHeader | None = None
    event_journal_records: tuple[EventJournalRecord, ...] = ()
    event_journal_gap: tuple[int, int] | None = None

    @property
    def snapshot_timestamp_monotonic_s(self) -> float:
        """Timestamp of the last observed PLC generation change."""
        if self.generation_changed_monotonic_s is not None:
            return self.generation_changed_monotonic_s
        # Compatibility for manually-created/legacy statuses without monitor history.
        return self.received_monotonic_s

    def snapshot_age_ms(self, now_monotonic_s: float) -> float:
        """Age of the oldest tracked PLC window, or the unavailable sentinel."""
        runtime_timestamp = self.snapshot_timestamp_monotonic_s
        control_timestamp = self.control_generation_changed_monotonic_s
        timestamps = [self.received_monotonic_s, runtime_timestamp]
        if control_timestamp is not None:
            timestamps.append(control_timestamp)
        if (
            not math.isfinite(now_monotonic_s)
            or any(
                not math.isfinite(timestamp) or timestamp > now_monotonic_s
                for timestamp in timestamps
            )
        ):
            # Keep the unavailable result finite for UI code that formats ages
            # as integers, while ensuring it exceeds every freshness limit.
            return UNAVAILABLE_SNAPSHOT_AGE_MS

        runtime_age = (now_monotonic_s - runtime_timestamp) * 1000.0
        if control_timestamp is None:
            return runtime_age
        control_age = (now_monotonic_s - control_timestamp) * 1000.0
        return max(runtime_age, control_age)

    @property
    def control_snapshot_best_effort(self) -> bool:
        """Whether this zero-capability control payload is unsequenced diagnostics."""
        return self.control.snapshot_generation is None

    @property
    def prototype_read_only(self) -> bool:
        """Whether this status belongs to the uncommissioned read-only prototype."""
        return (
            self.control.boot_id == 0
            and self.runtime.boot_id == 0
            and self.control.capabilities == 0
        )


class ReadOnlyLiveMonitor:
    """Read the extension's result and runtime windows without issuing writes."""

    def __init__(self, transport: ReadOnlyTransport, *, clock=time.monotonic) -> None:
        self._transport = transport
        self._clock = clock
        self._connected = False
        self._last_boot_id: int | None = None
        self._last_generation: int | None = None
        self._generation_changed_monotonic_s: float | None = None
        self._last_control_generation: int | None = None
        self._control_generation_changed_monotonic_s: float | None = None
        self._last_poll_monotonic_s: float | None = None
        self._event_journal_key: tuple[int, int] | None = None
        self._event_journal_cursor: int | None = None
        self._last_event_journal_header: EventJournalHeader | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    def connect(self) -> LiveStatus:
        """Connect only when explicitly called, then perform one read-only poll."""
        if self._connected:
            return self.poll()
        try:
            self._transport.connect()
            self._connected = True
            return self.poll()
        except Exception:
            self.close()
            raise

    def poll(self) -> LiveStatus:
        if not self._connected:
            raise LiveStatusError("Monitor is disconnected; call connect explicitly")
        try:
            control, runtime = self._transport.read_extension_snapshot()
        except Exception as exc:
            raise LiveStatusError(f"Read-only status poll failed: {exc}") from exc
        prototype_read_only = (
            control.boot_id == 0
            and runtime.boot_id == 0
            and control.capabilities == 0
        )
        if not prototype_read_only:
            if not control.boot_id or control.boot_id != runtime.boot_id:
                raise LiveStatusError("Control/runtime boot identity mismatch")
            if control.session_id != runtime.session_id:
                raise LiveStatusError("Control/runtime session identity mismatch")
            if (control.active_revision != runtime.program_revision or
                    control.active_crc32 != runtime.image_crc32):
                raise LiveStatusError("Control/runtime active program identity mismatch")
            if control.calibration_fingerprint != runtime.calibration_fingerprint:
                raise LiveStatusError("Control/runtime calibration fingerprint mismatch")
            if control.tool_fingerprint != runtime.tool_fingerprint:
                raise LiveStatusError("Control/runtime tool fingerprint mismatch")
        now = self._clock()
        if not math.isfinite(now):
            raise LiveStatusError("Monotonic clock returned an invalid sample time")
        if (
            self._last_poll_monotonic_s is not None
            and now < self._last_poll_monotonic_s
        ):
            raise LiveStatusError("Monotonic clock moved backwards during monitoring")
        if self._last_boot_id is not None and control.boot_id != self._last_boot_id:
            raise LiveStatusError(
                "PLC boot identity changed during monitoring; reconnect required"
            )

        if (
            type(runtime.generation) is not int
            or not 2 <= runtime.generation <= 0xFFFF_FFFE
            or runtime.generation & 1
        ):
            raise LiveStatusError(
                "PLC runtime generation is zero, odd, or outside U32"
            )
        control_generation = control.snapshot_generation
        if control_generation is None:
            if control.capabilities:
                raise LiveStatusError(
                    "Nonzero capabilities require a guarded control snapshot"
                )
        elif (
            type(control_generation) is not int
            or not 2 <= control_generation <= 0xFFFF_FFFE
            or control_generation & 1
        ):
            raise LiveStatusError("PLC control generation is zero, odd, or outside U32")

        if (
            not prototype_read_only
            and self._last_generation is not None
            and runtime.generation < self._last_generation
        ):
            raise LiveStatusError("PLC runtime generation moved backwards without a boot change")
        if (
            control_generation is not None
            and not prototype_read_only
            and self._last_control_generation is not None
            and control_generation < self._last_control_generation
        ):
            raise LiveStatusError(
                "PLC control generation moved backwards without a boot change"
            )

        if prototype_read_only:
            # The prototype has no commissioned boot/session identity with
            # which event records could be safely correlated.
            event_supported = False
            event_header = None
            event_records = ()
            event_gap = None
            event_state = (None, None, None)
        else:
            try:
                (
                    event_supported,
                    event_header,
                    event_records,
                    event_gap,
                    event_state,
                ) = self._poll_event_journal(control, runtime)
            except LiveStatusError:
                raise
            except Exception as exc:
                raise LiveStatusError(f"Read-only event journal poll failed: {exc}") from exc

        # Commit observation history atomically only after the whole pair has
        # passed validation. A rejected mixed pair must not poison either
        # window's baseline for the next complete read.
        if runtime.generation != self._last_generation:
            self._generation_changed_monotonic_s = now
        self._last_generation = runtime.generation
        if control_generation is not None:
            if control_generation != self._last_control_generation:
                self._control_generation_changed_monotonic_s = now
            self._last_control_generation = control_generation
        self._last_boot_id = control.boot_id
        self._last_poll_monotonic_s = now
        (
            self._event_journal_key,
            self._event_journal_cursor,
            self._last_event_journal_header,
        ) = event_state
        return LiveStatus(
            control,
            runtime,
            now,
            generation_changed_monotonic_s=self._generation_changed_monotonic_s,
            control_generation_changed_monotonic_s=(
                self._control_generation_changed_monotonic_s
            ),
            event_journal_supported=event_supported,
            event_journal_header=event_header,
            event_journal_records=event_records,
            event_journal_gap=event_gap,
        )

    def _poll_event_journal(
        self, control: ControlResult, runtime: RuntimeSnapshot
    ) -> tuple[
        bool,
        EventJournalHeader | None,
        tuple[EventJournalRecord, ...],
        tuple[int, int] | None,
        tuple[
            tuple[int, int] | None,
            int | None,
            EventJournalHeader | None,
        ],
    ]:
        """Read a bounded event batch and stage cursor changes until validated."""
        read_header = getattr(self._transport, "read_event_journal_header", None)
        read_records = getattr(self._transport, "read_event_journal_records", None)
        if not callable(read_header) or not callable(read_records):
            return False, None, (), None, (None, None, None)

        last_bracket_error: Exception | None = None
        for attempt in range(3):
            try:
                header = read_header()
            except Exception as exc:  # noqa: BLE001 - restart the failed bracket
                last_bracket_error = exc
                if attempt + 1 < 3:
                    continue
                break
            if header is None:
                # The all-zero legacy header is the only supported fallback signal.
                return False, None, (), None, (None, None, None)
            self._validate_event_header_identity(header, control, runtime)

            key = (header.boot_id, header.session_id)
            same_key = key == self._event_journal_key
            if same_key and self._last_event_journal_header is not None:
                self._validate_event_header_progression(
                    self._last_event_journal_header, header
                )

            cursor = self._event_journal_cursor if same_key else None
            if cursor is None:
                cursor = header.oldest_sequence - 1
                if header.oldest_sequence > 1:
                    gap = (1, header.oldest_sequence - 1)
                    return True, header, (), gap, (key, cursor, header)

            if cursor < header.oldest_sequence - 1:
                gap = (cursor + 1, header.oldest_sequence - 1)
                cursor = header.oldest_sequence - 1
                return True, header, (), gap, (key, cursor, header)
            if cursor >= header.next_sequence:
                raise LiveStatusError("Event journal cursor is beyond the published sequence range")

            first_sequence = cursor + 1
            last_sequence = min(
                header.next_sequence - 1,
                cursor + 5,
            )
            if first_sequence > last_sequence:
                return True, header, (), None, (key, cursor, header)

            sequences = tuple(range(first_sequence, last_sequence + 1))
            try:
                records = tuple(read_records(sequences))
                if len(records) != len(sequences) or any(
                    record.sequence != expected
                    for record, expected in zip(records, sequences)
                ):
                    raise LiveStatusError(
                        "Event journal record page does not match its requested sequence range"
                    )

                # Bracket the whole logical page, including both FC04 segments
                # when the sequence range crosses the ring boundary.
                after = read_header()
                if after is None:
                    raise LiveStatusError(
                        "Event journal header changed during a record page"
                    )
                self._validate_event_header_identity(after, control, runtime)
                self._validate_event_header_progression(header, after)
                if after != header:
                    raise LiveStatusError(
                        "Event journal header changed during a record page"
                    )
            except Exception as exc:  # noqa: BLE001 - retry the whole failed page bracket
                last_bracket_error = exc
                if attempt + 1 < 3:
                    continue
                break

            return True, after, records, None, (key, last_sequence, after)

        raise LiveStatusError(
            "Event journal page did not stabilize after three "
            f"header-page-header attempts: {last_bracket_error}"
        ) from last_bracket_error

    @staticmethod
    def _validate_event_header_identity(
        header: EventJournalHeader,
        control: ControlResult,
        runtime: RuntimeSnapshot,
    ) -> None:
        if (
            header.boot_id != control.boot_id
            or header.boot_id != runtime.boot_id
            or header.session_id != control.session_id
            or header.session_id != runtime.session_id
        ):
            raise LiveStatusError("Event journal boot/session identity mismatch")
        if (
            type(header.oldest_sequence) is not int
            or type(header.next_sequence) is not int
            or not 1 <= header.oldest_sequence <= header.next_sequence <= 0x1_0000_0000
        ):
            raise LiveStatusError("Event journal sequence range is invalid")

    @staticmethod
    def _validate_event_header_progression(
        previous: EventJournalHeader, current: EventJournalHeader
    ) -> None:
        if (previous.boot_id, previous.session_id) != (current.boot_id, current.session_id):
            raise LiveStatusError("Event journal identity changed during a record read")
        if (
            current.generation < previous.generation
            or current.oldest_sequence < previous.oldest_sequence
            or current.next_sequence < previous.next_sequence
            or current.overwrite_count < previous.overwrite_count
        ):
            raise LiveStatusError("Event journal header progression moved backwards")
        if current.generation == previous.generation and current != previous:
            raise LiveStatusError("Event journal header changed without a generation advance")

    def close(self) -> None:
        try:
            self._transport.close()
        finally:
            self._connected = False
            self._last_boot_id = None
            self._last_generation = None
            self._generation_changed_monotonic_s = None
            self._last_control_generation = None
            self._control_generation_changed_monotonic_s = None
            self._last_poll_monotonic_s = None
            self._event_journal_key = None
            self._event_journal_cursor = None
            self._last_event_journal_header = None
