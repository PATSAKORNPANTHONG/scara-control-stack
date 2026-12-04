from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from scara_studio.compiler import CompileResult, compile_project
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import ControlResult, ProgramState, RuntimeSnapshot
from scara_studio.runtime_mapping import resolve_live_source

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def make_live_status(compiled: CompileResult, location, **runtime_changes) -> LiveStatus:
    control = ControlResult(
        capabilities=0, max_instructions=256, instruction_words=24,
        max_chunk_words=120, boot_id=91, session_id=17,
        completed_request_id=0, result=0, reason=0, staging_upload_id=0,
        next_chunk_index=0, received_words=0,
        active_revision=compiled.revision, active_crc32=compiled.image_crc32,
        calibration_fingerprint=0, tool_fingerprint=0, command_owner=2,
        lease_remaining_ms=700, heartbeat_token=2, upload_state=2,
    )
    runtime = RuntimeSnapshot(
        generation=4, boot_id=91, session_id=17, run_id=23,
        program_revision=compiled.revision, image_crc32=compiled.image_crc32,
        program_state=ProgramState.RUNNING, action_phase=3,
        active_pc=location.instruction_index, instruction_count=compiled.instruction_count,
        source_ordinal=location.source_ordinal, occurrence_ordinal=location.occurrence_ordinal,
        action_id=88, last_completed_pc=location.instruction_index - 1,
        last_action_result=1, completed_action_id=87, error=0,
        controller_reject_reason=0, controller_fault_word=0, command_owner=2,
        elapsed_run_ms=1000, elapsed_action_ms=100, heartbeat_age_ms=5,
        pose_um=(1000, 2000, 3000), calibration_fingerprint=0,
        tool_fingerprint=0, completed_source_ordinal=0,
        completed_occurrence_ordinal=0, flags=0, feedback_age_ms=100,
        uptime_ms=10000,
    )
    return LiveStatus(control, replace(runtime, **runtime_changes), 5.0)


def test_live_pc_maps_only_to_matching_compiled_image_and_repeat_occurrence():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.repeat_path and item.source_node_id)
    status = make_live_status(compiled, location)

    mapped = resolve_live_source(status, compiled, now_monotonic_s=5.5)

    assert mapped is not None
    assert mapped.boot_id == 91
    assert mapped.session_id == 17
    assert mapped.run_id == 23
    assert mapped.program_revision == compiled.revision
    assert mapped.image_crc32 == compiled.image_crc32
    assert mapped.instruction_index == location.instruction_index
    assert mapped.source_node_id == location.source_node_id
    assert mapped.occurrence_ordinal == location.occurrence_ordinal


def test_live_pc_does_not_map_an_edited_or_other_program_image():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.source_node_id)
    status = make_live_status(compiled, location)
    other_document = json.loads(json.dumps(document))
    other_document["revision"] += 1
    other_document["name"] = "Different local document revision"
    other_compile = compile_project(other_document)

    assert resolve_live_source(status, other_compile, now_monotonic_s=5.5) is None
    assert resolve_live_source(
        status,
        replace(compiled, image_crc32=compiled.image_crc32 ^ 1),
        now_monotonic_s=5.5,
    ) is None
    assert resolve_live_source(status, compiled, now_monotonic_s=7.0) is None


def test_live_pc_requires_valid_run_identity_state_pc_and_source_ordinals():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.source_node_id)
    status = make_live_status(compiled, location)

    assert resolve_live_source(None, compiled, now_monotonic_s=5.5) is None
    assert resolve_live_source(status, None, now_monotonic_s=5.5) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, run_id=0), 5.0), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, session_id=0), 5.0), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, program_state=ProgramState.READY), 5.0), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, active_pc=compiled.instruction_count), 5.0), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, source_ordinal=location.source_ordinal + 1), 5.0), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, replace(status.runtime, occurrence_ordinal=location.occurrence_ordinal + 1), 5.0), compiled, now_monotonic_s=5.5
    ) is None


def test_live_pc_rejects_cross_session_identity_and_control_snapshot_mismatches():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.source_node_id)
    status = make_live_status(compiled, location)

    mismatched_controls = (
        replace(status.control, boot_id=status.control.boot_id + 1),
        replace(status.control, session_id=status.control.session_id + 1),
        replace(status.control, active_revision=status.control.active_revision + 1),
        replace(status.control, active_crc32=status.control.active_crc32 ^ 1),
    )
    mismatched_runtimes = (
        replace(status.runtime, boot_id=status.runtime.boot_id + 1),
        replace(status.runtime, session_id=status.runtime.session_id + 1),
        replace(status.runtime, instruction_count=status.runtime.instruction_count + 1),
    )

    for control in mismatched_controls:
        assert resolve_live_source(
            LiveStatus(control, status.runtime, status.received_monotonic_s),
            compiled,
            now_monotonic_s=5.5,
        ) is None
    for runtime in mismatched_runtimes:
        assert resolve_live_source(
            LiveStatus(status.control, runtime, status.received_monotonic_s),
            compiled,
            now_monotonic_s=5.5,
        ) is None


def test_live_pc_maps_active_source_but_not_other_nonterminal_states():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.source_node_id)
    status = make_live_status(compiled, location)

    for state in (ProgramState.RUNNING, ProgramState.PAUSING, ProgramState.PAUSED, ProgramState.STOPPING):
        runtime = replace(status.runtime, program_state=state)
        assert resolve_live_source(
            LiveStatus(status.control, runtime, status.received_monotonic_s),
            compiled,
            now_monotonic_s=5.5,
        ) is not None
    for state in (ProgramState.EMPTY, ProgramState.READY, ProgramState.ABORTED, ProgramState.FAULT):
        runtime = replace(status.runtime, program_state=state)
        assert resolve_live_source(
            LiveStatus(status.control, runtime, status.received_monotonic_s),
            compiled,
            now_monotonic_s=5.5,
        ) is None


def test_done_snapshot_maps_the_last_completed_source_through_synthetic_end():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    last_source = next(item for item in reversed(compiled.locations) if item.source_node_id)
    terminal = next(item for item in reversed(compiled.locations) if item.source_node_id is None)
    status = make_live_status(compiled, last_source)
    done_runtime = replace(
        status.runtime,
        program_state=ProgramState.DONE,
        active_pc=compiled.instruction_count,
        last_completed_pc=terminal.instruction_index,
        last_action_result=1,
        completed_source_ordinal=last_source.source_ordinal,
        completed_occurrence_ordinal=last_source.occurrence_ordinal,
    )

    mapped = resolve_live_source(
        LiveStatus(status.control, done_runtime, status.received_monotonic_s),
        compiled,
        now_monotonic_s=5.5,
    )

    assert mapped is not None
    assert mapped.completed is True
    assert mapped.instruction_index == last_source.instruction_index
    assert mapped.source_node_id == last_source.source_node_id
    assert mapped.occurrence_ordinal == last_source.occurrence_ordinal


def test_done_mapping_requires_success_valid_last_pc_and_exact_image():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    last_source = next(item for item in reversed(compiled.locations) if item.source_node_id)
    earlier_source = next(item for item in compiled.locations if item.source_node_id)
    terminal = next(item for item in reversed(compiled.locations) if item.source_node_id is None)
    assert earlier_source.instruction_index < last_source.instruction_index
    status = make_live_status(compiled, last_source)
    done = replace(
        status.runtime,
        program_state=ProgramState.DONE,
        active_pc=compiled.instruction_count,
        last_completed_pc=terminal.instruction_index,
        last_action_result=1,
        completed_source_ordinal=last_source.source_ordinal,
        completed_occurrence_ordinal=last_source.occurrence_ordinal,
    )

    for runtime in (
        replace(done, last_action_result=0),
        replace(done, last_completed_pc=0xFFFF),
        replace(done, last_completed_pc=compiled.instruction_count),
        replace(done, completed_source_ordinal=last_source.source_ordinal + 1),
        replace(done, completed_source_ordinal=0, completed_occurrence_ordinal=0),
        replace(done, completed_source_ordinal=0, completed_occurrence_ordinal=1),
        replace(
            done,
            completed_source_ordinal=earlier_source.source_ordinal,
            completed_occurrence_ordinal=earlier_source.occurrence_ordinal,
        ),
        replace(done, completed_occurrence_ordinal=last_source.occurrence_ordinal + 1),
    ):
        assert resolve_live_source(
            LiveStatus(status.control, runtime, status.received_monotonic_s),
            compiled,
            now_monotonic_s=5.5,
        ) is None
    assert resolve_live_source(
        LiveStatus(status.control, done, status.received_monotonic_s),
        replace(compiled, image_crc32=compiled.image_crc32 ^ 1),
        now_monotonic_s=5.5,
    ) is None


def test_live_pc_requires_fresh_nonfuture_snapshot_and_executable_source_row():
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    compiled = compile_project(document)
    location = next(item for item in compiled.locations if item.source_node_id)
    status = make_live_status(compiled, location)

    assert resolve_live_source(
        LiveStatus(status.control, status.runtime, 5.6), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(
        LiveStatus(status.control, status.runtime, float("nan")), compiled, now_monotonic_s=5.5
    ) is None
    assert resolve_live_source(status, compiled, now_monotonic_s=float("inf")) is None
    assert resolve_live_source(
        status, compiled, now_monotonic_s=6.5, max_snapshot_age_ms=1500
    ) is not None
    assert resolve_live_source(
        status, compiled, now_monotonic_s=6.500001, max_snapshot_age_ms=1500
    ) is None
    assert resolve_live_source(
        LiveStatus(
            status.control,
            status.runtime,
            received_monotonic_s=6.4,
            generation_changed_monotonic_s=4.8,
        ),
        compiled,
        now_monotonic_s=6.5,
    ) is None

    terminal_location = next(item for item in compiled.locations if item.source_node_id is None)
    terminal_status = make_live_status(compiled, terminal_location)
    assert resolve_live_source(terminal_status, compiled, now_monotonic_s=5.5) is None
