"""Read-only codec for the SCARA runtime event journal.

The codec validates one coherent 24-WORD header or one immutable 22-WORD
record. It performs no transport, retry, polling, or command operations.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import IntEnum

from .protocol import ProgramState, join_u32, words_to_bytes

EVENT_JOURNAL_MAGIC = 0x4556
EVENT_JOURNAL_VERSION = 1
EVENT_JOURNAL_HEADER_WORDS = 24
EVENT_JOURNAL_RECORD_WORDS = 22
EVENT_JOURNAL_CAPACITY = 512
EVENT_JOURNAL_MAX_U32 = 0xFFFF_FFFF
EVENT_JOURNAL_MAX_RECORD_SEQUENCE = EVENT_JOURNAL_MAX_U32 - 1
EVENT_JOURNAL_MAX_EVEN_GENERATION = 0xFFFF_FFFE

EVENT_JOURNAL_FLAG_OVERWRITE = 1 << 0
EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED = 1 << 1
EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED = 1 << 2
EVENT_JOURNAL_KNOWN_FLAGS = (
    EVENT_JOURNAL_FLAG_OVERWRITE
    | EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED
    | EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED
)


class EventJournalUnsupported(ValueError):
    """The PLC does not publish the optional event-journal extension."""


class EventJournalKind(IntEnum):
    INSTRUCTION_COMPLETION = 1
    PROGRAM_COMPLETION = 2
    ACTION_FAILURE_PENDING_STOP = 3
    TERMINAL_ACTION_FAILURE = 4
    STOP_CONFIRMED_WITHOUT_ACTION = 5
    NON_ACTION_FAULT = 6


def _validated_words(source: Sequence[int], expected_count: int, label: str) -> tuple[int, ...]:
    """Return a fixed-size unsigned WORD tuple, rejecting bools as well."""
    words = tuple(source)
    if len(words) != expected_count:
        raise ValueError(f"{label} must be exactly {expected_count} WORDs")
    # Reuse the protocol's canonical validation for unsigned WORD types/range.
    words_to_bytes(words)
    return words


@dataclass(frozen=True)
class EventJournalHeader:
    generation: int
    boot_id: int
    session_id: int
    oldest_sequence: int
    next_sequence: int
    overwrite_count: int
    capacity: int
    flags: int

    @classmethod
    def from_words(cls, words: Sequence[int]) -> EventJournalHeader:
        """Decode a valid header; raise EventJournalUnsupported for all zeroes.

        The all-zero 24-WORD header is the protocol's explicit unsupported
        sentinel. Other malformed or unknown nonzero headers raise ValueError.
        """
        raw = _validated_words(words, EVENT_JOURNAL_HEADER_WORDS, "Event journal header")
        if not any(raw):
            raise EventJournalUnsupported("PLC does not publish the event journal")

        if raw[0] != EVENT_JOURNAL_MAGIC:
            raise ValueError("Event journal header magic is unsupported")
        if raw[1] != EVENT_JOURNAL_VERSION:
            raise ValueError("Event journal header version is unsupported")

        generation = join_u32(raw[2], raw[3])
        end_generation = join_u32(raw[16], raw[17])
        if generation != end_generation:
            raise ValueError("Event journal header generation markers mismatch")
        if not generation or generation & 1:
            raise ValueError("Event journal header generation is zero or odd/in progress")

        boot_id = join_u32(raw[4], raw[5])
        session_id = join_u32(raw[6], raw[7])
        oldest_sequence = join_u32(raw[8], raw[9])
        next_sequence = join_u32(raw[10], raw[11])
        overwrite_count = join_u32(raw[12], raw[13])
        capacity = raw[14]
        flags = raw[15]

        if boot_id == 0:
            raise ValueError("Event journal header requires a nonzero PLC boot ID")
        if any(raw[18:24]):
            raise ValueError("Event journal header reserved WORDs must be zero")
        if capacity != EVENT_JOURNAL_CAPACITY:
            raise ValueError("Event journal capacity must be exactly 512 entries")
        if flags & ~EVENT_JOURNAL_KNOWN_FLAGS:
            raise ValueError("Event journal header contains reserved flag bits")

        if oldest_sequence == 0 or next_sequence == 0:
            raise ValueError("Event journal sequences must be nonzero")
        if oldest_sequence > next_sequence:
            raise ValueError("Event journal oldest sequence exceeds next sequence")
        if next_sequence - oldest_sequence > capacity:
            raise ValueError("Event journal retained sequence range exceeds capacity")

        # Since the sequence starts at one and every discarded row is one
        # ring overwrite, the oldest retained value and overwrite count must
        # agree (with the latter saturating at U32_MAX).
        expected_overwrites = min(oldest_sequence - 1, EVENT_JOURNAL_MAX_U32)
        has_overwritten = bool(flags & EVENT_JOURNAL_FLAG_OVERWRITE)
        if overwrite_count != expected_overwrites or has_overwritten != bool(overwrite_count):
            raise ValueError("Event journal overwrite count, oldest sequence, and flag disagree")

        sequence_exhausted = bool(flags & EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED)
        if sequence_exhausted != (next_sequence == EVENT_JOURNAL_MAX_U32):
            raise ValueError("Event journal sequence exhaustion flag is inconsistent")
        generation_exhausted = bool(flags & EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED)
        if generation_exhausted != (generation == EVENT_JOURNAL_MAX_EVEN_GENERATION):
            raise ValueError("Event journal generation exhaustion flag is inconsistent")

        return cls(
            generation=generation,
            boot_id=boot_id,
            session_id=session_id,
            oldest_sequence=oldest_sequence,
            next_sequence=next_sequence,
            overwrite_count=overwrite_count,
            capacity=capacity,
            flags=flags,
        )


@dataclass(frozen=True)
class EventJournalRecord:
    sequence: int
    run_id: int
    program_revision: int
    image_crc32: int
    pc: int
    kind: EventJournalKind
    action_result: int
    program_state: ProgramState
    error_code: int
    action_id: int
    source_ordinal: int
    occurrence_ordinal: int

    @classmethod
    def from_words(
        cls,
        words: Sequence[int],
        expected_sequence: int,
    ) -> EventJournalRecord:
        """Decode one record only if both markers identify an assignable sequence."""
        if (type(expected_sequence) is not int
                or not 1 <= expected_sequence <= EVENT_JOURNAL_MAX_RECORD_SEQUENCE):
            raise ValueError("Expected event sequence must be in 1..0xFFFFFFFE")
        raw = _validated_words(words, EVENT_JOURNAL_RECORD_WORDS, "Event journal record")

        start_sequence = join_u32(raw[0], raw[1])
        end_sequence = join_u32(raw[20], raw[21])
        if start_sequence != expected_sequence or end_sequence != expected_sequence:
            raise ValueError("Event journal record sequence markers do not match expected sequence")

        try:
            kind = EventJournalKind(raw[9])
        except ValueError as exc:
            raise ValueError("Event journal record kind is unsupported") from exc
        action_result = raw[10]
        if action_result not in (0, 1, 2, 3, 4, 5):
            raise ValueError("Event journal record action result is unsupported")
        try:
            program_state = ProgramState(raw[11])
        except ValueError as exc:
            raise ValueError("Event journal record program state is unsupported") from exc
        if raw[13] != 0:
            raise ValueError("Event journal record reserved WORD must be zero")

        run_id = join_u32(raw[2], raw[3])
        program_revision = join_u32(raw[4], raw[5])
        image_crc32 = join_u32(raw[6], raw[7])
        action_id = join_u32(raw[14], raw[15])
        source_ordinal = join_u32(raw[16], raw[17])
        occurrence_ordinal = join_u32(raw[18], raw[19])

        if source_ordinal == 0 and occurrence_ordinal != 0:
            raise ValueError("Event journal occurrence ordinal requires a source ordinal")
        if action_result != 0 and action_id == 0:
            raise ValueError("Event journal action result requires a nonzero action ID")
        if action_id != 0 and action_result == 0:
            raise ValueError("Event journal action ID requires an action result")

        if kind in (EventJournalKind.ACTION_FAILURE_PENDING_STOP,
                    EventJournalKind.TERMINAL_ACTION_FAILURE):
            if (action_id == 0 or source_ordinal == 0 or raw[8] == 0xFFFF
                    or action_result not in (2, 3, 4, 5)):
                raise ValueError("Event journal action failure requires a failed action identity")
        elif kind == EventJournalKind.INSTRUCTION_COMPLETION:
            if raw[8] == 0xFFFF or source_ordinal == 0 or action_result not in (0, 1):
                raise ValueError("Event journal instruction completion identity is inconsistent")
        elif kind == EventJournalKind.PROGRAM_COMPLETION:
            if (raw[8] == 0xFFFF or program_state != ProgramState.DONE
                    or action_id or action_result or source_ordinal or occurrence_ordinal):
                raise ValueError("Event journal program completion identity is inconsistent")
        elif kind == EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION:
            if (raw[8] != 0xFFFF or action_id or action_result
                    or source_ordinal or occurrence_ordinal):
                raise ValueError("Event journal no-action STOP identity is inconsistent")
        elif kind == EventJournalKind.NON_ACTION_FAULT:
            if action_id or action_result:
                raise ValueError("Event journal non-action fault must not carry action identity")

        return cls(
            sequence=start_sequence,
            run_id=run_id,
            program_revision=program_revision,
            image_crc32=image_crc32,
            pc=raw[8],
            kind=kind,
            action_result=action_result,
            program_state=program_state,
            error_code=raw[12],
            action_id=action_id,
            source_ordinal=source_ordinal,
            occurrence_ordinal=occurrence_ordinal,
        )
