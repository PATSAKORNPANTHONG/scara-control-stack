"""Project validated PLC runtime events into read-only UI events."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from enum import Enum

from .compiler import CompileResult, InstructionLocation
from .live_monitor import LiveStatus
from .protocol import ProgramState
from .runtime_event_journal import EventJournalKind, EventJournalRecord

MAX_SNAPSHOT_AGE_MS = 1500


class LiveRuntimeEventKind(str, Enum):
    COMPLETION = "completion"
    PROGRAM_COMPLETION = "program_completion"
    FAILURE = "failure"
    FAILURE_CONFIRMATION = "failure_confirmation"
    GAP = "gap"


@dataclass(frozen=True)
class LiveRuntimeEvent:
    """One observed PLC event or an explicit notice that history is missing."""

    kind: LiveRuntimeEventKind
    message: str
    boot_id: int
    session_id: int
    run_id: int
    program_revision: int
    image_crc32: int
    pc: int
    source_node_id: str | None = None
    occurrence_ordinal: int | None = None
    action_id: int | None = None
    action_result: int | None = None


def _fresh_status(status: LiveStatus, now: float) -> bool:
    received = status.received_monotonic_s
    snapshot = status.snapshot_timestamp_monotonic_s
    if not math.isfinite(now) or not math.isfinite(received) or not math.isfinite(snapshot):
        return False
    if received > now or snapshot > now:
        return False
    snapshot_age_ms = status.snapshot_age_ms(now)
    transport_age_ms = (now - received) * 1000.0
    return (
        0 <= snapshot_age_ms <= MAX_SNAPSHOT_AGE_MS
        and 0 <= transport_age_ms <= MAX_SNAPSHOT_AGE_MS
    )


def _matching_stream_key(
    status: LiveStatus,
    compiled: CompileResult,
) -> tuple[int, int, int, int, int, int] | None:
    """Validate session and image identity before interpreting runtime ordinals."""
    control = status.control
    runtime = status.runtime
    if (
        control.boot_id == 0
        or control.session_id == 0
        or runtime.run_id == 0
        or control.boot_id != runtime.boot_id
        or control.session_id != runtime.session_id
        or control.active_revision != runtime.program_revision
        or control.active_crc32 != runtime.image_crc32
        or runtime.program_revision != compiled.revision
        or runtime.image_crc32 != compiled.image_crc32
        or runtime.instruction_count != compiled.instruction_count
        or len(compiled.locations) != compiled.instruction_count
    ):
        return None
    return (
        runtime.boot_id,
        runtime.session_id,
        runtime.run_id,
        runtime.program_revision,
        runtime.image_crc32,
        runtime.instruction_count,
    )


def _matching_completed_location(
    status: LiveStatus,
    compiled: CompileResult,
) -> tuple[int, InstructionLocation, bool] | None:
    """Map the completed PC and completed source/occurrence identity exactly."""
    runtime = status.runtime
    pc = runtime.last_completed_pc
    if not 0 <= pc < len(compiled.locations):
        return None
    location = compiled.locations[pc]
    if location.source_node_id is not None:
        if (
            runtime.completed_source_ordinal != location.source_ordinal
            or runtime.completed_occurrence_ordinal != location.occurrence_ordinal
        ):
            return None
        return pc, location, False

    # END has no user source identity. The protocol permits its result to use
    # the last user row at or before END, but only after the run reaches DONE.
    if runtime.program_state != ProgramState.DONE:
        return None
    prior_locations = tuple(
        candidate
        for candidate in compiled.locations[: pc + 1]
        if candidate.source_node_id is not None
    )
    if not prior_locations:
        return None
    location = prior_locations[-1]
    if (
        runtime.completed_source_ordinal != location.source_ordinal
        or runtime.completed_occurrence_ordinal != location.occurrence_ordinal
    ):
        return None
    return pc, location, True


def _matching_failure_location(
    status: LiveStatus,
    compiled: CompileResult,
) -> tuple[int, InstructionLocation] | None:
    """Map a failure only to the exact still-held active action identity."""
    runtime = status.runtime
    result = runtime.last_action_result
    if result not in (2, 3, 4, 5) or runtime.action_id == 0:
        return None
    try:
        state = ProgramState(runtime.program_state)
    except ValueError:
        return None
    if state not in (ProgramState.STOPPING, ProgramState.ABORTED, ProgramState.FAULT):
        return None
    # The sequencer reaches ABORTED only after a confirmed STOP for result 4.
    # In STOPPING, even result 4 remains pending until the stop monitor confirms.
    if state == ProgramState.ABORTED and result != 4:
        return None

    pc = runtime.active_pc
    if not 0 <= pc < len(compiled.locations):
        return None
    location = compiled.locations[pc]
    if (
        location.source_node_id is None
        or runtime.source_ordinal != location.source_ordinal
        or runtime.occurrence_ordinal != location.occurrence_ordinal
    ):
        return None
    return pc, location


_FAILURE_LABELS = {
    2: "REJECTED",
    3: "TIMEOUT",
    4: "ABORTED",
    5: "FAULT",
}


class LiveRuntimeEventProjector:
    """Project the durable event journal, or legacy latches for old servers.

    Journal records are durable within a boot/session and deduplicated by their
    event sequence. Older servers retain the latest-result latches; their gap
    notices never fabricate unobserved transitions.
    """

    def __init__(self) -> None:
        self._stream_key: tuple[int, int, int, int, int, int] | None = None
        self._last_pc: int | None = None
        self._success_identities: set[tuple[int, int, int]] = set()
        self._failure_identities: set[tuple[int, int]] = set()
        self._pending_failure_identities: set[tuple[int, int]] = set()
        self._confirmed_failure_identities: set[tuple[int, int]] = set()
        self._history_gap_reported = False
        self._journal_stream_key: tuple[int, int] | None = None
        self._journal_next_sequence = 1
        self._journal_seen: set[tuple[int, int, int]] = set()
        self._journal_error_key: tuple[int, int, str] | None = None

    @staticmethod
    def _gap_event(
        status: LiveStatus,
        *,
        first_missing_pc: int,
        last_missing_pc: int,
        observed_pc: int,
        partial_history: bool = False,
    ) -> LiveRuntimeEvent:
        runtime = status.runtime
        if partial_history:
            detail = (
                f"PCs 0..{last_missing_pc} predate the first observed completion at "
                f"PC {observed_pc}; their individual results cannot be recovered"
            )
        else:
            detail = (
                f"PCs {first_missing_pc}..{last_missing_pc} were not observed before "
                f"completion at PC {observed_pc}"
            )
        return LiveRuntimeEvent(
            kind=LiveRuntimeEventKind.GAP,
            message=(
                f"PLC completion history gap · run {runtime.run_id} · {detail} "
                "(the PLC exposes only the latest-completion latch)."
            ),
            boot_id=runtime.boot_id,
            session_id=runtime.session_id,
            run_id=runtime.run_id,
            program_revision=runtime.program_revision,
            image_crc32=runtime.image_crc32,
            pc=observed_pc,
        )

    def observe(
        self,
        status: LiveStatus | None,
        compiled: CompileResult | None,
        *,
        now_monotonic_s: float | None = None,
    ) -> tuple[LiveRuntimeEvent, ...]:
        """Project one fresh snapshot, preferring its journal when supported."""
        if status is None or compiled is None:
            return ()
        now = time.monotonic() if now_monotonic_s is None else now_monotonic_s
        if not _fresh_status(status, now):
            return ()
        journal_supported = getattr(status, "event_journal_supported", False)
        if journal_supported is True:
            return self._observe_journal(status, compiled)
        if journal_supported is not False:
            return self._journal_error_event(
                status,
                "event journal support flag is malformed; feed rejected",
            )
        return self._observe_latches(status, compiled)

    @staticmethod
    def _journal_gap_event(
        status: LiveStatus,
        *,
        first_missing_sequence: int,
        last_missing_sequence: int,
        detail: str,
    ) -> LiveRuntimeEvent:
        runtime = status.runtime
        return LiveRuntimeEvent(
            kind=LiveRuntimeEventKind.GAP,
            message=(
                f"PLC event journal history gap · boot {runtime.boot_id} · "
                f"session {runtime.session_id} · events {first_missing_sequence}.."
                f"{last_missing_sequence} {detail}; individual results cannot be recovered."
            ),
            boot_id=runtime.boot_id,
            session_id=runtime.session_id,
            run_id=runtime.run_id,
            program_revision=runtime.program_revision,
            image_crc32=runtime.image_crc32,
            pc=0xFFFF,
        )

    @staticmethod
    def _journal_status_error(
        status: LiveStatus,
        message: str,
    ) -> LiveRuntimeEvent:
        runtime = status.runtime
        return LiveRuntimeEvent(
            kind=LiveRuntimeEventKind.GAP,
            message=f"PLC event journal feed error · {message}",
            boot_id=runtime.boot_id,
            session_id=runtime.session_id,
            run_id=runtime.run_id,
            program_revision=runtime.program_revision,
            image_crc32=runtime.image_crc32,
            pc=0xFFFF,
        )

    def _journal_error_event(
        self,
        status: LiveStatus,
        message: str,
    ) -> tuple[LiveRuntimeEvent, ...]:
        runtime = status.runtime
        key = (runtime.boot_id, runtime.session_id, message)
        if key == self._journal_error_key:
            return ()
        self._journal_error_key = key
        return (self._journal_status_error(status, message),)

    @staticmethod
    def _record_state_name(record: EventJournalRecord) -> str | None:
        try:
            return ProgramState(record.program_state).name
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _record_failure_label(record: EventJournalRecord) -> str:
        return _FAILURE_LABELS.get(record.action_result, f"RESULT {record.action_result}")

    @staticmethod
    def _valid_record_semantics(
        record: EventJournalRecord,
        kind: EventJournalKind,
    ) -> bool:
        try:
            state = ProgramState(record.program_state)
        except (TypeError, ValueError):
            return False
        if record.source_ordinal == 0 and record.occurrence_ordinal != 0:
            return False
        if record.action_result != 0 and record.action_id == 0:
            return False
        if record.action_id != 0 and record.action_result == 0:
            return False
        if kind == EventJournalKind.ACTION_FAILURE_PENDING_STOP:
            return (
                record.pc != 0xFFFF
                and record.action_id != 0
                and record.source_ordinal != 0
                and record.action_result in (2, 3, 4, 5)
                and state == ProgramState.STOPPING
            )
        if kind == EventJournalKind.TERMINAL_ACTION_FAILURE:
            return (
                record.pc != 0xFFFF
                and record.action_id != 0
                and record.source_ordinal != 0
                and record.action_result in (2, 3, 4, 5)
                and state in (ProgramState.ABORTED, ProgramState.FAULT)
            )
        if kind == EventJournalKind.INSTRUCTION_COMPLETION:
            return (
                record.pc != 0xFFFF
                and record.source_ordinal != 0
                and record.action_result in (0, 1)
            )
        if kind == EventJournalKind.PROGRAM_COMPLETION:
            return (
                record.pc != 0xFFFF
                and state == ProgramState.DONE
                and record.action_id == 0
                and record.action_result == 0
                and record.source_ordinal == 0
                and record.occurrence_ordinal == 0
            )
        if kind == EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION:
            return (
                record.pc == 0xFFFF
                and record.action_id == 0
                and record.action_result == 0
                and record.source_ordinal == 0
                and record.occurrence_ordinal == 0
            )
        return record.action_id == 0 and record.action_result == 0

    @staticmethod
    def _mapped_record_location(
        record: EventJournalRecord,
        compiled: CompileResult,
    ) -> tuple[int, InstructionLocation] | None:
        """Return a block only for an exact local image/PC/source/occurrence match."""
        if (
            record.program_revision != compiled.revision
            or record.image_crc32 != compiled.image_crc32
            or not 0 <= record.pc < len(compiled.locations)
        ):
            return None
        location = compiled.locations[record.pc]
        if (
            location.source_node_id is None
            or record.source_ordinal != location.source_ordinal
            or record.occurrence_ordinal != location.occurrence_ordinal
        ):
            return None
        return record.pc, location

    @staticmethod
    def _is_exact_synthetic_end(
        record: EventJournalRecord,
        compiled: CompileResult,
    ) -> bool:
        if (
            record.program_revision != compiled.revision
            or record.image_crc32 != compiled.image_crc32
            or record.action_id != 0
            or record.source_ordinal != 0
            or record.occurrence_ordinal != 0
            or record.pc != compiled.instruction_count - 1
            or record.pc < 0
            or record.pc >= len(compiled.locations)
            or LiveRuntimeEventProjector._record_state_name(record) != ProgramState.DONE.name
        ):
            return False
        return compiled.locations[record.pc].source_node_id is None

    @staticmethod
    def _event_from_record(
        status: LiveStatus,
        compiled: CompileResult,
        record: EventJournalRecord,
        kind: EventJournalKind,
    ) -> LiveRuntimeEvent:
        run_id = record.run_id
        pc = record.pc
        state_name = LiveRuntimeEventProjector._record_state_name(record)
        mapped = LiveRuntimeEventProjector._mapped_record_location(record, compiled)
        source_node_id: str | None = None
        occurrence_ordinal: int | None = None

        if kind == EventJournalKind.INSTRUCTION_COMPLETION:
            if mapped is None:
                message = f"PLC completion · run {run_id} · PC {pc}"
            else:
                _, location = mapped
                source_node_id = location.source_node_id
                occurrence_ordinal = location.occurrence_ordinal
                message = (
                    f"PLC completion · run {run_id} · block {source_node_id} · "
                    f"occurrence {occurrence_ordinal} · PC {pc}"
                )
        elif kind == EventJournalKind.PROGRAM_COMPLETION:
            if LiveRuntimeEventProjector._is_exact_synthetic_end(record, compiled):
                message = f"PLC program completion · run {run_id} · DONE at synthetic END PC {pc}"
            else:
                message = f"PLC program completion · run {run_id} · PC {pc}"
        elif kind == EventJournalKind.ACTION_FAILURE_PENDING_STOP:
            suffix = f" · program {state_name}" if state_name else ""
            if mapped is None:
                detail = f" · action {record.action_id} · PC {pc}"
            else:
                _, location = mapped
                source_node_id = location.source_node_id
                occurrence_ordinal = location.occurrence_ordinal
                detail = (
                    f" · action {record.action_id} · block {source_node_id} · "
                    f"occurrence {occurrence_ordinal} · PC {pc}"
                )
            message = (
                f"PLC action failure pending stop · {LiveRuntimeEventProjector._record_failure_label(record)}"
                f" · run {run_id}{detail}{suffix}"
            )
        elif kind == EventJournalKind.TERMINAL_ACTION_FAILURE:
            suffix = f" · program {state_name}" if state_name else ""
            if mapped is None:
                detail = f" · action {record.action_id} · PC {pc}"
            else:
                _, location = mapped
                source_node_id = location.source_node_id
                occurrence_ordinal = location.occurrence_ordinal
                detail = (
                    f" · action {record.action_id} · block {source_node_id} · "
                    f"occurrence {occurrence_ordinal} · PC {pc}"
                )
            message = (
                f"PLC terminal action failure · {LiveRuntimeEventProjector._record_failure_label(record)}"
                f" · run {run_id}{detail}{suffix}"
            )
        elif kind == EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION:
            message = f"PLC STOP confirmed without active action · run {run_id}"
        else:
            suffix = f" · program {state_name}" if state_name else ""
            if mapped is None:
                detail = f" · PC {pc}"
            else:
                _, location = mapped
                source_node_id = location.source_node_id
                occurrence_ordinal = location.occurrence_ordinal
                detail = (
                    f" · block {source_node_id} · occurrence {occurrence_ordinal} · PC {pc}"
                )
            message = f"PLC non-action fault · error {record.error_code} · run {run_id}{detail}{suffix}"

        return LiveRuntimeEvent(
            kind=(
                LiveRuntimeEventKind.COMPLETION
                if kind == EventJournalKind.INSTRUCTION_COMPLETION
                else LiveRuntimeEventKind.PROGRAM_COMPLETION
                if kind == EventJournalKind.PROGRAM_COMPLETION
                else LiveRuntimeEventKind.FAILURE
                if kind in (
                    EventJournalKind.ACTION_FAILURE_PENDING_STOP,
                    EventJournalKind.TERMINAL_ACTION_FAILURE,
                    EventJournalKind.NON_ACTION_FAULT,
                )
                else LiveRuntimeEventKind.FAILURE_CONFIRMATION
            ),
            message=message,
            boot_id=status.event_journal_header.boot_id,
            session_id=status.event_journal_header.session_id,
            run_id=record.run_id,
            program_revision=record.program_revision,
            image_crc32=record.image_crc32,
            pc=record.pc,
            source_node_id=source_node_id,
            occurrence_ordinal=occurrence_ordinal,
            action_id=record.action_id or None,
            action_result=record.action_result,
        )

    def _observe_journal(
        self,
        status: LiveStatus,
        compiled: CompileResult,
    ) -> tuple[LiveRuntimeEvent, ...]:
        header = getattr(status, "event_journal_header", None)
        if header is None:
            return self._journal_error_event(status, "supported feed has no journal header")

        control = status.control
        runtime = status.runtime
        header_boot = getattr(header, "boot_id", None)
        header_session = getattr(header, "session_id", None)
        header_generation = getattr(header, "generation", None)
        oldest = getattr(header, "oldest_sequence", None)
        next_sequence = getattr(header, "next_sequence", None)
        capacity = getattr(header, "capacity", None)
        flags = getattr(header, "flags", None)
        overwrite_count = getattr(header, "overwrite_count", None)
        if (
            type(header_boot) is not int
            or not 1 <= header_boot <= 0xFFFF_FFFF
            or type(header_session) is not int
            or not 0 <= header_session <= 0xFFFF_FFFF
            or header_boot != control.boot_id
            or header_boot != runtime.boot_id
            or header_session != control.session_id
            or header_session != runtime.session_id
            or control.boot_id != runtime.boot_id
            or control.session_id != runtime.session_id
            or type(header_generation) is not int
            or not 2 <= header_generation <= 0xFFFF_FFFE
            or header_generation & 1
            or type(oldest) is not int
            or not 1 <= oldest <= 0xFFFF_FFFF
            or type(next_sequence) is not int
            or not oldest <= next_sequence <= 0xFFFF_FFFF
            or type(capacity) is not int
            or capacity != 512
            or type(flags) is not int
            or not 0 <= flags <= 0x7
            or type(overwrite_count) is not int
            or not 0 <= overwrite_count <= 0xFFFF_FFFF
            or next_sequence - oldest > capacity
            or overwrite_count != min(oldest - 1, 0xFFFF_FFFF)
            or bool(flags & 0x1) != bool(overwrite_count)
            or bool(flags & 0x2) != (next_sequence == 0xFFFF_FFFF)
            or bool(flags & 0x4) != (header_generation == 0xFFFF_FFFE)
        ):
            return self._journal_error_event(
                status,
                "header identity, generation, or sequence range is malformed or mismatched",
            )

        self._journal_error_key = None
        stream_key = (header_boot, header_session)
        if stream_key != self._journal_stream_key:
            self._journal_stream_key = stream_key
            self._journal_next_sequence = 1
            self._journal_seen.clear()

        records = getattr(status, "event_journal_records", None)
        if not isinstance(records, tuple):
            return self._journal_error_event(status, "record collection is malformed")

        gap_ranges: list[tuple[int, int, str]] = []
        explicit_gap = getattr(status, "event_journal_gap", None)
        if explicit_gap is not None:
            if (
                not isinstance(explicit_gap, tuple)
                or len(explicit_gap) != 2
                or type(explicit_gap[0]) is not int
                or type(explicit_gap[1]) is not int
                or explicit_gap[0] < 1
                or explicit_gap[1] < explicit_gap[0]
                or explicit_gap[1] >= next_sequence
            ):
                return self._journal_error_event(status, "reported gap range is malformed")
            gap_ranges.append((explicit_gap[0], explicit_gap[1], "were reported unavailable"))

        expected = self._journal_next_sequence
        if oldest > expected:
            gap_ranges.append((expected, oldest - 1, "were overwritten before observation"))

        validated_records: list[tuple[int, EventJournalRecord, EventJournalKind]] = []
        for record in records:
            try:
                sequence = record.sequence
                kind = EventJournalKind(record.kind)
                valid = (
                    type(sequence) is int
                    and oldest <= sequence < next_sequence
                    and type(record.run_id) is int
                    and 0 <= record.run_id <= 0xFFFF_FFFF
                    and type(record.program_revision) is int
                    and 0 <= record.program_revision <= 0xFFFF_FFFF
                    and type(record.image_crc32) is int
                    and 0 <= record.image_crc32 <= 0xFFFF_FFFF
                    and type(record.pc) is int
                    and 0 <= record.pc <= 0xFFFF
                    and type(record.action_result) is int
                    and 0 <= record.action_result <= 5
                    and isinstance(record.program_state, int)
                    and not isinstance(record.program_state, bool)
                    and 0 <= record.program_state <= 0xFFFF
                    and type(record.error_code) is int
                    and 0 <= record.error_code <= 0xFFFF
                    and type(record.action_id) is int
                    and 0 <= record.action_id <= 0xFFFF_FFFF
                    and type(record.source_ordinal) is int
                    and 0 <= record.source_ordinal <= 0xFFFF_FFFF
                    and type(record.occurrence_ordinal) is int
                    and 0 <= record.occurrence_ordinal <= 0xFFFF_FFFF
                    and self._valid_record_semantics(record, kind)
                )
            except (AttributeError, TypeError, ValueError):
                valid = False
                sequence = None
            if not valid:
                return self._journal_error_event(
                    status,
                    "record is malformed or outside the retained sequence range",
                )
            validated_records.append((sequence, record, kind))
        validated_records.sort(key=lambda row: row[0])

        timeline: list[tuple[int, int, str, EventJournalRecord | None, EventJournalKind | None]] = []
        for first, last, detail in gap_ranges:
            first = max(first, expected)
            if first <= last:
                timeline.append((first, last, "gap", None, None))
        for sequence, record, kind in validated_records:
            timeline.append((sequence, sequence, "record", record, kind))
        timeline.sort(key=lambda row: (row[0], 0 if row[2] == "gap" else 1))

        events: list[LiveRuntimeEvent] = []
        for first, last, entry_type, record, kind in timeline:
            if last < expected:
                continue
            if first > expected:
                events.append(self._journal_gap_event(
                    status,
                    first_missing_sequence=expected,
                    last_missing_sequence=first - 1,
                    detail="were not present in the retained feed",
                ))
                expected = first
            if entry_type == "gap":
                if last >= expected:
                    events.append(self._journal_gap_event(
                        status,
                        first_missing_sequence=expected,
                        last_missing_sequence=last,
                        detail="were reported unavailable or overwritten",
                    ))
                    expected = last + 1
                continue
            assert record is not None and kind is not None
            identity = (header_boot, header_session, record.sequence)
            if identity not in self._journal_seen:
                events.append(self._event_from_record(status, compiled, record, kind))
                self._journal_seen.add(identity)
            expected = record.sequence + 1

        self._journal_next_sequence = max(self._journal_next_sequence, expected)
        for identity in tuple(self._journal_seen):
            if identity[2] < oldest:
                self._journal_seen.discard(identity)
        return tuple(events)

    def _observe_latches(
        self,
        status: LiveStatus,
        compiled: CompileResult,
    ) -> tuple[LiveRuntimeEvent, ...]:
        """Project the legacy latest-value latches once per identity."""
        stream_key = _matching_stream_key(status, compiled)
        if stream_key is None:
            return ()

        runtime = status.runtime
        events: list[LiveRuntimeEvent] = []
        if stream_key != self._stream_key:
            self._stream_key = stream_key
            self._last_pc = None
            self._success_identities.clear()
            self._failure_identities.clear()
            self._pending_failure_identities.clear()
            self._confirmed_failure_identities.clear()
            self._history_gap_reported = False

        first_stream_observation = not self._history_gap_reported and self._last_pc is None
        latched_pc = runtime.last_completed_pc
        if (
            first_stream_observation
            and 0 < latched_pc < compiled.instruction_count
        ):
            events.append(self._gap_event(
                status,
                first_missing_pc=0,
                last_missing_pc=latched_pc - 1,
                observed_pc=latched_pc,
                partial_history=True,
            ))
            self._history_gap_reported = True

        completed = _matching_completed_location(status, compiled)
        if completed is not None:
            pc, location, program_completion = completed
            if self._last_pc is None:
                if pc > 0 and not self._history_gap_reported:
                    events.append(self._gap_event(
                        status,
                        first_missing_pc=0,
                        last_missing_pc=pc - 1,
                        observed_pc=pc,
                        partial_history=True,
                    ))
                    self._history_gap_reported = True
                self._last_pc = pc
            elif pc > self._last_pc:
                if pc > self._last_pc + 1:
                    events.append(self._gap_event(
                        status,
                        first_missing_pc=self._last_pc + 1,
                        last_missing_pc=pc - 1,
                        observed_pc=pc,
                    ))
                self._last_pc = pc

            completion_identity = (
                pc,
                location.source_ordinal,
                location.occurrence_ordinal,
            )
            if completion_identity not in self._success_identities:
                self._success_identities.add(completion_identity)
                events.append(LiveRuntimeEvent(
                    kind=(
                        LiveRuntimeEventKind.PROGRAM_COMPLETION
                        if program_completion else LiveRuntimeEventKind.COMPLETION
                    ),
                    message=(
                        f"PLC program completion · run {runtime.run_id} · DONE at synthetic END PC {pc}"
                        if program_completion else (
                            f"PLC completion · run {runtime.run_id} · block "
                            f"{location.source_node_id} · occurrence "
                            f"{location.occurrence_ordinal} · PC {pc}"
                        )
                    ),
                    boot_id=runtime.boot_id,
                    session_id=runtime.session_id,
                    run_id=runtime.run_id,
                    program_revision=runtime.program_revision,
                    image_crc32=runtime.image_crc32,
                    pc=pc,
                    source_node_id=None if program_completion else location.source_node_id,
                    occurrence_ordinal=None if program_completion else location.occurrence_ordinal,
                ))

        failure = _matching_failure_location(status, compiled)
        if failure is not None:
            pc, location = failure
            failure_identity = (runtime.action_id, runtime.last_action_result)
            state = ProgramState(runtime.program_state)
            if failure_identity not in self._failure_identities:
                self._failure_identities.add(failure_identity)
                state_detail = (
                    "stop confirmation pending"
                    if state == ProgramState.STOPPING
                    else f"program {state.name}"
                )
                events.append(LiveRuntimeEvent(
                    kind=LiveRuntimeEventKind.FAILURE,
                    message=(
                        f"PLC action failure · {_FAILURE_LABELS[runtime.last_action_result]} · "
                        f"{state_detail} · run {runtime.run_id} · action {runtime.action_id} · "
                        f"block {location.source_node_id} · occurrence "
                        f"{location.occurrence_ordinal} · PC {pc}"
                    ),
                    boot_id=runtime.boot_id,
                    session_id=runtime.session_id,
                    run_id=runtime.run_id,
                    program_revision=runtime.program_revision,
                    image_crc32=runtime.image_crc32,
                    pc=pc,
                    source_node_id=location.source_node_id,
                    occurrence_ordinal=location.occurrence_ordinal,
                    action_id=runtime.action_id,
                    action_result=runtime.last_action_result,
                ))
            if state == ProgramState.STOPPING:
                self._pending_failure_identities.add(failure_identity)
            elif (
                state in (ProgramState.ABORTED, ProgramState.FAULT)
                and failure_identity in self._pending_failure_identities
                and failure_identity not in self._confirmed_failure_identities
            ):
                self._confirmed_failure_identities.add(failure_identity)
                events.append(LiveRuntimeEvent(
                    kind=LiveRuntimeEventKind.FAILURE_CONFIRMATION,
                    message=(
                        f"PLC action stop confirmed · program {state.name} · "
                        f"{_FAILURE_LABELS[runtime.last_action_result]} · run {runtime.run_id} · "
                        f"action {runtime.action_id} · block {location.source_node_id} · "
                        f"occurrence {location.occurrence_ordinal} · PC {pc}"
                    ),
                    boot_id=runtime.boot_id,
                    session_id=runtime.session_id,
                    run_id=runtime.run_id,
                    program_revision=runtime.program_revision,
                    image_crc32=runtime.image_crc32,
                    pc=pc,
                    source_node_id=location.source_node_id,
                    occurrence_ordinal=location.occurrence_ordinal,
                    action_id=runtime.action_id,
                    action_result=runtime.last_action_result,
                ))
        return tuple(events)
