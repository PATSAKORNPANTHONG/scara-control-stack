from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import ControlResult, Operation, ProgramState, RuntimeSnapshot
from scara_studio.upload import UploadRejected
from scara_studio.upload_coordinator import CorrelatedUploadCoordinator, UploadCoordinatorState


CALIBRATION = 0x11223344
TOOL = 0x55667788
INITIAL_TIME = 50.0


@pytest.fixture
def bound_document():
    path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["simulation_only"] = False
    document["machine_binding"] = {
        "machine_id": "test_scara",
        "calibration_fingerprint": f"{CALIBRATION:08X}",
        "tool_fingerprint": f"{TOOL:08X}",
        "verified_at": "2026-10-08T00:00:00Z",
    }
    return document


def _initial_status(now=INITIAL_TIME):
    control = ControlResult(
        capabilities=0x003F,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=11,
        session_id=22,
        completed_request_id=0,
        result=1,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=CALIBRATION,
        tool_fingerprint=TOOL,
        command_owner=0,
        lease_remaining_ms=1000,
        heartbeat_token=10,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=11,
        session_id=22,
        run_id=0,
        program_revision=0,
        image_crc32=0,
        program_state=int(ProgramState.READY),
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
        calibration_fingerprint=CALIBRATION,
        tool_fingerprint=TOOL,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0,
        uptime_ms=100,
    )
    return LiveStatus(control, runtime, now - 0.02, generation_changed_monotonic_s=now - 0.02)


def _advanced_status(status, request, now, generation, *, accepted=True, **changes):
    control_changes = {
        "snapshot_generation": generation,
        "completed_request_id": request.request_id,
        "result": 1 if accepted else 2,
        "reason": 0 if accepted else 5,
    }
    runtime_changes = {"generation": generation}
    control_changes.update(changes.pop("control", {}))
    runtime_changes.update(changes.pop("runtime", {}))
    if changes:
        raise TypeError(f"Unexpected status changes: {tuple(changes)}")
    control = replace(status.control, **control_changes)
    runtime = replace(status.runtime, **runtime_changes)
    return LiveStatus(control, runtime, now - 0.02, generation_changed_monotonic_s=now - 0.02)


def _ack_for(status, request, document, now, generation):
    total_words = request.total_image_words
    if request.operation == Operation.BEGIN_UPLOAD:
        control = {
            "upload_state": 1,
            "staging_upload_id": request.upload_id,
            "next_chunk_index": 0,
            "received_words": 0,
        }
        runtime = {}
    elif request.operation == Operation.UPLOAD_CHUNK:
        received = min((request.chunk_index + 1) * 120, total_words)
        control = {
            "upload_state": 1,
            "staging_upload_id": request.upload_id,
            "next_chunk_index": request.chunk_index + 1,
            "received_words": received,
        }
        runtime = {}
    elif request.operation == Operation.COMMIT_UPLOAD:
        from scara_studio.compiler import compile_project

        compiled = compile_project(document)
        control = {
            "upload_state": 2,
            "active_revision": compiled.revision,
            "active_crc32": compiled.image_crc32,
        }
        runtime = {
            "program_revision": compiled.revision,
            "image_crc32": compiled.image_crc32,
        }
    else:
        raise AssertionError(f"Unexpected upload operation: {request.operation}")
    return _advanced_status(
        status,
        request,
        now,
        generation,
        control=control,
        runtime=runtime,
    )


def _new_coordinator(clock, queue):
    def accept(request):
        queue.append(request)
        return True

    return CorrelatedUploadCoordinator(accept, clock=clock)


def test_upload_coordinator_requires_published_request_and_fresh_matching_ack(bound_document):
    now = [INITIAL_TIME]
    queued = []
    status = _initial_status()
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, status, upload_id=77)
    begin = queued[-1]

    assert begin.operation == Operation.BEGIN_UPLOAD
    assert coordinator.state == UploadCoordinatorState.WAITING_FOR_PUBLISH
    assert not coordinator.request_published(replace(begin, request_id=begin.request_id + 1))
    assert coordinator.request_published(begin)

    stale_ack = _advanced_status(
        status, begin, now[0], generation=4, control={"completed_request_id": begin.request_id - 1}
    )
    assert not coordinator.status_received(stale_ack)
    assert len(queued) == 1
    assert coordinator.state == UploadCoordinatorState.WAITING_FOR_ACK

    now[0] += 0.1
    ack = _ack_for(status, begin, bound_document, now[0], generation=6)
    # The upload ACK has its own publication generation; telemetry may still
    # be the same coherent runtime snapshot.
    ack = replace(ack, runtime=replace(ack.runtime, generation=status.runtime.generation))
    assert coordinator.status_received(ack)
    assert queued[-1].operation == Operation.UPLOAD_CHUNK
    assert coordinator.state == UploadCoordinatorState.WAITING_FOR_PUBLISH


def test_upload_coordinator_completes_only_after_correlated_commit_ack(bound_document):
    now = [INITIAL_TIME]
    queued = []
    status = _initial_status()
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, status, upload_id=77)

    acknowledged = 0
    while coordinator.state not in (UploadCoordinatorState.COMPLETE, UploadCoordinatorState.FAILED):
        request = coordinator.pending_request
        assert request is not None
        assert coordinator.request_published(request, now_monotonic_s=now[0])
        now[0] += 0.1
        status = _ack_for(
            status,
            request,
            bound_document,
            now[0],
            generation=status.runtime.generation + 2,
        )
        advanced = coordinator.status_received(status, now_monotonic_s=now[0])
        assert advanced
        acknowledged += 1

    assert coordinator.state == UploadCoordinatorState.COMPLETE
    assert coordinator.error is None
    assert acknowledged == 9  # BEGIN + seven 120-WORD chunks + COMMIT
    assert len(queued) == acknowledged
    assert queued[0].operation == Operation.BEGIN_UPLOAD
    assert queued[-1].operation == Operation.COMMIT_UPLOAD


def test_upload_coordinator_fails_closed_on_stale_status_or_binding_change(bound_document):
    now = [INITIAL_TIME]
    queued = []
    initial = _initial_status()
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, initial, upload_id=77)
    begin = coordinator.pending_request
    assert coordinator.request_published(begin)

    stale = replace(
        initial,
        received_monotonic_s=now[0] - 2.0,
        generation_changed_monotonic_s=now[0] - 2.0,
    )
    assert not coordinator.status_received(stale)
    assert coordinator.state == UploadCoordinatorState.FAILED
    assert "stale" in coordinator.error
    assert len(queued) == 1

    second_queue = []
    second = _new_coordinator(lambda: now[0], second_queue)
    second.start(bound_document, initial, upload_id=78)
    request = second.pending_request
    assert second.request_published(request)
    changed_binding = _advanced_status(
        initial,
        request,
        now[0],
        generation=4,
        runtime={"tool_fingerprint": 0xDEADBEEF},
    )
    assert not second.status_received(changed_binding)
    assert second.state == UploadCoordinatorState.FAILED
    assert "binding changed" in second.error
    assert len(second_queue) == 1


def test_upload_coordinator_times_out_without_retry_or_replay(bound_document):
    now = [INITIAL_TIME]
    queued = []
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, _initial_status(), upload_id=77)
    request = coordinator.pending_request
    assert coordinator.request_published(request)

    assert not coordinator.tick(now_monotonic_s=now[0] + 4.9)
    assert coordinator.tick(now_monotonic_s=now[0] + 5.0)
    assert coordinator.state == UploadCoordinatorState.FAILED
    assert "no retry" in coordinator.error
    assert queued == [request]


def test_upload_coordinator_treats_post_publish_transport_failure_as_uncertain(bound_document):
    now = [INITIAL_TIME]
    queued = []
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, _initial_status(), upload_id=77)
    request = coordinator.pending_request
    assert coordinator.request_published(request)

    assert coordinator.request_rejected(request, "connection lost after FC16")
    assert coordinator.state == UploadCoordinatorState.FAILED
    assert "outcome is uncertain" in coordinator.error
    assert "no retry" in coordinator.error
    assert queued == [request]


def test_upload_coordinator_renews_lease_between_acknowledged_mailbox_requests(bound_document):
    now = [INITIAL_TIME]
    queued = []
    status = _initial_status()
    coordinator = _new_coordinator(lambda: now[0], queued)
    coordinator.start(bound_document, status, upload_id=77)

    begin = coordinator.pending_request
    assert begin.operation == Operation.BEGIN_UPLOAD
    assert coordinator.request_published(begin)
    now[0] += 0.1
    begin_ack = _ack_for(status, begin, bound_document, now[0], generation=4)
    begin_ack = replace(
        begin_ack,
        control=replace(begin_ack.control, lease_remaining_ms=300),
        runtime=replace(begin_ack.runtime, generation=status.runtime.generation),
    )
    assert coordinator.status_received(begin_ack)

    heartbeat = coordinator.pending_request
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == begin.request_id + 1
    assert heartbeat.commit_token == begin.commit_token + 1
    assert coordinator.request_published(heartbeat)

    now[0] += 0.1
    heartbeat_status = _advanced_status(
        begin_ack, heartbeat, now[0], generation=6
    )
    heartbeat_status = replace(
        heartbeat_status,
        control=replace(
            heartbeat_status.control,
            completed_request_id=begin.request_id,
            result=1,
            reason=0,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        runtime=replace(heartbeat_status.runtime, generation=status.runtime.generation),
    )
    assert coordinator.status_received(heartbeat_status)

    chunk = coordinator.pending_request
    assert chunk.operation == Operation.UPLOAD_CHUNK
    assert chunk.request_id == heartbeat.request_id + 1
    assert [request.operation for request in queued] == [
        Operation.BEGIN_UPLOAD,
        Operation.HEARTBEAT,
        Operation.UPLOAD_CHUNK,
    ]


def test_unbound_draft_never_reaches_worker_queue(bound_document):
    now = [INITIAL_TIME]
    queued = []
    coordinator = _new_coordinator(lambda: now[0], queued)
    unbound = copy.deepcopy(bound_document)
    unbound["machine_binding"] = None

    with pytest.raises(UploadRejected, match="precheck blocked"):
        coordinator.start(unbound, _initial_status(), upload_id=77)
    assert queued == []
    assert coordinator.state == UploadCoordinatorState.IDLE

