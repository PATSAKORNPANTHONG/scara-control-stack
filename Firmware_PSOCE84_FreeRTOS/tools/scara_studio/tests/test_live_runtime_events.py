from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest
from scara_studio.app import MainWindow
from scara_studio.compiler import CompileResult, InstructionLocation, compile_project
from scara_studio.live_monitor import LiveStatus
from scara_studio.live_runtime_events import (
    LiveRuntimeEventKind,
    LiveRuntimeEventProjector,
)
from scara_studio.protocol import ControlResult, ProgramState, RuntimeSnapshot
from scara_studio.runtime_event_journal import (
    EventJournalHeader,
    EventJournalKind,
    EventJournalRecord,
)

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def _compile_example() -> CompileResult:
    return compile_project(json.loads(EXAMPLE.read_text(encoding="utf-8")))


def _status(
    compiled: CompileResult,
    completed: InstructionLocation,
    *,
    active: InstructionLocation | None = None,
    state: ProgramState = ProgramState.RUNNING,
    now: float = 5.0,
    action_id: int = 88,
    result: int = 1,
) -> LiveStatus:
    active = completed if active is None else active
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=91,
        session_id=17,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=compiled.revision,
        active_crc32=compiled.image_crc32,
        calibration_fingerprint=0,
        tool_fingerprint=0,
        command_owner=2,
        lease_remaining_ms=700,
        heartbeat_token=2,
        upload_state=2,
    )
    runtime = RuntimeSnapshot(
        generation=4,
        boot_id=91,
        session_id=17,
        run_id=23,
        program_revision=compiled.revision,
        image_crc32=compiled.image_crc32,
        program_state=state,
        action_phase=3,
        active_pc=active.instruction_index,
        instruction_count=compiled.instruction_count,
        source_ordinal=active.source_ordinal,
        occurrence_ordinal=active.occurrence_ordinal,
        action_id=action_id,
        last_completed_pc=completed.instruction_index,
        last_action_result=result,
        completed_action_id=87,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=2,
        elapsed_run_ms=1000,
        elapsed_action_ms=100,
        heartbeat_age_ms=5,
        pose_um=(1000, 2000, 3000),
        calibration_fingerprint=0,
        tool_fingerprint=0,
        completed_source_ordinal=completed.source_ordinal,
        completed_occurrence_ordinal=completed.occurrence_ordinal,
        flags=0,
        feedback_age_ms=100,
        uptime_ms=10000,
    )
    return LiveStatus(control, runtime, now, generation_changed_monotonic_s=now)


def _user_locations(compiled: CompileResult) -> list[InstructionLocation]:
    return [location for location in compiled.locations if location.source_node_id is not None]


def _journal_header(
    *,
    boot_id: int = 91,
    session_id: int = 17,
    oldest_sequence: int = 1,
    next_sequence: int = 1,
) -> EventJournalHeader:
    overwrite_count = oldest_sequence - 1
    return EventJournalHeader(
        generation=2,
        boot_id=boot_id,
        session_id=session_id,
        oldest_sequence=oldest_sequence,
        next_sequence=next_sequence,
        overwrite_count=overwrite_count,
        capacity=512,
        flags=1 if overwrite_count else 0,
    )


def _journal_record(
    compiled: CompileResult,
    sequence: int,
    kind: EventJournalKind,
    *,
    location: InstructionLocation | None = None,
    run_id: int = 23,
    program_revision: int | None = None,
    image_crc32: int | None = None,
    action_result: int | None = None,
    program_state: ProgramState | None = None,
) -> EventJournalRecord:
    source = location or _user_locations(compiled)[1]
    if kind == EventJournalKind.PROGRAM_COMPLETION:
        source = next(row for row in compiled.locations if row.source_node_id is None)
        pc, source_ordinal, occurrence_ordinal = source.instruction_index, 0, 0
        action_id = 0
        result = 0
        state = ProgramState.DONE
    elif kind == EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION:
        pc, source_ordinal, occurrence_ordinal = 0xFFFF, 0, 0
        action_id = 0
        result = 0
        state = ProgramState.ABORTED
    elif kind in (
        EventJournalKind.ACTION_FAILURE_PENDING_STOP,
        EventJournalKind.TERMINAL_ACTION_FAILURE,
    ):
        pc = source.instruction_index
        source_ordinal = source.source_ordinal
        occurrence_ordinal = source.occurrence_ordinal
        action_id = 203
        result = 3
        state = (
            ProgramState.STOPPING
            if kind == EventJournalKind.ACTION_FAILURE_PENDING_STOP
            else ProgramState.FAULT
        )
    else:
        pc = source.instruction_index
        source_ordinal = source.source_ordinal
        occurrence_ordinal = source.occurrence_ordinal
        action_id = 201 if kind == EventJournalKind.INSTRUCTION_COMPLETION else 0
        result = 1 if kind == EventJournalKind.INSTRUCTION_COMPLETION else 0
        state = ProgramState.RUNNING if kind == EventJournalKind.INSTRUCTION_COMPLETION else ProgramState.FAULT
    return EventJournalRecord(
        sequence=sequence,
        run_id=run_id,
        program_revision=compiled.revision if program_revision is None else program_revision,
        image_crc32=compiled.image_crc32 if image_crc32 is None else image_crc32,
        pc=pc,
        kind=kind,
        action_result=result if action_result is None else action_result,
        program_state=state if program_state is None else program_state,
        error_code=17 if kind == EventJournalKind.NON_ACTION_FAULT else 0,
        action_id=action_id,
        source_ordinal=source_ordinal,
        occurrence_ordinal=occurrence_ordinal,
    )


def _journal_status(
    compiled: CompileResult,
    records: tuple[EventJournalRecord, ...],
    *,
    oldest_sequence: int = 1,
    next_sequence: int | None = None,
    gap: tuple[int, int] | None = None,
    header_boot_id: int = 91,
    now: float = 5.0,
    completed: InstructionLocation | None = None,
) -> LiveStatus:
    completed = completed or _user_locations(compiled)[1]
    next_sequence = (
        max((record.sequence for record in records), default=oldest_sequence - 1) + 1
        if next_sequence is None else next_sequence
    )
    status = _status(compiled, completed, now=now)
    return replace(
        status,
        event_journal_supported=True,
        event_journal_header=_journal_header(
            boot_id=header_boot_id,
            oldest_sequence=oldest_sequence,
            next_sequence=next_sequence,
        ),
        event_journal_records=records,
        event_journal_gap=gap,
    )


def test_completion_latch_is_observable_without_intermediate_execute_or_ack_polls():
    compiled = _compile_example()
    locations = _user_locations(compiled)
    completed = locations[2]
    active = locations[3]
    projector = LiveRuntimeEventProjector()

    # The UI's first observation is already on a later active row. The PLC's
    # success latch still identifies the completion that happened in between.
    events = projector.observe(
        _status(compiled, completed, active=active),
        compiled,
        now_monotonic_s=5.1,
    )

    assert [event.kind for event in events] == [
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.COMPLETION,
    ]
    assert events[1].source_node_id == completed.source_node_id
    assert events[1].occurrence_ordinal == completed.occurrence_ordinal
    assert f"PC {completed.instruction_index}" in events[1].message
    assert f"PCs 0..{completed.instruction_index - 1}" in events[0].message


def test_repeated_snapshot_does_not_repeat_completion_event():
    compiled = _compile_example()
    completed = _user_locations(compiled)[1]
    status = _status(compiled, completed)
    projector = LiveRuntimeEventProjector()

    first = projector.observe(status, compiled, now_monotonic_s=5.1)
    duplicate = projector.observe(status, compiled, now_monotonic_s=5.2)

    assert sum(event.kind == LiveRuntimeEventKind.COMPLETION for event in first) == 1
    assert duplicate == ()


def test_image_mismatch_fails_closed_and_completion_uses_exact_latch_fields():
    compiled = _compile_example()
    completed = _user_locations(compiled)[1]
    status = _status(compiled, completed)
    projector = LiveRuntimeEventProjector()

    foreign_crc = status.runtime.image_crc32 ^ 1
    mismatched_image = LiveStatus(
        replace(status.control, active_crc32=foreign_crc),
        replace(status.runtime, image_crc32=foreign_crc),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )
    failed_action = LiveStatus(
        status.control,
        replace(status.runtime, last_action_result=0, completed_action_id=1234),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )

    assert projector.observe(mismatched_image, compiled, now_monotonic_s=5.1) == ()
    events = projector.observe(failed_action, compiled, now_monotonic_s=5.1)
    assert sum(event.kind == LiveRuntimeEventKind.COMPLETION for event in events) == 1
    assert not any(event.kind == LiveRuntimeEventKind.FAILURE for event in events)
    completion = next(event for event in events if event.kind == LiveRuntimeEventKind.COMPLETION)
    assert completion.source_node_id == completed.source_node_id
    # LastActionResult=0 does not erase the exact previous-success latch, but
    # a bare ACK/result=0 with no completed PC is not itself a completion.
    no_latch = LiveStatus(
        status.control,
        replace(
            status.runtime,
            last_completed_pc=0xFFFF,
            completed_source_ordinal=0,
            completed_occurrence_ordinal=0,
            action_phase=2,
        ),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )
    assert LiveRuntimeEventProjector().observe(no_latch, compiled, now_monotonic_s=5.1) == ()


def test_same_source_node_in_distinct_occurrences_emits_distinct_completions():
    compiled = _compile_example()
    by_node: dict[str, list[InstructionLocation]] = {}
    for location in _user_locations(compiled):
        by_node.setdefault(location.source_node_id or "", []).append(location)
    repeated = next(
        locations
        for locations in by_node.values()
        if len({location.occurrence_ordinal for location in locations}) > 1
    )
    repeated.sort(key=lambda location: location.instruction_index)
    projector = LiveRuntimeEventProjector()

    first = projector.observe(_status(compiled, repeated[0]), compiled, now_monotonic_s=5.1)
    second = projector.observe(_status(compiled, repeated[1], now=5.2), compiled, now_monotonic_s=5.3)
    completions = [event for event in (*first, *second) if event.kind == LiveRuntimeEventKind.COMPLETION]

    assert [event.source_node_id for event in completions] == [repeated[0].source_node_id] * 2
    assert [event.occurrence_ordinal for event in completions] == [
        repeated[0].occurrence_ordinal,
        repeated[1].occurrence_ordinal,
    ]


def test_pc_gap_is_reported_without_fabricating_intermediate_completions():
    compiled = _compile_example()
    locations = _user_locations(compiled)
    first = locations[0]
    later = locations[3]
    projector = LiveRuntimeEventProjector()

    first_events = projector.observe(_status(compiled, first), compiled, now_monotonic_s=5.1)
    later_events = projector.observe(_status(compiled, later, now=5.2), compiled, now_monotonic_s=5.3)

    assert [event.kind for event in first_events] == [LiveRuntimeEventKind.COMPLETION]
    assert [event.kind for event in later_events] == [
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.COMPLETION,
    ]
    assert "PCs 1..2 were not observed" in later_events[0].message
    assert [event.pc for event in later_events] == [later.instruction_index, later.instruction_index]
    assert all(event.source_node_id is None for event in later_events if event.kind == LiveRuntimeEventKind.GAP)


def test_main_window_projects_completion_into_existing_event_log(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.editor.set_document(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    window._document_changed()
    compiled = window._compiled_draft_for_live()
    completed = _user_locations(compiled)[2]
    window._monitor_connected = True

    now = time.monotonic()
    window._live_status_received(_status(
        compiled,
        completed,
        active=_user_locations(compiled)[3],
        now=now,
    ))

    assert f"PLC completion · run 23 · block {completed.source_node_id}" in window.log.toPlainText()
    window.close()


def test_first_observation_at_later_pc_reports_partial_history_without_synthetic_events():
    compiled = _compile_example()
    later = _user_locations(compiled)[3]
    projector = LiveRuntimeEventProjector()

    events = projector.observe(_status(compiled, later), compiled, now_monotonic_s=5.1)

    assert [event.kind for event in events] == [
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.COMPLETION,
    ]
    assert f"PCs 0..{later.instruction_index - 1}" in events[0].message
    assert [event.pc for event in events if event.kind == LiveRuntimeEventKind.COMPLETION] == [
        later.instruction_index
    ]


def test_done_end_latch_is_program_completion_not_duplicate_user_block_completion():
    compiled = _compile_example()
    last_user = _user_locations(compiled)[-1]
    end = next(location for location in compiled.locations if location.source_node_id is None)
    before_end = _status(compiled, last_user, now=5.0)
    done_status = LiveStatus(
        before_end.control,
        replace(
            before_end.runtime,
            program_state=ProgramState.DONE,
            active_pc=end.instruction_index,
            source_ordinal=0,
            occurrence_ordinal=0,
            last_completed_pc=end.instruction_index,
            completed_source_ordinal=last_user.source_ordinal,
            completed_occurrence_ordinal=last_user.occurrence_ordinal,
        ),
        received_monotonic_s=5.2,
        generation_changed_monotonic_s=5.2,
    )
    projector = LiveRuntimeEventProjector()

    user_completion = projector.observe(before_end, compiled, now_monotonic_s=5.1)
    program_completion = projector.observe(done_status, compiled, now_monotonic_s=5.3)
    duplicate_end = projector.observe(done_status, compiled, now_monotonic_s=5.4)
    all_events = (*user_completion, *program_completion)

    assert sum(event.kind == LiveRuntimeEventKind.COMPLETION for event in all_events) == 1
    assert sum(event.kind == LiveRuntimeEventKind.PROGRAM_COMPLETION for event in all_events) == 1
    user_event = next(event for event in user_completion
                      if event.kind == LiveRuntimeEventKind.COMPLETION)
    assert user_event.source_node_id == last_user.source_node_id
    assert user_event.occurrence_ordinal == last_user.occurrence_ordinal
    terminal = next(event for event in program_completion
                    if event.kind == LiveRuntimeEventKind.PROGRAM_COMPLETION)
    assert terminal.pc == end.instruction_index
    assert terminal.source_node_id is None
    assert "DONE at synthetic END" in terminal.message
    assert last_user.source_node_id not in terminal.message
    assert duplicate_end == ()


@pytest.mark.parametrize(
    ("result", "state", "expected_state"),
    [
        (2, ProgramState.STOPPING, "stop confirmation pending"),
        (2, ProgramState.FAULT, "program FAULT"),
        (3, ProgramState.STOPPING, "stop confirmation pending"),
        (3, ProgramState.FAULT, "program FAULT"),
        (4, ProgramState.STOPPING, "stop confirmation pending"),
        (4, ProgramState.ABORTED, "program ABORTED"),
        (4, ProgramState.FAULT, "program FAULT"),
        (5, ProgramState.STOPPING, "stop confirmation pending"),
        (5, ProgramState.FAULT, "program FAULT"),
    ],
)
def test_failure_latch_maps_exact_active_source_for_supported_states(result, state, expected_state):
    compiled = _compile_example()
    locations = _user_locations(compiled)
    active = locations[2]
    prior_completed = locations[1]
    projector = LiveRuntimeEventProjector()
    status = _status(
        compiled,
        prior_completed,
        active=active,
        state=state,
        result=result,
    )
    status = LiveStatus(
        status.control,
        replace(status.runtime, completed_action_id=0xABCDEF),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )

    events = projector.observe(status, compiled, now_monotonic_s=5.1)
    failures = [event for event in events if event.kind == LiveRuntimeEventKind.FAILURE]

    assert len(failures) == 1
    assert failures[0].action_result == result
    assert failures[0].action_id == status.runtime.action_id != 0
    assert failures[0].source_node_id == active.source_node_id
    assert failures[0].occurrence_ordinal == active.occurrence_ordinal
    assert f"PC {active.instruction_index}" in failures[0].message
    assert expected_state in failures[0].message
    if state == ProgramState.STOPPING:
        assert "confirmed abort" not in failures[0].message.lower()


@pytest.mark.parametrize(
    "changes",
    [
        {"source_ordinal": 999},
        {"occurrence_ordinal": 999},
        {"active_pc": 999},
        {"action_id": 0},
    ],
)
def test_failure_latch_rejects_wrong_active_source_pc_or_action_identity(changes):
    compiled = _compile_example()
    active = _user_locations(compiled)[2]
    status = _status(
        compiled,
        _user_locations(compiled)[1],
        active=active,
        state=ProgramState.STOPPING,
        result=3,
    )
    invalid = LiveStatus(
        status.control,
        replace(status.runtime, **changes),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )

    events = LiveRuntimeEventProjector().observe(invalid, compiled, now_monotonic_s=5.1)
    assert not any(event.kind == LiveRuntimeEventKind.FAILURE for event in events)


def test_failure_latch_requires_terminal_or_stop_pending_state_and_fresh_snapshot():
    compiled = _compile_example()
    active = _user_locations(compiled)[2]
    status = _status(
        compiled,
        _user_locations(compiled)[1],
        active=active,
        state=ProgramState.RUNNING,
        result=2,
    )
    projector = LiveRuntimeEventProjector()
    stale = _status(
        compiled,
        _user_locations(compiled)[1],
        active=active,
        state=ProgramState.FAULT,
        result=2,
        now=3.0,
    )

    active_events = projector.observe(status, compiled, now_monotonic_s=5.1)
    assert not any(event.kind == LiveRuntimeEventKind.FAILURE for event in active_events)
    assert projector.observe(stale, compiled, now_monotonic_s=5.1) == ()


@pytest.mark.parametrize(
    ("result", "terminal_state"),
    [(4, ProgramState.ABORTED), (3, ProgramState.FAULT)],
)
def test_failure_latch_adds_one_confirmation_after_pending_state(result, terminal_state):
    compiled = _compile_example()
    locations = _user_locations(compiled)
    projector = LiveRuntimeEventProjector()
    pending = _status(
        compiled,
        locations[1],
        active=locations[2],
        state=ProgramState.STOPPING,
        result=result,
    )
    confirmed = LiveStatus(
        pending.control,
        replace(pending.runtime, program_state=terminal_state),
        received_monotonic_s=5.2,
        generation_changed_monotonic_s=5.2,
    )

    first = projector.observe(pending, compiled, now_monotonic_s=5.1)
    repeated_pending = projector.observe(pending, compiled, now_monotonic_s=5.15)
    second = projector.observe(confirmed, compiled, now_monotonic_s=5.3)
    repeated_terminal = projector.observe(confirmed, compiled, now_monotonic_s=5.4)

    assert sum(event.kind == LiveRuntimeEventKind.FAILURE for event in first) == 1
    pending_event = next(event for event in first if event.kind == LiveRuntimeEventKind.FAILURE)
    assert "stop confirmation pending" in pending_event.message
    assert repeated_pending == ()
    assert [event.kind for event in second] == [LiveRuntimeEventKind.FAILURE_CONFIRMATION]
    assert terminal_state.name in second[0].message
    assert "pending" not in second[0].message.lower()
    assert repeated_terminal == ()


@pytest.mark.parametrize(
    ("result", "state"),
    [(4, ProgramState.ABORTED), (3, ProgramState.FAULT)],
)
def test_first_terminal_failure_observation_does_not_claim_pending_stop(result, state):
    compiled = _compile_example()
    locations = _user_locations(compiled)
    status = _status(
        compiled,
        locations[0],
        active=locations[1],
        state=state,
        result=result,
    )

    events = LiveRuntimeEventProjector().observe(status, compiled, now_monotonic_s=5.1)
    failures = [event for event in events if event.kind == LiveRuntimeEventKind.FAILURE]

    assert len(failures) == 1
    assert f"program {state.name}" in failures[0].message
    assert "pending" not in failures[0].message.lower()
    assert not any(event.kind == LiveRuntimeEventKind.FAILURE_CONFIRMATION for event in events)


def test_failure_snapshot_projects_previous_success_and_active_failure_once():
    compiled = _compile_example()
    locations = _user_locations(compiled)
    previous_success = locations[0]
    failed_action = locations[1]
    status = _status(
        compiled,
        previous_success,
        active=failed_action,
        state=ProgramState.STOPPING,
        result=2,
    )
    projector = LiveRuntimeEventProjector()

    events = projector.observe(status, compiled, now_monotonic_s=5.1)
    duplicate = projector.observe(status, compiled, now_monotonic_s=5.2)

    assert [event.kind for event in events] == [
        LiveRuntimeEventKind.COMPLETION,
        LiveRuntimeEventKind.FAILURE,
    ]
    assert events[0].source_node_id == previous_success.source_node_id
    assert events[0].occurrence_ordinal == previous_success.occurrence_ordinal
    assert events[1].source_node_id == failed_action.source_node_id
    assert events[1].action_id == status.runtime.action_id
    assert duplicate == ()


def test_old_failure_latch_is_not_assigned_to_a_new_active_action_id():
    compiled = _compile_example()
    locations = _user_locations(compiled)
    projector = LiveRuntimeEventProjector()
    failed = _status(
        compiled,
        locations[0],
        active=locations[1],
        state=ProgramState.STOPPING,
        result=2,
        action_id=88,
    )
    next_action = LiveStatus(
        failed.control,
        replace(
            failed.runtime,
            program_state=ProgramState.RUNNING,
            active_pc=locations[2].instruction_index,
            source_ordinal=locations[2].source_ordinal,
            occurrence_ordinal=locations[2].occurrence_ordinal,
            action_id=89,
        ),
        received_monotonic_s=5.2,
        generation_changed_monotonic_s=5.2,
    )

    first = projector.observe(failed, compiled, now_monotonic_s=5.1)
    second = projector.observe(next_action, compiled, now_monotonic_s=5.3)

    assert sum(event.kind == LiveRuntimeEventKind.FAILURE for event in first) == 1
    assert not any(event.kind == LiveRuntimeEventKind.FAILURE for event in second)


def test_event_journal_projects_all_six_kinds_with_distinct_messages():
    compiled = _compile_example()
    kinds = tuple(EventJournalKind)
    records = tuple(
        _journal_record(compiled, index, kind)
        for index, kind in enumerate(kinds, start=1)
    )
    status = _journal_status(compiled, records, next_sequence=7)

    events = LiveRuntimeEventProjector().observe(status, compiled, now_monotonic_s=5.1)

    assert len(events) == 6
    messages = [event.message for event in events]
    assert len(set(messages)) == 6
    assert [event.kind for event in events] == [
        LiveRuntimeEventKind.COMPLETION,
        LiveRuntimeEventKind.PROGRAM_COMPLETION,
        LiveRuntimeEventKind.FAILURE,
        LiveRuntimeEventKind.FAILURE,
        LiveRuntimeEventKind.FAILURE_CONFIRMATION,
        LiveRuntimeEventKind.FAILURE,
    ]
    assert "PLC completion" in messages[0]
    assert "PLC program completion" in messages[1]
    assert "failure pending stop" in messages[2]
    assert "terminal action failure" in messages[3]
    assert "STOP confirmed without active action" in messages[4]
    assert "non-action fault" in messages[5]
    assert all(event.source_node_id is not None for event in (events[0], events[2], events[3], events[5]))
    assert events[1].source_node_id is None
    assert events[4].source_node_id is None


def test_journal_synthetic_end_completion_has_no_user_block_identity():
    compiled = _compile_example()
    record = _journal_record(compiled, 1, EventJournalKind.PROGRAM_COMPLETION)
    event = LiveRuntimeEventProjector().observe(
        _journal_status(compiled, (record,)),
        compiled,
        now_monotonic_s=5.1,
    )[0]

    assert event.kind == LiveRuntimeEventKind.PROGRAM_COMPLETION
    assert event.pc == compiled.instruction_count - 1
    assert event.source_node_id is None
    assert event.occurrence_ordinal is None
    assert "DONE at synthetic END" in event.message
    assert all(location.source_node_id not in event.message for location in _user_locations(compiled))


@pytest.mark.parametrize(
    "changes",
    [
        {"source_ordinal": 999},
        {"occurrence_ordinal": 999},
        {"program_revision": 999},
        {"image_crc32": 999},
    ],
)
def test_journal_source_mapping_requires_exact_image_pc_source_and_occurrence(changes):
    compiled = _compile_example()
    location = _user_locations(compiled)[1]
    record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)
    invalid = replace(record, **changes)

    event = LiveRuntimeEventProjector().observe(
        _journal_status(compiled, (invalid,)),
        compiled,
        now_monotonic_s=5.1,
    )[0]

    assert event.kind == LiveRuntimeEventKind.COMPLETION
    assert event.source_node_id is None
    assert event.occurrence_ordinal is None
    assert location.source_node_id not in event.message


def test_journal_maps_only_exact_local_instruction_identity():
    compiled = _compile_example()
    location = _user_locations(compiled)[1]
    record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)

    event = LiveRuntimeEventProjector().observe(
        _journal_status(compiled, (record,)),
        compiled,
        now_monotonic_s=5.1,
    )[0]

    assert event.source_node_id == location.source_node_id
    assert event.occurrence_ordinal == location.occurrence_ordinal
    assert f"PC {location.instruction_index}" in event.message


def test_historical_other_run_and_image_stays_generic_and_unattributed():
    compiled = _compile_example()
    location = _user_locations(compiled)[1]
    local_record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)
    historical = replace(
        local_record,
        run_id=9001,
        program_revision=compiled.revision + 1,
        image_crc32=compiled.image_crc32 ^ 0x01,
    )

    event = LiveRuntimeEventProjector().observe(
        _journal_status(compiled, (historical,)),
        compiled,
        now_monotonic_s=5.1,
    )[0]

    assert event.run_id == 9001
    assert event.source_node_id is None
    assert event.occurrence_ordinal is None
    assert location.source_node_id not in event.message
    assert "run 9001" in event.message


def test_journal_reports_initial_history_gap_and_midstream_overrun_once():
    compiled = _compile_example()
    first_records = (
        _journal_record(compiled, 3, EventJournalKind.INSTRUCTION_COMPLETION),
        _journal_record(compiled, 4, EventJournalKind.PROGRAM_COMPLETION),
    )
    projector = LiveRuntimeEventProjector()
    initial = projector.observe(
        _journal_status(
            compiled,
            first_records,
            oldest_sequence=3,
            next_sequence=5,
        ),
        compiled,
        now_monotonic_s=5.1,
    )
    repeated_initial = projector.observe(
        _journal_status(
            compiled,
            first_records,
            oldest_sequence=3,
            next_sequence=5,
            now=5.2,
        ),
        compiled,
        now_monotonic_s=5.3,
    )
    overrun = projector.observe(
        _journal_status(
            compiled,
            (_journal_record(compiled, 7, EventJournalKind.STOP_CONFIRMED_WITHOUT_ACTION),),
            oldest_sequence=7,
            next_sequence=8,
            now=5.4,
        ),
        compiled,
        now_monotonic_s=5.5,
    )

    assert [event.kind for event in initial] == [
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.COMPLETION,
        LiveRuntimeEventKind.PROGRAM_COMPLETION,
    ]
    assert "events 1..2" in initial[0].message
    assert repeated_initial == ()
    assert [event.kind for event in overrun] == [
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.FAILURE_CONFIRMATION,
    ]
    assert "events 5..6" in overrun[0].message


def test_journal_reports_transport_gap_between_retained_records():
    compiled = _compile_example()
    records = (
        _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION),
        _journal_record(compiled, 4, EventJournalKind.NON_ACTION_FAULT),
    )
    status = _journal_status(
        compiled,
        records,
        next_sequence=5,
        gap=(2, 3),
    )

    events = LiveRuntimeEventProjector().observe(status, compiled, now_monotonic_s=5.1)

    assert [event.kind for event in events] == [
        LiveRuntimeEventKind.COMPLETION,
        LiveRuntimeEventKind.GAP,
        LiveRuntimeEventKind.FAILURE,
    ]
    assert "events 2..3" in events[1].message


def test_repeated_journal_snapshot_is_deduplicated_by_boot_session_and_sequence():
    compiled = _compile_example()
    record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)
    status = _journal_status(compiled, (record,))
    projector = LiveRuntimeEventProjector()

    first = projector.observe(status, compiled, now_monotonic_s=5.1)
    duplicate = projector.observe(
        replace(status, received_monotonic_s=5.2, generation_changed_monotonic_s=5.2),
        compiled,
        now_monotonic_s=5.3,
    )

    assert len(first) == 1
    assert first[0].kind == LiveRuntimeEventKind.COMPLETION
    assert duplicate == ()


def test_supported_empty_journal_suppresses_latest_latch_fallback():
    compiled = _compile_example()
    completed = _user_locations(compiled)[1]
    status = _journal_status(compiled, (), next_sequence=1, completed=completed)

    events = LiveRuntimeEventProjector().observe(status, compiled, now_monotonic_s=5.1)

    assert events == ()


def test_supported_journal_with_mismatched_header_identity_rejects_without_fallback():
    compiled = _compile_example()
    completed = _user_locations(compiled)[1]
    record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)
    status = _journal_status(
        compiled,
        (record,),
        header_boot_id=90,
        completed=completed,
    )

    events = LiveRuntimeEventProjector().observe(status, compiled, now_monotonic_s=5.1)

    assert len(events) == 1
    assert events[0].kind == LiveRuntimeEventKind.GAP
    assert "feed error" in events[0].message
    assert events[0].source_node_id is None


def test_stale_journal_status_does_not_advance_or_emit_cursor():
    compiled = _compile_example()
    record = _journal_record(compiled, 1, EventJournalKind.INSTRUCTION_COMPLETION)
    stale = _journal_status(compiled, (record,), now=3.0)
    projector = LiveRuntimeEventProjector()

    assert projector.observe(stale, compiled, now_monotonic_s=5.1) == ()
    fresh = replace(
        stale,
        received_monotonic_s=5.2,
        generation_changed_monotonic_s=5.2,
        control_generation_changed_monotonic_s=5.2,
    )
    fresh_events = projector.observe(fresh, compiled, now_monotonic_s=5.3)

    assert len(fresh_events) == 1
    assert fresh_events[0].kind == LiveRuntimeEventKind.COMPLETION
