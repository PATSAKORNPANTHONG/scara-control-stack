from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.execution.codesys_mode import (
    CodesysSequenceMode,
    CodesysSequencePhase,
    RequestPhase,
)
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import (
    RUNTIME_FLAG_PROGRAM_BINDING_VALID,
    ControlResult,
    Operation,
    ProgramState,
    RuntimeSnapshot,
)
from scara_studio.upload import UploadRejected

NOW = 120.0
CALIBRATION = 0x11223344
TOOL = 0x55667788
SESSION_ID = 0x12345678
ALL_CAPABILITIES = 0x003F


@pytest.fixture
def bound_document():
    path = (
        Path(__file__).resolve().parents[3]
        / "docs"
        / "scara_visual_programming"
        / "examples"
        / "pick_place.simulation.json"
    )
    document = json.loads(path.read_text(encoding="utf-8"))
    document["simulation_only"] = False
    document["machine_binding"] = {
        "machine_id": "test_scara",
        "calibration_fingerprint": f"{CALIBRATION:08X}",
        "tool_fingerprint": f"{TOOL:08X}",
        "verified_at": "2026-10-08T00:00:00Z",
    }
    return document


def _status(now, *, session_id=0, lease=0, request_id=8, generation=2,
            active_revision=4, active_crc32=0xAABBCCDD,
            program_state=ProgramState.READY, capabilities=ALL_CAPABILITIES,
            calibration=CALIBRATION, tool=TOOL, flags=RUNTIME_FLAG_PROGRAM_BINDING_VALID):
    control = ControlResult(
        capabilities=capabilities,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=123,
        session_id=session_id,
        completed_request_id=request_id,
        result=1,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=active_revision,
        active_crc32=active_crc32,
        calibration_fingerprint=calibration,
        tool_fingerprint=tool,
        command_owner=0,
        lease_remaining_ms=lease,
        heartbeat_token=0,
        upload_state=2,
        snapshot_generation=generation,
    )
    runtime = RuntimeSnapshot(
        generation=generation,
        boot_id=123,
        session_id=session_id,
        run_id=0,
        program_revision=active_revision,
        image_crc32=active_crc32,
        program_state=int(program_state),
        action_phase=0,
        active_pc=0xFFFF,
        instruction_count=5,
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
        calibration_fingerprint=calibration,
        tool_fingerprint=tool,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=flags,
        feedback_age_ms=0,
        uptime_ms=1000,
    )
    return LiveStatus(
        control,
        runtime,
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
        control_generation_changed_monotonic_s=now - 0.02,
    )


def _advance(status, now, *, control=None, runtime=None):
    control_changes = {"snapshot_generation": status.control.snapshot_generation + 2}
    runtime_changes = {"generation": status.runtime.generation + 2}
    control_changes.update(control or {})
    runtime_changes.update(runtime or {})
    return LiveStatus(
        replace(status.control, **control_changes),
        replace(status.runtime, **runtime_changes),
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
        control_generation_changed_monotonic_s=now - 0.02,
    )


def _runner(now, queued):
    ids = {"session": SESSION_ID, "upload": 77, "run": 83}
    return CodesysSequenceMode(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
        id_factory=lambda kind: ids[kind],
    )


def _acquire_and_upload_start(runner, document, status, now):
    hello = runner.start(document, status)
    assert hello.operation == Operation.HELLO
    assert hello.session_id == SESSION_ID
    assert runner.request_published(hello)
    now[0] += 0.1
    status = _advance(
        status,
        now[0],
        control={
            "session_id": SESSION_ID,
            "completed_request_id": hello.request_id,
            "lease_remaining_ms": 1000,
        },
        runtime={"session_id": SESSION_ID},
    )
    snapshot = runner.status_received(status)
    assert snapshot.phase == CodesysSequencePhase.UPLOADING
    return status


def _finish_upload_and_start_run(runner, document, status, now):
    while runner.status.phase == CodesysSequencePhase.UPLOADING:
        request = runner.status.current_request
        assert request is not None
        assert runner.request_published(request)
        control = {
            "completed_request_id": request.request_id,
            "lease_remaining_ms": 1000,
            "result": 1,
        }
        runtime = {}
        if request.operation == Operation.BEGIN_UPLOAD:
            control.update(staging_upload_id=request.upload_id, upload_state=1)
        elif request.operation == Operation.UPLOAD_CHUNK:
            received_words = min(
                (request.chunk_index + 1) * 120, request.total_image_words
            )
            control.update(
                staging_upload_id=request.upload_id,
                next_chunk_index=request.chunk_index + 1,
                received_words=received_words,
                upload_state=1,
            )
        elif request.operation == Operation.COMMIT_UPLOAD:
            control.update(
                staging_upload_id=0,
                next_chunk_index=0,
                received_words=0,
                upload_state=2,
                active_revision=request.program_revision,
                active_crc32=request.image_crc32,
            )
            runtime.update(
                program_revision=request.program_revision,
                image_crc32=request.image_crc32,
                flags=status.runtime.flags | RUNTIME_FLAG_PROGRAM_BINDING_VALID,
            )
        else:
            raise AssertionError(request.operation)
        now[0] += 0.1
        status = _advance(status, now[0], control=control, runtime=runtime)
        runner.status_received(status)
    run = runner.status.current_request
    assert run is not None and run.operation == Operation.RUN
    assert run.run_id == 83
    assert runner.status.phase == CodesysSequencePhase.STARTING
    assert runner.status.progress == 1.0
    return status, run


def _mark_running(runner, request, status, now):
    assert runner.request_published(request)
    now[0] += 0.1
    running = _advance(
        status,
        now[0],
        control={
            "completed_request_id": request.request_id,
            "result": 1,
            "lease_remaining_ms": 1000,
            "command_owner": 2,
        },
        runtime={
            "run_id": request.run_id,
            "program_state": ProgramState.RUNNING,
            "command_owner": 2,
            "flags": status.runtime.flags | RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        },
    )
    runner.status_received(running)
    assert runner.status.phase == CodesysSequencePhase.RUNNING
    return running


@pytest.mark.parametrize(
    "status_changes,document_changes,mode",
    [
        ({}, {"execution_mode": "direct_psoc"}, None),
        ({"received_age": 3.0}, {}, None),
        ({"capabilities": 0}, {}, None),
        ({"calibration": 0xDEADBEEF}, {}, None),
        ({"tool": 0xDEADBEEF}, {}, None),
        ({}, {"simulation_only": True}, None),
        ({}, {"machine_binding": None}, None),
        ({}, {}, "direct_psoc"),
    ],
)
def test_preflight_blockers_do_not_queue_any_request(
    bound_document, status_changes, document_changes, mode
):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    document = copy.deepcopy(bound_document)
    document.update(document_changes)
    status_args = {key: value for key, value in status_changes.items() if key != "received_age"}
    status = _status(now[0], **status_args)
    if "received_age" in status_changes:
        status = replace(status, received_monotonic_s=now[0] - status_changes["received_age"])

    with pytest.raises(UploadRejected):
        runner.start(document, status, execution_mode=mode)
    assert queued == []
    assert runner.status.phase == CodesysSequencePhase.FAILED


def test_mode_rejects_unsupported_direct_psoc_document_before_queue(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    bound_document["execution_mode"] = "direct_psoc"
    with pytest.raises(UploadRejected, match="execution mode"):
        runner.start(bound_document, _status(now[0]))
    assert queued == []


def test_sequence_uploads_runs_exact_image_and_explicitly_releases(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    status = _acquire_and_upload_start(runner, bound_document, _status(now[0]), now)
    status, run = _finish_upload_and_start_run(runner, bound_document, status, now)
    assert run.program_revision == status.control.active_revision
    assert run.image_crc32 == status.control.active_crc32
    assert run.program_revision == status.runtime.program_revision
    assert run.image_crc32 == status.runtime.image_crc32

    running = _mark_running(runner, run, status, now)
    assert runner.status.last_accepted_request == run
    now[0] += 0.1
    done = _advance(
        running,
        now[0],
        control={"command_owner": 0},
        runtime={"program_state": ProgramState.DONE, "command_owner": 0},
    )
    runner.status_received(done)
    release = runner.status.current_request
    assert release is not None and release.operation == Operation.RELEASE_SESSION
    assert runner.status.phase == CodesysSequencePhase.RELEASING
    assert runner.status.terminal_state == ProgramState.DONE
    assert runner.request_published(release)

    now[0] += 0.1
    half_released = _advance(
        done,
        now[0],
        control={
            "session_id": 0,
            "completed_request_id": release.request_id,
            "lease_remaining_ms": 0,
            "result": 1,
        },
    )
    snapshot = runner.status_received(half_released)
    assert snapshot.phase == CodesysSequencePhase.RELEASING
    assert snapshot.request_phase == RequestPhase.ACCEPTED

    now[0] += 0.1
    released = _advance(
        half_released,
        now[0],
        runtime={"session_id": 0},
        control={"snapshot_generation": half_released.control.snapshot_generation + 2},
    )
    assert runner.status_received(released).phase == CodesysSequencePhase.COMPLETED
    assert [request.operation for request in queued].count(Operation.HELLO) == 1
    assert [request.operation for request in queued].count(Operation.RELEASE_SESSION) == 1


def test_uncertain_publication_and_timeout_never_replay(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    request = runner.start(bound_document, _status(now[0]))
    assert runner.request_published(request)
    assert runner.request_rejected(request, "connection lost after FC16")
    assert runner.status.phase == CodesysSequencePhase.FAILED
    assert "uncertain" in runner.status.error
    assert queued == [request]

    now2 = [NOW]
    queued2 = []
    runner2 = _runner(now2, queued2)
    timed = runner2.start(bound_document, _status(now2[0]))
    assert runner2.request_published(timed)
    now2[0] += 5.1
    assert runner2.tick().phase == CodesysSequencePhase.FAILED
    assert queued2 == [timed]


def test_stop_waits_for_correlated_stopping_and_aborted_terminal(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    status = _acquire_and_upload_start(runner, bound_document, _status(now[0]), now)
    status, run = _finish_upload_and_start_run(runner, bound_document, status, now)
    running = _mark_running(runner, run, status, now)
    stop = runner.stop(running)
    assert stop.operation == Operation.STOP
    assert runner.request_published(stop)

    now[0] += 0.1
    stopping = _advance(
        running,
        now[0],
        control={"completed_request_id": stop.request_id, "result": 3},
        runtime={"program_state": ProgramState.STOPPING},
    )
    assert runner.status_received(stopping).phase == CodesysSequencePhase.STOPPING
    assert runner.status.current_request == stop
    assert not any(request.operation == Operation.RELEASE_SESSION for request in queued)

    now[0] += 0.1
    aborted = _advance(
        stopping,
        now[0],
        control={"result": 1, "command_owner": 0},
        runtime={"program_state": ProgramState.ABORTED, "command_owner": 0},
    )
    runner.status_received(aborted)
    assert runner.status.terminal_state == ProgramState.ABORTED
    assert runner.status.current_request.operation == Operation.RELEASE_SESSION


def test_stop_preempts_only_a_published_pause_after_plc_acceptance(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    status = _acquire_and_upload_start(runner, bound_document, _status(now[0]), now)
    status, run = _finish_upload_and_start_run(runner, bound_document, status, now)
    running = _mark_running(runner, run, status, now)

    pause = runner.pause(running)
    assert pause.operation == Operation.PAUSE and pause.run_id == run.run_id
    assert runner.request_published(pause)
    with pytest.raises(UploadRejected):
        runner.stop(running)

    now[0] += 0.1
    pausing = _advance(
        running,
        now[0],
        control={"completed_request_id": pause.request_id, "result": 3},
        runtime={"program_state": ProgramState.PAUSING},
    )
    stop = runner.stop(pausing)
    assert stop.operation == Operation.STOP
    assert stop.run_id == run.run_id
    assert stop.request_id == pause.request_id + 1
    assert runner.request_published(stop)
    assert [request.operation for request in queued[-2:]] == [Operation.PAUSE, Operation.STOP]


def test_pause_and_resume_follow_correlated_runtime_transitions(bound_document):
    now = [NOW]
    queued = []
    runner = _runner(now, queued)
    status = _acquire_and_upload_start(runner, bound_document, _status(now[0]), now)
    status, run = _finish_upload_and_start_run(runner, bound_document, status, now)
    running = _mark_running(runner, run, status, now)

    pause = runner.pause(running)
    assert pause.run_id == run.run_id
    assert runner.request_published(pause)
    now[0] += 0.1
    pausing = _advance(
        running,
        now[0],
        control={"completed_request_id": pause.request_id, "result": 3},
        runtime={"program_state": ProgramState.PAUSING},
    )
    assert runner.status_received(pausing).phase == CodesysSequencePhase.PAUSING

    now[0] += 0.1
    paused = _advance(
        pausing,
        now[0],
        control={"result": 1},
        runtime={"program_state": ProgramState.PAUSED},
    )
    assert runner.status_received(paused).phase == CodesysSequencePhase.PAUSED

    resume = runner.resume(paused)
    assert resume.run_id == run.run_id
    assert runner.request_published(resume)
    now[0] += 0.1
    resumed = _advance(
        paused,
        now[0],
        control={"completed_request_id": resume.request_id, "result": 1},
        runtime={"program_state": ProgramState.RUNNING},
    )
    assert runner.status_received(resumed).phase == CodesysSequencePhase.RUNNING
