from __future__ import annotations

import pytest
from scara_studio.live_monitor import LiveStatusError, ReadOnlyLiveMonitor
from scara_studio.modbus import (
    EVENT_JOURNAL_CAPACITY,
    EVENT_JOURNAL_HEADER_INPUT_OFFSET,
    EVENT_JOURNAL_HEADER_WORDS,
    EVENT_JOURNAL_RECORD_INPUT_OFFSET,
    EVENT_JOURNAL_RECORD_WORDS,
    ModbusTcpClient,
)
from scara_studio.protocol import ControlResult, ProgramState, RuntimeSnapshot
from scara_studio.runtime_event_journal import (
    EVENT_JOURNAL_FLAG_OVERWRITE,
    EVENT_JOURNAL_MAGIC,
    EventJournalHeader,
    EventJournalKind,
    EventJournalRecord,
    EventJournalUnsupported,
)


def _u32(words: list[int], offset: int, value: int) -> None:
    words[offset:offset + 2] = [(value >> 16) & 0xFFFF, value & 0xFFFF]


def _header_words(
    *,
    generation: int = 2,
    boot_id: int = 55,
    session_id: int = 9,
    oldest_sequence: int = 1,
    next_sequence: int = 1,
    overwrite_count: int = 0,
    flags: int = 0,
) -> tuple[int, ...]:
    words = [0] * EVENT_JOURNAL_HEADER_WORDS
    words[0:2] = [EVENT_JOURNAL_MAGIC, 1]
    for offset, value in (
        (2, generation),
        (4, boot_id),
        (6, session_id),
        (8, oldest_sequence),
        (10, next_sequence),
        (12, overwrite_count),
    ):
        _u32(words, offset, value)
    words[14:16] = [EVENT_JOURNAL_CAPACITY, flags]
    _u32(words, 16, generation)
    return tuple(words)


def _record_words(sequence: int) -> tuple[int, ...]:
    words = [0] * EVENT_JOURNAL_RECORD_WORDS
    _u32(words, 0, sequence)
    _u32(words, 2, 3)
    _u32(words, 4, 4)
    _u32(words, 6, 5)
    words[8:14] = [4, int(EventJournalKind.INSTRUCTION_COMPLETION), 0,
                   int(ProgramState.RUNNING), 0, 0]
    _u32(words, 16, 2)
    _u32(words, 18, 1)
    _u32(words, 20, sequence)
    return tuple(words)


class FrameReader(ModbusTcpClient):
    def __init__(self, frames: dict[int, list[tuple[int, ...]]]):
        super().__init__()
        self.frames = {offset: list(values) for offset, values in frames.items()}
        self.requests: list[tuple[int, int]] = []
        self.read_errors: dict[int, list[Exception]] = {}

    def read_input_registers(self, offset: int, count: int) -> tuple[int, ...]:
        self.requests.append((offset, count))
        if self.read_errors.get(offset):
            raise self.read_errors[offset].pop(0)
        words = self.frames[offset].pop(0)
        assert len(words) == count
        return words


def test_header_all_zero_is_unsupported_but_malformed_nonzero_fails_closed():
    reader = FrameReader({EVENT_JOURNAL_HEADER_INPUT_OFFSET: [(0,) * 24]})
    assert reader.read_event_journal_header() is None
    assert reader.requests == [(EVENT_JOURNAL_HEADER_INPUT_OFFSET, 24)]

    malformed = list(_header_words())
    malformed[0] ^= 1
    reader = FrameReader({EVENT_JOURNAL_HEADER_INPUT_OFFSET: [tuple(malformed)]})
    with pytest.raises(ValueError, match="magic is unsupported") as error:
        reader.read_event_journal_header()
    assert not isinstance(error.value, EventJournalUnsupported)
    assert reader.requests == [(EVENT_JOURNAL_HEADER_INPUT_OFFSET, 24)]


def test_header_retries_torn_markers_only():
    torn = list(_header_words())
    torn[17] = 4
    valid = _header_words()
    reader = FrameReader({EVENT_JOURNAL_HEADER_INPUT_OFFSET: [tuple(torn), valid]})

    assert reader.read_event_journal_header().generation == 2
    assert reader.requests == [(EVENT_JOURNAL_HEADER_INPUT_OFFSET, 24)] * 2


def test_record_transport_bounds_pages_and_splits_at_ring_wrap():
    first_page = tuple(
        word
        for sequence in range(1, 6)
        for word in _record_words(sequence)
    )
    wrap_first = tuple(
        word
        for sequence in (510, 511, 512)
        for word in _record_words(sequence)
    )
    wrap_second = tuple(
        word
        for sequence in (513, 514)
        for word in _record_words(sequence)
    )
    wrap_start = EVENT_JOURNAL_RECORD_INPUT_OFFSET + (509 * EVENT_JOURNAL_RECORD_WORDS)
    reader = FrameReader(
        {
            EVENT_JOURNAL_RECORD_INPUT_OFFSET: [first_page, wrap_second],
            wrap_start: [wrap_first],
        }
    )

    assert [record.sequence for record in reader.read_event_journal_records((1, 2, 3, 4, 5))] == [
        1, 2, 3, 4, 5,
    ]
    assert [
        record.sequence
        for record in reader.read_event_journal_records((510, 511, 512, 513, 514))
    ] == [510, 511, 512, 513, 514]
    assert reader.requests == [
        (EVENT_JOURNAL_RECORD_INPUT_OFFSET, 5 * EVENT_JOURNAL_RECORD_WORDS),
        (wrap_start, 3 * EVENT_JOURNAL_RECORD_WORDS),
        (EVENT_JOURNAL_RECORD_INPUT_OFFSET, 2 * EVENT_JOURNAL_RECORD_WORDS),
    ]
    assert all(count <= 110 for _offset, count in reader.requests)


def test_record_transport_propagates_page_error_for_whole_bracket_retry():
    page = tuple(
        word
        for sequence in (1, 2)
        for word in _record_words(sequence)
    )
    reader = FrameReader({EVENT_JOURNAL_RECORD_INPUT_OFFSET: [page]})
    reader.read_errors[EVENT_JOURNAL_RECORD_INPUT_OFFSET] = [
        OSError("page read failed")
    ]

    with pytest.raises(OSError, match="page read failed"):
        reader.read_event_journal_records((1, 2))
    assert reader.requests == [
        (EVENT_JOURNAL_RECORD_INPUT_OFFSET, 2 * EVENT_JOURNAL_RECORD_WORDS),
    ]


def test_record_transport_reserves_u32_max_for_exclusive_next_sequence():
    last_assignable = 0xFFFF_FFFE
    last_slot = (last_assignable - 1) % EVENT_JOURNAL_CAPACITY
    last_offset = EVENT_JOURNAL_RECORD_INPUT_OFFSET + last_slot * EVENT_JOURNAL_RECORD_WORDS
    reader = FrameReader({last_offset: [_record_words(last_assignable)]})

    assert reader.read_event_journal_records((last_assignable,))[0].sequence == last_assignable
    assert reader.requests == [(last_offset, EVENT_JOURNAL_RECORD_WORDS)]

    rejected = FrameReader({})
    with pytest.raises(ValueError, match="1..0xFFFFFFFE"):
        rejected.read_event_journal_records((0xFFFF_FFFF,))
    assert rejected.requests == []


def _status_pair(boot_id: int = 55, session_id: int = 9):
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=boot_id,
        session_id=session_id,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=0,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=boot_id,
        session_id=session_id,
        run_id=0,
        program_revision=0,
        image_crc32=0,
        program_state=0,
        action_phase=0,
        active_pc=0xFFFF,
        instruction_count=0,
        source_ordinal=0,
        occurrence_ordinal=0,
        action_id=0,
        last_completed_pc=0xFFFF,
        last_action_result=0,
        completed_action_id=0,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=0,
        elapsed_run_ms=0,
        elapsed_action_ms=0,
        heartbeat_age_ms=0,
        pose_um=(0, 0, 0),
        calibration_fingerprint=0,
        tool_fingerprint=0,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=100,
    )
    return control, runtime


def _header(
    *,
    generation: int = 2,
    boot_id: int = 55,
    session_id: int = 9,
    oldest_sequence: int = 1,
    next_sequence: int = 1,
) -> EventJournalHeader:
    overwrite_count = oldest_sequence - 1
    return EventJournalHeader(
        generation=generation,
        boot_id=boot_id,
        session_id=session_id,
        oldest_sequence=oldest_sequence,
        next_sequence=next_sequence,
        overwrite_count=overwrite_count,
        capacity=EVENT_JOURNAL_CAPACITY,
        flags=EVENT_JOURNAL_FLAG_OVERWRITE if overwrite_count else 0,
    )


def _record(sequence: int, *, run_id: int = 1) -> EventJournalRecord:
    return EventJournalRecord(
        sequence=sequence,
        run_id=run_id,
        program_revision=2,
        image_crc32=3,
        pc=4,
        kind=EventJournalKind.INSTRUCTION_COMPLETION,
        action_result=0,
        program_state=ProgramState.RUNNING,
        error_code=0,
        action_id=0,
        source_ordinal=1,
        occurrence_ordinal=1,
    )


class JournalTransport:
    def __init__(self, *, boot_id: int = 55, session_id: int = 9):
        self.pair = _status_pair(boot_id, session_id)
        self.header: EventJournalHeader | None = _header(
            boot_id=boot_id, session_id=session_id
        )
        self.header_responses: list[EventJournalHeader | None] = []
        self.records: dict[int, EventJournalRecord] = {}
        self.record_requests: list[tuple[int, ...]] = []
        self.header_reads = 0
        self.fail_records = False
        self.closed = False
        self.write_calls = 0

    def connect(self):
        pass

    def close(self):
        self.closed = True

    def read_extension_snapshot(self):
        return self.pair

    def read_event_journal_header(self):
        self.header_reads += 1
        if self.header_responses:
            return self.header_responses.pop(0)
        return self.header

    def read_event_journal_records(self, sequences):
        requested = tuple(sequences)
        self.record_requests.append(requested)
        if self.fail_records:
            raise RuntimeError("record page read failed")
        return tuple(self.records.get(sequence, _record(sequence)) for sequence in requested)

    def write_control_request(self, _request):
        self.write_calls += 1


def test_monitor_reports_initial_gap_then_drains_retained_history():
    transport = JournalTransport()
    transport.header = _header(oldest_sequence=10, next_sequence=15)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)

    first = monitor.connect()
    assert first.event_journal_supported
    assert first.event_journal_gap == (1, 9)
    assert first.event_journal_records == ()
    assert transport.record_requests == []

    second = monitor.poll()
    assert second.event_journal_gap is None
    assert [record.sequence for record in second.event_journal_records] == [10, 11, 12, 13, 14]
    assert transport.record_requests == [(10, 11, 12, 13, 14)]
    assert transport.write_calls == 0


def test_monitor_reports_overrun_gap_and_advances_only_to_oldest_retained():
    transport = JournalTransport()
    transport.header = _header(next_sequence=4)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    assert [record.sequence for record in monitor.connect().event_journal_records] == [1, 2, 3]

    transport.header = _header(generation=4, oldest_sequence=5, next_sequence=8)
    overrun = monitor.poll()
    assert overrun.event_journal_gap == (4, 4)
    assert overrun.event_journal_records == ()

    drained = monitor.poll()
    assert [record.sequence for record in drained.event_journal_records] == [5, 6, 7]


def test_monitor_drains_at_most_five_and_does_not_duplicate_records():
    transport = JournalTransport()
    transport.header = _header(next_sequence=12)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)

    first = monitor.connect()
    second = monitor.poll()
    third = monitor.poll()
    assert [record.sequence for record in first.event_journal_records] == [1, 2, 3, 4, 5]
    assert [record.sequence for record in second.event_journal_records] == [6, 7, 8, 9, 10]
    assert [record.sequence for record in third.event_journal_records] == [11]
    assert all(1 <= len(request) <= 5 for request in transport.record_requests)
    assert [sequence for request in transport.record_requests for sequence in request] == list(range(1, 12))


def test_monitor_keeps_cursor_on_page_failure_and_retries_same_range():
    transport = JournalTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()

    transport.header = _header(generation=4, next_sequence=3)
    transport.fail_records = True
    with pytest.raises(LiveStatusError, match="record page read failed"):
        monitor.poll()
    assert transport.record_requests == [(1, 2)] * 3

    transport.fail_records = False
    recovered = monitor.poll()
    assert [record.sequence for record in recovered.event_journal_records] == [1, 2]
    assert transport.record_requests == [(1, 2)] * 4


def test_monitor_retries_page_when_header_metadata_changes_around_it():
    transport = JournalTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()
    first = _header(generation=4, next_sequence=2)
    advanced = _header(generation=6, next_sequence=3)
    transport.header_responses = [first, advanced, advanced, advanced]

    status = monitor.poll()

    assert [record.sequence for record in status.event_journal_records] == [1, 2]
    assert transport.record_requests == [(1,), (1, 2)]


def test_monitor_discards_page_if_sequence_markers_are_rewritten_for_new_identity():
    transport = JournalTransport()
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    monitor.connect()
    old_header = _header(generation=4, next_sequence=2)
    other_identity = _header(
        generation=2,
        boot_id=99,
        session_id=10,
        next_sequence=2,
    )
    transport.header_responses = [
        old_header,
        other_identity,
        old_header,
        old_header,
    ]
    read_attempts = [0]

    def read_rewritten_page(sequences):
        requested = tuple(sequences)
        transport.record_requests.append(requested)
        read_attempts[0] += 1
        run_id = 999 if read_attempts[0] == 1 else 1
        return tuple(_record(sequence, run_id=run_id) for sequence in requested)

    transport.read_event_journal_records = read_rewritten_page

    status = monitor.poll()

    assert transport.record_requests == [(1,), (1,)]
    assert [(record.sequence, record.run_id) for record in status.event_journal_records] == [(1, 1)]


def test_monitor_resets_cursor_for_new_session_and_validates_header_identity():
    transport = JournalTransport(session_id=9)
    transport.header = _header(session_id=9, next_sequence=2)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    assert [record.sequence for record in monitor.connect().event_journal_records] == [1]

    transport.pair = _status_pair(session_id=10)
    transport.header = _header(generation=2, session_id=10, next_sequence=3)
    next_session = monitor.poll()
    assert [record.sequence for record in next_session.event_journal_records] == [1, 2]
    assert transport.record_requests == [(1,), (1, 2)]

    transport.header = _header(boot_id=99, session_id=10, next_sequence=3)
    with pytest.raises(LiveStatusError, match="boot/session identity mismatch"):
        monitor.poll()


def test_monitor_resets_boot_cursor_after_explicit_reconnect():
    transport = JournalTransport(boot_id=55, session_id=9)
    transport.header = _header(boot_id=55, session_id=9, next_sequence=2)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    assert [record.sequence for record in monitor.connect().event_journal_records] == [1]

    monitor.close()
    transport.pair = _status_pair(boot_id=66, session_id=9)
    transport.header = _header(
        boot_id=66,
        session_id=9,
        oldest_sequence=4,
        next_sequence=5,
    )
    restarted = monitor.connect()

    assert restarted.event_journal_gap == (1, 3)
    assert restarted.event_journal_records == ()
    assert transport.record_requests == [(1,)]


def test_monitor_rejects_header_sequence_rollback_without_advancing_cursor():
    transport = JournalTransport()
    transport.header = _header(next_sequence=2)
    monitor = ReadOnlyLiveMonitor(transport, clock=lambda: 1.0)
    assert [record.sequence for record in monitor.connect().event_journal_records] == [1]

    transport.header = _header(generation=4, next_sequence=1)
    with pytest.raises(LiveStatusError, match="progression moved backwards"):
        monitor.poll()


def test_legacy_transport_without_journal_methods_remains_unsupported():
    class LegacyTransport:
        def connect(self):
            pass

        def close(self):
            pass

        def read_extension_snapshot(self):
            return _status_pair()

    status = ReadOnlyLiveMonitor(LegacyTransport(), clock=lambda: 1.0).connect()
    assert not status.event_journal_supported
    assert status.event_journal_header is None
    assert status.event_journal_records == ()
    assert status.event_journal_gap is None

