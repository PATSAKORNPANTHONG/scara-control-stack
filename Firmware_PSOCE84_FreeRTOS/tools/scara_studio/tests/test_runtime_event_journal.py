from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from scara_studio.protocol import ProgramState
from scara_studio.runtime_event_journal import (
    EVENT_JOURNAL_CAPACITY,
    EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED,
    EVENT_JOURNAL_FLAG_OVERWRITE,
    EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED,
    EVENT_JOURNAL_MAGIC,
    EventJournalHeader,
    EventJournalKind,
    EventJournalRecord,
    EventJournalUnsupported,
)


def _u32(words: list[int], offset: int, value: int) -> None:
    words[offset:offset + 2] = [(value >> 16) & 0xFFFF, value & 0xFFFF]


def _header_words(**changes: int) -> tuple[int, ...]:
    fields = {
        "generation": 2,
        "boot_id": 0x11223344,
        "session_id": 0x55667788,
        "oldest_sequence": 1,
        "next_sequence": 1,
        "overwrite_count": 0,
        "capacity": EVENT_JOURNAL_CAPACITY,
        "flags": 0,
    }
    fields.update(changes)
    words = [0] * 24
    words[0:2] = [EVENT_JOURNAL_MAGIC, 1]
    for name, offset in (
        ("generation", 2), ("boot_id", 4), ("session_id", 6),
        ("oldest_sequence", 8), ("next_sequence", 10),
        ("overwrite_count", 12),
    ):
        _u32(words, offset, fields[name])
    words[14:16] = [fields["capacity"], fields["flags"]]
    _u32(words, 16, fields["generation"])
    return tuple(words)


def _record_words(
    *,
    sequence: int = 7,
    kind: EventJournalKind = EventJournalKind.INSTRUCTION_COMPLETION,
    action_result: int = 0,
    program_state: int = ProgramState.RUNNING,
    action_id: int = 0,
    pc: int = 4,
    source_ordinal: int = 12,
    occurrence_ordinal: int = 2,
) -> tuple[int, ...]:
    words = [0] * 22
    _u32(words, 0, sequence)
    _u32(words, 2, 0x12345678)
    _u32(words, 4, 0x23456789)
    _u32(words, 6, 0x3456789A)
    words[8:14] = [pc, int(kind), action_result, int(program_state), 0xBEEF, 0]
    _u32(words, 14, action_id)
    _u32(words, 16, source_ordinal)
    _u32(words, 18, occurrence_ordinal)
    _u32(words, 20, sequence)
    return tuple(words)


def test_header_decodes_all_fields_and_is_frozen():
    words = _header_words(
        generation=0x12340002,
        boot_id=0x11223344,
        session_id=0x55667788,
        oldest_sequence=42,
        next_sequence=100,
        overwrite_count=41,
        flags=EVENT_JOURNAL_FLAG_OVERWRITE,
    )

    header = EventJournalHeader.from_words(words)

    assert header == EventJournalHeader(
        generation=0x12340002,
        boot_id=0x11223344,
        session_id=0x55667788,
        oldest_sequence=42,
        next_sequence=100,
        overwrite_count=41,
        capacity=512,
        flags=EVENT_JOURNAL_FLAG_OVERWRITE,
    )
    with pytest.raises(FrozenInstanceError):
        header.generation = 4


def test_header_accepts_final_sequence_exhaustion_state():
    flags = EVENT_JOURNAL_FLAG_OVERWRITE | EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED
    words = _header_words(
        generation=2,
        boot_id=0x11223344,
        session_id=0x55667788,
        oldest_sequence=0xFFFF_FDFF,
        next_sequence=0xFFFF_FFFF,
        overwrite_count=0xFFFF_FDFE,
        capacity=EVENT_JOURNAL_CAPACITY,
        flags=flags,
    )

    header = EventJournalHeader.from_words(words)

    assert header.oldest_sequence == 0xFFFF_FDFF
    assert header.next_sequence == 0xFFFF_FFFF
    assert header.overwrite_count == 0xFFFF_FDFE
    assert header.capacity == EVENT_JOURNAL_CAPACITY
    assert header.flags == flags
    assert header.boot_id == 0x11223344


def test_header_accepts_final_generation_exhaustion_state():
    words = _header_words(
        generation=0xFFFF_FFFE,
        boot_id=0x11223344,
        session_id=0,
        oldest_sequence=1,
        next_sequence=1,
        overwrite_count=0,
        capacity=EVENT_JOURNAL_CAPACITY,
        flags=EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED,
    )

    header = EventJournalHeader.from_words(words)

    assert header.generation == 0xFFFF_FFFE
    assert header.flags == EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED
    assert header.boot_id == 0x11223344
    assert header.oldest_sequence == header.next_sequence == 1
    assert header.overwrite_count == 0
    assert header.capacity == EVENT_JOURNAL_CAPACITY


def test_all_zero_header_is_unsupported_but_nonzero_unknown_header_is_corrupt():
    with pytest.raises(EventJournalUnsupported):
        EventJournalHeader.from_words((0,) * 24)
    with pytest.raises(ValueError, match="magic"):
        EventJournalHeader.from_words((1,) + (0,) * 23)
    unsupported_version = list(_header_words())
    unsupported_version[1] = 2
    with pytest.raises(ValueError, match="version"):
        EventJournalHeader.from_words(unsupported_version)


def test_recognizable_empty_header_with_zero_boot_id_is_ordinary_value_error():
    words = _header_words(
        boot_id=0,
        session_id=0,
        oldest_sequence=1,
        next_sequence=1,
        overwrite_count=0,
        capacity=EVENT_JOURNAL_CAPACITY,
        flags=0,
    )

    with pytest.raises(ValueError, match="nonzero PLC boot ID") as error:
        EventJournalHeader.from_words(words)

    assert type(error.value) is ValueError


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"generation": 0}, "generation is zero"),
        ({"generation": 3}, "generation is zero or odd"),
        ({"boot_id": 0}, "nonzero PLC boot ID"),
        ({"capacity": 511}, "capacity must be exactly"),
        ({"flags": 0x0008}, "reserved flag bits"),
        ({"flags": EVENT_JOURNAL_FLAG_OVERWRITE}, "overwrite count"),
        ({"next_sequence": 0}, "sequences must be nonzero"),
        ({"oldest_sequence": 2, "next_sequence": 2}, "overwrite count"),
        ({"oldest_sequence": 513, "next_sequence": 1026, "overwrite_count": 512,
          "flags": EVENT_JOURNAL_FLAG_OVERWRITE}, "exceeds capacity"),
        ({"oldest_sequence": 4, "next_sequence": 3}, "exceeds next sequence"),
        ({"flags": EVENT_JOURNAL_FLAG_SEQUENCE_EXHAUSTED}, "sequence exhaustion flag is inconsistent"),
        ({"flags": EVENT_JOURNAL_FLAG_GENERATION_EXHAUSTED}, "generation exhaustion flag is inconsistent"),
    ],
)
def test_header_rejects_invalid_coherence_identity_ranges_and_flags(changes, message):
    with pytest.raises(ValueError, match=message):
        EventJournalHeader.from_words(_header_words(**changes))


def test_header_rejects_reserved_words_and_invalid_word_input():
    reserved = list(_header_words())
    reserved[23] = 1
    with pytest.raises(ValueError, match="reserved WORDs"):
        EventJournalHeader.from_words(reserved)
    with pytest.raises(ValueError, match="unsigned WORDs"):
        EventJournalHeader.from_words((True,) + _header_words()[1:])
    with pytest.raises(ValueError, match="exactly 24 WORDs"):
        EventJournalHeader.from_words((0,) * 23)


def test_header_rejects_mismatched_end_generation_marker():
    words = list(_header_words())
    words[17] = 3
    with pytest.raises(ValueError, match="generation markers mismatch"):
        EventJournalHeader.from_words(words)


@pytest.mark.parametrize(
    "kind, action_result, program_state, action_id, pc, source, occurrence",
    [
        (EventJournalKind.INSTRUCTION_COMPLETION, 1, ProgramState.RUNNING, 55, 4, 12, 2),
        (EventJournalKind.PROGRAM_COMPLETION, 0, ProgramState.DONE, 0, 8, 0, 0),
        (EventJournalKind.ACTION_FAILURE_PENDING_STOP, 3, ProgramState.STOPPING, 56, 4, 12, 2),
        (EventJournalKind.TERMINAL_ACTION_FAILURE, 5, ProgramState.FAULT, 57, 4, 12, 2),
        (EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION, 0, ProgramState.ABORTED, 0, 0xFFFF, 0, 0),
        (EventJournalKind.NON_ACTION_FAULT, 0, ProgramState.FAULT, 0, 4, 12, 0),
    ],
)
def test_record_decodes_every_event_kind_and_u32_identity(
    kind, action_result, program_state, action_id, pc, source, occurrence,
):
    words = _record_words(
        kind=kind,
        action_result=action_result,
        program_state=program_state,
        action_id=action_id,
        pc=pc,
        source_ordinal=source,
        occurrence_ordinal=occurrence,
    )

    record = EventJournalRecord.from_words(words, expected_sequence=7)

    assert record.sequence == 7
    assert record.run_id == 0x12345678
    assert record.program_revision == 0x23456789
    assert record.image_crc32 == 0x3456789A
    assert record.pc == pc
    assert record.kind == kind
    assert record.action_result == action_result
    assert record.program_state == program_state
    assert record.error_code == 0xBEEF
    assert record.action_id == action_id
    assert record.source_ordinal == source
    assert record.occurrence_ordinal == occurrence


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda words: words.__setitem__(21, 0), "sequence markers do not match expected"),
        (lambda words: words.__setitem__(9, 7), "kind is unsupported"),
        (lambda words: words.__setitem__(10, 6), "action result is unsupported"),
        (lambda words: words.__setitem__(11, 9), "program state is unsupported"),
        (lambda words: words.__setitem__(13, 1), "reserved WORD must be zero"),
        (lambda words: (words.__setitem__(16, 0), words.__setitem__(17, 0)),
         "occurrence ordinal requires a source ordinal"),
    ],
)
def test_record_rejects_bad_markers_enums_results_and_reserved_fields(mutate, message):
    words = list(_record_words())
    mutate(words)
    with pytest.raises(ValueError, match=message):
        EventJournalRecord.from_words(words, expected_sequence=7)


@pytest.mark.parametrize(
    "kind, action_result, action_id, pc, source, occurrence, message",
    [
        (EventJournalKind.ACTION_FAILURE_PENDING_STOP, 0, 0, 4, 12, 2,
         "action failure requires a failed action identity"),
        (EventJournalKind.PROGRAM_COMPLETION, 0, 0, 8, 12, 0,
         "program completion identity is inconsistent"),
        (EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION, 0, 0, 4, 0, 0,
         "no-action STOP identity is inconsistent"),
        (EventJournalKind.NON_ACTION_FAULT, 1, 0, 4, 12, 0,
         "action result requires a nonzero action ID"),
        (EventJournalKind.INSTRUCTION_COMPLETION, 0, 0, 0xFFFF, 0, 0,
         "instruction completion identity is inconsistent"),
        (EventJournalKind.ACTION_FAILURE_PENDING_STOP, 3, 58, 4, 0, 0,
         "action failure requires a failed action identity"),
        (EventJournalKind.PROGRAM_COMPLETION, 0, 0, 0xFFFF, 0, 0,
         "program completion identity is inconsistent"),
        (EventJournalKind.PROGRAM_COMPLETION, 0, 0, 8, 0, 0,
         "program completion identity is inconsistent"),
    ],
)
def test_record_rejects_inconsistent_event_identity(
    kind, action_result, action_id, pc, source, occurrence, message,
):
    words = _record_words(
        kind=kind,
        action_result=action_result,
        action_id=action_id,
        pc=pc,
        source_ordinal=source,
        occurrence_ordinal=occurrence,
    )
    with pytest.raises(ValueError, match=message):
        EventJournalRecord.from_words(words, expected_sequence=7)


def test_record_accepts_last_assignable_sequence():
    last_sequence = 0xFFFF_FFFE

    record = EventJournalRecord.from_words(
        _record_words(sequence=last_sequence), expected_sequence=last_sequence,
    )

    assert record.sequence == last_sequence


@pytest.mark.parametrize("expected_sequence", [0, -1, 0x1_0000_0000, True])
def test_record_rejects_nonassignable_expected_sequence(expected_sequence):
    with pytest.raises(ValueError, match="1\\.\\.0xFFFFFFFE"):
        EventJournalRecord.from_words(_record_words(), expected_sequence=expected_sequence)


def test_record_never_accepts_exhausted_exclusive_sequence():
    exhausted_exclusive_sequence = 0xFFFF_FFFF

    with pytest.raises(ValueError, match="1\\.\\.0xFFFFFFFE"):
        EventJournalRecord.from_words(
            _record_words(sequence=exhausted_exclusive_sequence),
            expected_sequence=exhausted_exclusive_sequence,
        )


def test_record_requires_exact_word_count_and_unsigned_word_values():
    with pytest.raises(ValueError, match="exactly 22 WORDs"):
        EventJournalRecord.from_words((0,) * 21, expected_sequence=7)
    with pytest.raises(ValueError, match="unsigned WORDs"):
        EventJournalRecord.from_words((True,) + _record_words()[1:], expected_sequence=7)
