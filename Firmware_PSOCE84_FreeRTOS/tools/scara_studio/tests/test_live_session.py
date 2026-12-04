from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.compiler import compile_project
from scara_studio.live_monitor import LiveStatus
from scara_studio.live_session import LiveSessionLifecycle, LiveSessionState
from scara_studio.protocol import (
    RUNTIME_FLAG_PROGRAM_BINDING_VALID,
    ControlRequest,
    ControlResult,
    Operation,
    ProgramState,
    RuntimeSnapshot,
)
from scara_studio.upload import UploadRejected


CALIBRATION = 0x11223344
TOOL = 0x55667788
INITIAL_TIME = 120.0
SESSION_ID = 0x12345678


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
            heartbeat_token=0, result=1, upload_state=2, active_revision=4,
            active_crc32=0xAABBCCDD, program_state=ProgramState.READY,
            runtime_generation=None, runtime_session_id=None):
    runtime_generation = generation if runtime_generation is None else runtime_generation
    runtime_session_id = session_id if runtime_session_id is None else runtime_session_id
    control = ControlResult(
        capabilities=0x003F,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=123,
        session_id=session_id,
        completed_request_id=request_id,
        result=result,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=active_revision,
        active_crc32=active_crc32,
        calibration_fingerprint=CALIBRATION,
        tool_fingerprint=TOOL,
        command_owner=0,
        lease_remaining_ms=lease,
        heartbeat_token=heartbeat_token,
        upload_state=upload_state,
        snapshot_generation=generation,
    )
    runtime = RuntimeSnapshot(
        generation=runtime_generation,
        boot_id=123,
        session_id=runtime_session_id,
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
        calibration_fingerprint=CALIBRATION,
        tool_fingerprint=TOOL,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0,
        uptime_ms=1000,
    )
    return LiveStatus(
        control,
        runtime,
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
    )


def _with_control_status(status, now, request, *, operation, lease=1000, compiled=None):
    control_changes = {
        "snapshot_generation": status.control.snapshot_generation + 2,
        "result": 1,
        "reason": 0,
        "lease_remaining_ms": lease,
    }
    runtime_changes = {"generation": status.runtime.generation + 2}
    if operation == Operation.BEGIN_UPLOAD:
        control_changes.update(
            completed_request_id=request.request_id,
            staging_upload_id=request.upload_id,
            next_chunk_index=0,
            received_words=0,
            upload_state=1,
        )
    elif operation == Operation.UPLOAD_CHUNK:
        received = min((request.chunk_index + 1) * 120, request.total_image_words)
        control_changes.update(
            completed_request_id=request.request_id,
            staging_upload_id=request.upload_id,
            next_chunk_index=request.chunk_index + 1,
            received_words=received,
            upload_state=1,
        )
    elif operation == Operation.COMMIT_UPLOAD:
        assert compiled is not None
        control_changes.update(
            completed_request_id=request.request_id,
            staging_upload_id=0,
            next_chunk_index=0,
            received_words=0,
            upload_state=2,
            active_revision=compiled.revision,
            active_crc32=compiled.image_crc32,
        )
        runtime_changes.update(
            program_revision=compiled.revision,
            image_crc32=compiled.image_crc32,
            flags=status.runtime.flags | RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        )
    else:
        raise AssertionError(operation)
    return LiveStatus(
        replace(status.control, **control_changes),
        replace(status.runtime, **runtime_changes),
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
    )


def _heartbeat_status(status, now, request):
    return LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            heartbeat_token=request.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(status.runtime, generation=status.runtime.generation + 2),
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
    )


def _hello_status(status, now, request):
    return LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            session_id=request.session_id,
            completed_request_id=request.request_id,
            result=1,
            lease_remaining_ms=1000,
            heartbeat_token=0,
        ),
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            session_id=request.session_id,
        ),
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
    )


def _ready_session_for_run(now, queued, document):
    compiled = compile_project(document, for_live=True)
    status = _status(
        now[0], active_revision=compiled.revision, active_crc32=compiled.image_crc32
    )
    status = LiveStatus(
        status.control,
        replace(status.runtime, flags=RUNTIME_FLAG_PROGRAM_BINDING_VALID),
        status.received_monotonic_s,
        generation_changed_monotonic_s=status.generation_changed_monotonic_s,
    )
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)
    return lifecycle, status, compiled


def test_lifecycle_acquires_renews_uploads_and_releases_with_one_sequence(bound_document):
    now = [INITIAL_TIME]
    queued = []

    def queue(request):
        queued.append(request)
        return True

    lifecycle = LiveSessionLifecycle(queue, clock=lambda: now[0])
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert hello.operation == Operation.HELLO
    assert lifecycle.request_published(hello)

    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)
    assert lifecycle.state == LiveSessionState.ACTIVE

    # Force an idle renewal; it must be correlated by heartbeat token and use
    # the same monotonically increasing request/token sequence.
    now[0] += 0.1
    status = _status(
        now[0],
        session_id=SESSION_ID,
        lease=300,
        request_id=hello.request_id,
        generation=status.control.snapshot_generation + 2,
        runtime_generation=status.runtime.generation + 2,
        heartbeat_token=0,
        upload_state=2,
        active_revision=status.control.active_revision,
        active_crc32=status.control.active_crc32,
    )
    assert lifecycle.status_received(status)
    heartbeat = lifecycle.pending_request
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == hello.request_id + 1
    assert heartbeat.commit_token == 1
    assert lifecycle.request_published(heartbeat)

    now[0] += 0.1
    status = _heartbeat_status(status, now[0], heartbeat)
    assert lifecycle.status_received(status)
    assert lifecycle.state == LiveSessionState.ACTIVE

    lifecycle.start_upload(bound_document, status, upload_id=77)
    request = lifecycle.pending_request
    assert request.operation == Operation.BEGIN_UPLOAD
    assert request.request_id == heartbeat.request_id + 1
    assert request.commit_token == heartbeat.commit_token + 1
    with pytest.raises(UploadRejected, match="active, idle lifecycle"):
        lifecycle.release(status)

    # The BEGIN ACK leaves a low lease, so the lifecycle inserts a heartbeat
    # before CHUNK 0; the later request ID must skip that heartbeat.
    assert lifecycle.request_published(request)
    now[0] += 0.1
    status = _with_control_status(
        status,
        now[0],
        request,
        operation=request.operation,
        lease=300,
    )
    assert lifecycle.status_received(status)
    request = lifecycle.pending_request
    assert request.operation == Operation.HEARTBEAT
    assert lifecycle.request_published(request)

    now[0] += 0.1
    status = _heartbeat_status(status, now[0], request)
    assert lifecycle.status_received(status)
    request = lifecycle.pending_request
    assert request.operation == Operation.UPLOAD_CHUNK
    assert request.request_id == heartbeat.request_id + 3

    compiled = compile_project(bound_document, for_live=True)
    while lifecycle.state == LiveSessionState.UPLOADING:
        request = lifecycle.pending_request
        assert request is not None
        if request.operation == Operation.HEARTBEAT:
            assert lifecycle.request_published(request)
            now[0] += 0.1
            status = _heartbeat_status(status, now[0], request)
        else:
            assert lifecycle.request_published(request)
            now[0] += 0.1
            status = _with_control_status(
                status,
                now[0],
                request,
                operation=request.operation,
                compiled=compiled if request.operation == Operation.COMMIT_UPLOAD else None,
            )
        lifecycle.status_received(status)
        assert lifecycle.state not in (LiveSessionState.FAILED, LiveSessionState.RELEASED)

    assert lifecycle.state == LiveSessionState.ACTIVE
    assert status.control.active_revision == compiled.revision
    assert status.control.active_crc32 == compiled.image_crc32
    last_upload_id = status.control.latest_nonheartbeat_request_id
    last_token = queued[-1].commit_token

    release = lifecycle.release(status)
    assert release.operation == Operation.RELEASE_SESSION
    assert release.request_id == last_upload_id + 1
    assert release.commit_token == last_token + 1
    assert lifecycle.request_published(release)

    now[0] += 0.1
    half_released = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            session_id=0,
            completed_request_id=release.request_id,
            result=1,
            lease_remaining_ms=0,
            heartbeat_token=status.control.heartbeat_token,
        ),
        # The runtime window still reflects the prior session in this read.
        replace(status.runtime, generation=status.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert not lifecycle.status_received(half_released)
    assert lifecycle.state == LiveSessionState.WAITING_FOR_RELEASE_ACK

    now[0] += 0.1
    released = LiveStatus(
        replace(half_released.control, snapshot_generation=half_released.control.snapshot_generation + 2),
        replace(half_released.runtime, generation=half_released.runtime.generation + 2, session_id=0),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(released)
    assert lifecycle.state == LiveSessionState.RELEASED
    assert lifecycle.session is None
    assert [request.operation for request in queued].count(Operation.HELLO) == 1
    assert [request.operation for request in queued].count(Operation.RELEASE_SESSION) == 1


def test_lifecycle_does_not_automatically_retry_uncertain_release():
    now = [INITIAL_TIME]
    queued = []
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    lifecycle.status_received(status)
    release = lifecycle.release(status)
    lifecycle.request_published(release)

    assert lifecycle.request_rejected(release, "connection lost after FC16")
    assert lifecycle.state == LiveSessionState.FAILED
    assert "outcome is uncertain" in lifecycle.error
    assert queued == [hello, release]


def test_lifecycle_adopts_correlated_run_and_renews_same_session_until_terminal():
    now = [INITIAL_TIME]
    queued = []
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)

    run_request = ControlRequest(
        Operation.RUN,
        request_id=hello.request_id + 1,
        session_id=SESSION_ID,
        boot_id=123,
        run_id=0x10203040,
        program_revision=status.control.active_revision,
        image_crc32=status.control.active_crc32,
        commit_token=1,
    )
    # The command coordinator published RUN; this lifecycle adopts only its
    # acknowledged result and never queues the motion command itself.
    queued.append(run_request)
    now[0] += 0.1
    running = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=run_request.request_id,
            result=1,
            lease_remaining_ms=700,
            command_owner=2,
        ),
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            run_id=run_request.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
            flags=status.runtime.flags | RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    lifecycle.attach_execution(run_request, running)
    assert lifecycle.state == LiveSessionState.EXECUTING
    heartbeat = lifecycle.pending_request
    assert heartbeat is not None
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == run_request.request_id + 1
    assert heartbeat.commit_token == run_request.commit_token + 1
    assert queued[-1] == heartbeat
    assert lifecycle.request_published(heartbeat)

    now[0] += 0.1
    renewed = LiveStatus(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(running.runtime, generation=running.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(renewed)
    assert lifecycle.state == LiveSessionState.EXECUTING
    assert lifecycle.pending_request is None

    now[0] += 0.1
    done = LiveStatus(
        replace(renewed.control, snapshot_generation=renewed.control.snapshot_generation + 2,
                command_owner=0),
        replace(renewed.runtime, generation=renewed.runtime.generation + 2,
                program_state=ProgramState.DONE, command_owner=0),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(done)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert lifecycle.terminal_program_state == ProgramState.DONE

    release = lifecycle.release(done)
    assert release.operation == Operation.RELEASE_SESSION
    assert release.request_id == heartbeat.request_id + 1
    assert release.commit_token == heartbeat.commit_token + 1


def test_lifecycle_adopts_accepted_run_without_binding_only_for_explicit_stop():
    now = [INITIAL_TIME]
    queued = []
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)
    run = ControlRequest(
        Operation.RUN,
        request_id=hello.request_id + 1,
        session_id=SESSION_ID,
        boot_id=123,
        run_id=0x55667788,
        program_revision=status.control.active_revision,
        image_crc32=status.control.active_crc32,
        commit_token=1,
    )
    running_without_binding = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=run.request_id,
            result=1,
            lease_remaining_ms=1000,
            command_owner=2,
        ),
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            run_id=run.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )

    lifecycle.attach_execution(run, running_without_binding)

    assert lifecycle.state == LiveSessionState.EXECUTING
    assert lifecycle.execution_lease is not None
    assert lifecycle.execution_lease.state.value == "stop_required"
    assert lifecycle.terminal_program_state is None
    assert lifecycle.pending_request is None
    stop = lifecycle.request_stop(running_without_binding)
    assert stop.operation == Operation.STOP
    assert [request.operation for request in queued] == [Operation.HELLO, Operation.STOP]


def test_lifecycle_consumes_known_run_rejection_without_losing_sequence():
    now = [INITIAL_TIME]
    queued = []
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)
    run_request = ControlRequest(
        Operation.RUN,
        request_id=hello.request_id + 1,
        session_id=SESSION_ID,
        boot_id=123,
        run_id=7,
        program_revision=status.control.active_revision,
        image_crc32=status.control.active_crc32,
        commit_token=1,
    )
    queued.append(run_request)
    now[0] += 0.1
    rejected = LiveStatus(
        replace(status.control, snapshot_generation=status.control.snapshot_generation + 2,
                completed_request_id=run_request.request_id, result=2, reason=14),
        replace(status.runtime, generation=status.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    with pytest.raises(UploadRejected, match="rejected RUN with reason 14"):
        lifecycle.attach_execution(run_request, rejected)
    assert lifecycle.state == LiveSessionState.ACTIVE
    release = lifecycle.release(rejected)
    assert release.request_id == run_request.request_id + 1
    assert release.commit_token == run_request.commit_token + 1


def test_lifecycle_fails_closed_when_adopted_run_skips_request_sequence():
    now = [INITIAL_TIME]
    queued = []
    lifecycle = LiveSessionLifecycle(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    status = _status(now[0])
    hello = lifecycle.acquire(status, session_id=SESSION_ID)
    assert lifecycle.request_published(hello)
    now[0] += 0.1
    status = _hello_status(status, now[0], hello)
    assert lifecycle.status_received(status)
    run_request = ControlRequest(
        Operation.RUN,
        request_id=hello.request_id + 2,
        session_id=SESSION_ID,
        boot_id=123,
        run_id=7,
        program_revision=status.control.active_revision,
        image_crc32=status.control.active_crc32,
        commit_token=2,
    )
    queued.append(run_request)

    with pytest.raises(UploadRejected, match="does not continue this session"):
        lifecycle.attach_execution(run_request, status)
    assert lifecycle.state == LiveSessionState.FAILED
    assert [request.operation for request in queued] == [Operation.HELLO, Operation.RUN]


def test_lifecycle_start_run_queues_exact_active_image_and_tracks_terminal(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, status, compiled = _ready_session_for_run(now, queued, bound_document)

    request = lifecycle.start_run(bound_document, status, run_id=0x10203040)
    assert request.operation == Operation.RUN
    assert request.session_id == SESSION_ID
    assert request.boot_id == status.control.boot_id
    assert request.request_id == status.control.latest_nonheartbeat_request_id + 1
    assert request.run_id == 0x10203040
    assert request.program_revision == compiled.revision
    assert request.image_crc32 == compiled.image_crc32
    assert queued[-1] == request
    assert lifecycle.state == LiveSessionState.WAITING_FOR_RUN_PUBLISH
    assert lifecycle.request_published(request)

    now[0] += 0.1
    accepted = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=request.request_id,
            result=1,
            lease_remaining_ms=700,
            command_owner=2,
        ),
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            run_id=request.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(accepted)
    assert lifecycle.state == LiveSessionState.EXECUTING
    heartbeat = lifecycle.pending_request
    assert heartbeat is not None
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == request.request_id + 1
    assert heartbeat.commit_token == request.commit_token + 1
    assert queued[-1] == heartbeat
    assert lifecycle.request_published(heartbeat)

    now[0] += 0.1
    renewed = LiveStatus(
        replace(
            accepted.control,
            snapshot_generation=accepted.control.snapshot_generation + 2,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(accepted.runtime, generation=accepted.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(renewed)
    assert lifecycle.state == LiveSessionState.EXECUTING
    assert lifecycle.pending_request is None

    now[0] += 0.1
    done = LiveStatus(
        replace(
            renewed.control,
            snapshot_generation=renewed.control.snapshot_generation + 2,
            command_owner=0,
        ),
        replace(
            renewed.runtime,
            generation=renewed.runtime.generation + 2,
            program_state=ProgramState.DONE,
            command_owner=0,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(done)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert lifecycle.terminal_program_state == ProgramState.DONE
    release = lifecycle.release(done)
    assert release.request_id == request.request_id + 2
    assert release.commit_token == request.commit_token + 2


def test_lifecycle_pending_run_with_missing_binding_requires_stop_not_heartbeat(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, ready, _ = _ready_session_for_run(now, queued, bound_document)
    run = lifecycle.start_run(bound_document, ready, run_id=0x10203041)
    assert lifecycle.request_published(run)

    now[0] += 0.1
    unbound_running = LiveStatus(
        replace(
            ready.control,
            snapshot_generation=ready.control.snapshot_generation + 2,
            completed_request_id=run.request_id,
            result=1,
            lease_remaining_ms=700,
            command_owner=2,
        ),
        replace(
            ready.runtime,
            generation=ready.runtime.generation + 2,
            run_id=run.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
            flags=ready.runtime.flags & ~RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(unbound_running)
    assert lifecycle.state == LiveSessionState.EXECUTING
    assert lifecycle.execution_lease is not None
    assert lifecycle.execution_lease.state.value == "stop_required"
    assert lifecycle.terminal_program_state is None
    assert lifecycle.pending_request is None
    assert [request.operation for request in queued] == [Operation.HELLO, Operation.RUN]

    stop = lifecycle.request_stop(unbound_running)
    assert stop.operation == Operation.STOP
    assert lifecycle.request_published(stop)
    now[0] += 0.1
    stopping = LiveStatus(
        replace(
            unbound_running.control,
            snapshot_generation=unbound_running.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
            lease_remaining_ms=900,
        ),
        replace(
            unbound_running.runtime,
            generation=unbound_running.runtime.generation + 2,
            program_state=ProgramState.STOPPING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(stopping)
    assert lifecycle.terminal_program_state is None
    assert lifecycle.state == LiveSessionState.EXECUTING

    now[0] += 0.1
    aborted = LiveStatus(
        replace(
            stopping.control,
            snapshot_generation=stopping.control.snapshot_generation + 2,
            result=1,
            command_owner=0,
        ),
        replace(
            stopping.runtime,
            generation=stopping.runtime.generation + 2,
            program_state=ProgramState.ABORTED,
            command_owner=0,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(aborted)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert lifecycle.terminal_program_state == ProgramState.ABORTED
    assert [request.operation for request in queued] == [
        Operation.HELLO, Operation.RUN, Operation.STOP,
    ]


@pytest.mark.parametrize(
    "blocked_field",
    ["capabilities", "active_crc32", "program_state", "program_binding"],
)
def test_lifecycle_start_run_precheck_blocks_before_queue(bound_document, blocked_field):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, status, compiled = _ready_session_for_run(now, queued, bound_document)
    control = status.control
    runtime = status.runtime
    if blocked_field == "capabilities":
        control = replace(control, capabilities=1)
    elif blocked_field == "active_crc32":
        different_crc = compiled.image_crc32 ^ 1
        control = replace(control, active_crc32=different_crc)
        runtime = replace(runtime, image_crc32=different_crc)
    elif blocked_field == "program_state":
        runtime = replace(runtime, program_state=ProgramState.ABORTED)
    else:
        runtime = replace(
            runtime,
            flags=runtime.flags & ~RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        )
    now[0] += 0.05
    blocked = LiveStatus(
        replace(control, snapshot_generation=control.snapshot_generation + 2),
        replace(runtime, generation=runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )

    with pytest.raises(UploadRejected):
        lifecycle.start_run(bound_document, blocked, run_id=77)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert [request.operation for request in queued] == [Operation.HELLO]


def test_lifecycle_start_run_waits_for_runtime_window_after_control_acceptance(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, status, _ = _ready_session_for_run(now, queued, bound_document)
    request = lifecycle.start_run(bound_document, status, run_id=78)
    assert lifecycle.request_published(request)

    now[0] += 0.1
    control_only = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=request.request_id,
            result=1,
            lease_remaining_ms=900,
        ),
        status.runtime,
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert not lifecycle.status_received(control_only)
    assert lifecycle.state == LiveSessionState.WAITING_FOR_RUN_ACK

    now[0] += 0.1
    runtime_only = LiveStatus(
        control_only.control,
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            run_id=request.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.12,
    )
    assert not lifecycle.status_received(runtime_only)
    assert lifecycle.state == LiveSessionState.WAITING_FOR_RUN_ACK

    now[0] += 0.1
    owner_confirmed = LiveStatus(
        replace(
            control_only.control,
            snapshot_generation=control_only.control.snapshot_generation + 2,
            command_owner=2,
        ),
        runtime_only.runtime,
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.12,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(owner_confirmed)
    assert lifecycle.state == LiveSessionState.EXECUTING


def test_lifecycle_start_run_consumes_correlated_rejection_and_preserves_sequence(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, status, _ = _ready_session_for_run(now, queued, bound_document)
    request = lifecycle.start_run(bound_document, status, run_id=79)
    assert lifecycle.request_published(request)
    now[0] += 0.1
    rejected = LiveStatus(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=request.request_id,
            result=2,
            reason=14,
        ),
        replace(status.runtime, generation=status.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(rejected)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert lifecycle.last_run_rejection_reason == 14
    release = lifecycle.release(rejected)
    assert release.request_id == request.request_id + 1
    assert release.commit_token == request.commit_token + 1


def test_lifecycle_start_run_timeout_after_publish_never_replays(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, status, _ = _ready_session_for_run(now, queued, bound_document)
    request = lifecycle.start_run(bound_document, status, run_id=80)
    assert lifecycle.request_published(request)
    now[0] += 5.1

    assert lifecycle.tick(now_monotonic_s=now[0])
    assert lifecycle.state == LiveSessionState.FAILED
    assert "uncertain" in lifecycle.error
    assert [item.operation for item in queued] == [Operation.HELLO, Operation.RUN]


def test_lifecycle_stop_requires_stopping_aborted_and_keeps_heartbeat_sequence(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, ready, _ = _ready_session_for_run(now, queued, bound_document)
    run = lifecycle.start_run(bound_document, ready, run_id=81)
    assert lifecycle.request_published(run)

    now[0] += 0.1
    running = LiveStatus(
        replace(
            ready.control,
            snapshot_generation=ready.control.snapshot_generation + 2,
            completed_request_id=run.request_id,
            result=1,
            lease_remaining_ms=1000,
            command_owner=2,
        ),
        replace(
            ready.runtime,
            generation=ready.runtime.generation + 2,
            run_id=run.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(running)
    stop = lifecycle.request_stop(running)
    assert stop.operation == Operation.STOP
    assert stop.run_id == run.run_id
    assert stop.request_id == run.request_id + 1
    assert stop.commit_token == run.commit_token + 1
    assert lifecycle.request_published(stop)

    now[0] += 0.1
    stopping = LiveStatus(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
            lease_remaining_ms=700,
        ),
        replace(
            running.runtime,
            generation=running.runtime.generation + 2,
            program_state=ProgramState.STOPPING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(stopping)
    assert lifecycle.state == LiveSessionState.EXECUTING
    heartbeat = lifecycle.pending_request
    assert heartbeat is not None and heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == stop.request_id + 1
    assert heartbeat.commit_token == stop.commit_token + 1
    assert lifecycle.request_published(heartbeat)

    now[0] += 0.1
    heartbeat_in_progress = LiveStatus(
        replace(
            stopping.control,
            snapshot_generation=stopping.control.snapshot_generation + 2,
            lease_remaining_ms=600,
        ),
        replace(stopping.runtime, generation=stopping.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert not lifecycle.status_received(heartbeat_in_progress)
    assert lifecycle.state == LiveSessionState.EXECUTING

    now[0] += 0.1
    stop_renewed = LiveStatus(
        replace(
            heartbeat_in_progress.control,
            snapshot_generation=heartbeat_in_progress.control.snapshot_generation + 2,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(heartbeat_in_progress.runtime,
                generation=heartbeat_in_progress.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(stop_renewed)
    assert lifecycle.state == LiveSessionState.EXECUTING
    assert lifecycle.pending_request is None

    now[0] += 0.1
    aborted = LiveStatus(
        replace(
            stop_renewed.control,
            snapshot_generation=stop_renewed.control.snapshot_generation + 2,
            result=1,
            command_owner=0,
        ),
        replace(
            stop_renewed.runtime,
            generation=stop_renewed.runtime.generation + 2,
            program_state=ProgramState.ABORTED,
            command_owner=0,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(aborted)
    assert lifecycle.state == LiveSessionState.ACTIVE
    assert lifecycle.terminal_program_state == ProgramState.ABORTED
    release = lifecycle.release(aborted)
    assert release.request_id == heartbeat.request_id + 1
    assert release.commit_token == heartbeat.commit_token + 1


def test_lifecycle_stop_fails_if_aborted_is_seen_without_stopping(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, ready, _ = _ready_session_for_run(now, queued, bound_document)
    run = lifecycle.start_run(bound_document, ready, run_id=82)
    assert lifecycle.request_published(run)
    now[0] += 0.1
    running = LiveStatus(
        replace(
            ready.control,
            snapshot_generation=ready.control.snapshot_generation + 2,
            completed_request_id=run.request_id,
            result=1,
            lease_remaining_ms=1000,
            command_owner=2,
        ),
        replace(
            ready.runtime,
            generation=ready.runtime.generation + 2,
            run_id=run.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(running)
    stop = lifecycle.request_stop(running)
    assert lifecycle.request_published(stop)
    now[0] += 0.1
    aborted_without_stopping = LiveStatus(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
        ),
        replace(
            running.runtime,
            generation=running.runtime.generation + 2,
            program_state=ProgramState.ABORTED,
            command_owner=0,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert not lifecycle.status_received(aborted_without_stopping)
    assert lifecycle.state == LiveSessionState.FAILED
    assert "without an observed STOPPING" in lifecycle.error
    assert [item.operation for item in queued].count(Operation.STOP) == 1


def test_lifecycle_pause_resume_preserves_one_run_and_request_token_sequence(bound_document):
    now = [INITIAL_TIME]
    queued = []
    lifecycle, ready, _ = _ready_session_for_run(now, queued, bound_document)
    run = lifecycle.start_run(bound_document, ready, run_id=83)
    assert lifecycle.request_published(run)

    now[0] += 0.1
    running = LiveStatus(
        replace(
            ready.control,
            snapshot_generation=ready.control.snapshot_generation + 2,
            completed_request_id=run.request_id,
            result=1,
            lease_remaining_ms=1000,
            command_owner=2,
        ),
        replace(
            ready.runtime,
            generation=ready.runtime.generation + 2,
            run_id=run.run_id,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(running)
    pause = lifecycle.request_pause(running)
    assert pause.operation == Operation.PAUSE and pause.run_id == run.run_id
    assert pause.request_id == run.request_id + 1
    assert lifecycle.request_published(pause)

    now[0] += 0.1
    pausing = LiveStatus(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            completed_request_id=pause.request_id,
            result=3,
            lease_remaining_ms=700,
        ),
        replace(
            running.runtime,
            generation=running.runtime.generation + 2,
            program_state=ProgramState.PAUSING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(pausing)
    heartbeat = lifecycle.pending_request
    assert heartbeat is not None and heartbeat.operation == Operation.HEARTBEAT
    assert lifecycle.request_published(heartbeat)

    now[0] += 0.1
    paused_pending = LiveStatus(
        replace(
            pausing.control,
            snapshot_generation=pausing.control.snapshot_generation + 2,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(
            pausing.runtime,
            generation=pausing.runtime.generation + 2,
            program_state=ProgramState.PAUSED,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(paused_pending)
    assert lifecycle.state == LiveSessionState.EXECUTING

    now[0] += 0.1
    paused = LiveStatus(
        replace(
            paused_pending.control,
            snapshot_generation=paused_pending.control.snapshot_generation + 2,
            result=1,
        ),
        replace(paused_pending.runtime, generation=paused_pending.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(paused)
    resume = lifecycle.request_resume(paused)
    assert resume.operation == Operation.RESUME and resume.run_id == run.run_id
    assert resume.request_id == heartbeat.request_id + 1
    assert resume.commit_token == heartbeat.commit_token + 1
    assert lifecycle.request_published(resume)

    now[0] += 0.1
    resumed = LiveStatus(
        replace(
            paused.control,
            snapshot_generation=paused.control.snapshot_generation + 2,
            completed_request_id=resume.request_id,
            result=1,
            command_owner=2,
        ),
        replace(
            paused.runtime,
            generation=paused.runtime.generation + 2,
            program_state=ProgramState.RUNNING,
            command_owner=2,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(resumed)
    assert lifecycle.state == LiveSessionState.EXECUTING

    now[0] += 0.1
    done = LiveStatus(
        replace(
            resumed.control,
            snapshot_generation=resumed.control.snapshot_generation + 2,
            command_owner=0,
        ),
        replace(
            resumed.runtime,
            generation=resumed.runtime.generation + 2,
            program_state=ProgramState.DONE,
            command_owner=0,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
        control_generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert lifecycle.status_received(done)
    assert lifecycle.state == LiveSessionState.ACTIVE
    release = lifecycle.release(done)
    assert release.request_id == resume.request_id + 1
    assert release.commit_token == resume.commit_token + 1
    assert [item.operation for item in queued] == [
        Operation.HELLO,
        Operation.RUN,
        Operation.PAUSE,
        Operation.HEARTBEAT,
        Operation.RESUME,
        Operation.RELEASE_SESSION,
    ]

