from __future__ import annotations

from dataclasses import replace

import pytest

from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import ControlResult, Operation, ProgramState, RuntimeSnapshot
from scara_studio.session import SessionAcquirer, SessionAcquisitionState
from scara_studio.upload import UploadRejected


NOW = 90.0


def _inactive_status(now=NOW):
    control = ControlResult(
        capabilities=0x003F,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=123,
        session_id=0,
        completed_request_id=8,
        result=1,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=4,
        active_crc32=0xAABBCCDD,
        calibration_fingerprint=0x11223344,
        tool_fingerprint=0x55667788,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=2,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=123,
        session_id=0,
        run_id=0,
        program_revision=4,
        image_crc32=0xAABBCCDD,
        program_state=int(ProgramState.READY),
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
        calibration_fingerprint=0x11223344,
        tool_fingerprint=0x55667788,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0,
        uptime_ms=1000,
    )
    return LiveStatus(control, runtime, now - 0.02, generation_changed_monotonic_s=now - 0.02)


def _next_status(status, *, now, control_changes=None, runtime_changes=None):
    control = replace(
        status.control,
        snapshot_generation=status.control.snapshot_generation + 2,
        **(control_changes or {}),
    )
    runtime = replace(
        status.runtime,
        generation=status.runtime.generation + 2,
        **(runtime_changes or {}),
    )
    return LiveStatus(control, runtime, now - 0.02, generation_changed_monotonic_s=now - 0.02)


def test_session_acquirer_queues_hello_and_requires_fresh_exact_acceptance():
    now = [NOW]
    queued = []

    def queue(request):
        queued.append(request)
        return True

    acquirer = SessionAcquirer(queue, clock=lambda: now[0])
    initial = _inactive_status()
    request = acquirer.start(initial, session_id=0x12345678)
    assert request.operation == Operation.HELLO
    assert request.boot_id == 0
    assert request.session_id == 0x12345678
    assert request.request_id == initial.control.latest_nonheartbeat_request_id + 1
    assert acquirer.state == SessionAcquisitionState.WAITING_FOR_PUBLISH

    assert acquirer.request_published(request)
    assert acquirer.status_received(initial) is None  # Same generation is not an ACK.
    assert acquirer.state == SessionAcquisitionState.WAITING_FOR_ACK

    now[0] += 0.1
    accepted = _next_status(
        initial,
        now=now[0],
        control_changes={
            "session_id": request.session_id,
            "completed_request_id": request.request_id,
            "result": 1,
            "lease_remaining_ms": 1000,
        },
        runtime_changes={"session_id": request.session_id},
    )
    session = acquirer.status_received(accepted)
    assert session is not None
    assert session.boot_id == initial.control.boot_id
    assert session.session_id == request.session_id
    assert session.last_nonheartbeat_request_id == request.request_id
    assert acquirer.state == SessionAcquisitionState.ACTIVE
    assert queued == [request]


def test_session_acquirer_refuses_existing_session_or_busy_plc_without_write():
    queued = []
    acquirer = SessionAcquirer(
        lambda request: queued.append(request) or True,
        clock=lambda: NOW,
    )
    active = _next_status(
        _inactive_status(),
        now=NOW,
        control_changes={"session_id": 7, "lease_remaining_ms": 900},
        runtime_changes={"session_id": 7},
    )
    with pytest.raises(UploadRejected, match="active control session"):
        acquirer.start(active, session_id=88)
    assert queued == []

    busy = _next_status(
        _inactive_status(),
        now=NOW,
        runtime_changes={"program_state": int(ProgramState.RUNNING)},
    )
    with pytest.raises(UploadRejected, match="not idle"):
        acquirer.start(busy, session_id=89)
    assert queued == []


def test_session_acquirer_fails_on_rejection_and_never_retries_timeout():
    now = [NOW]
    queued = []
    acquirer = SessionAcquirer(
        lambda request: queued.append(request) or True,
        clock=lambda: now[0],
    )
    initial = _inactive_status()
    request = acquirer.start(initial, session_id=90)
    assert acquirer.request_published(request)
    now[0] += 0.1
    rejected = _next_status(
        initial,
        now=now[0],
        control_changes={
            "completed_request_id": request.request_id,
            "result": 2,
            "reason": 5,
        },
    )
    assert acquirer.status_received(rejected) is None
    assert acquirer.state == SessionAcquisitionState.FAILED
    assert "rejected" in acquirer.error
    assert queued == [request]

    second_queue = []
    second = SessionAcquirer(
        lambda item: second_queue.append(item) or True,
        clock=lambda: now[0],
    )
    hello = second.start(initial, session_id=91)
    assert second.request_published(hello)
    assert second.tick(now_monotonic_s=now[0] + 5.0)
    assert second.state == SessionAcquisitionState.FAILED
    assert "ownership is uncertain" in second.error
    assert second_queue == [hello]

    third_queue = []
    third = SessionAcquirer(
        lambda item: third_queue.append(item) or True,
        clock=lambda: now[0],
    )
    published_hello = third.start(initial, session_id=92)
    assert third.request_published(published_hello)
    assert third.request_rejected(published_hello, "connection lost after FC16")
    assert third.state == SessionAcquisitionState.FAILED
    assert "outcome is uncertain" in third.error
    assert third_queue == [published_hello]


def test_session_acquirer_blocks_stale_or_unsequenced_snapshot():
    queued = []
    acquirer = SessionAcquirer(
        lambda request: queued.append(request) or True,
        clock=lambda: NOW,
    )
    stale = replace(_inactive_status(), received_monotonic_s=NOW - 2.0)
    with pytest.raises(UploadRejected, match="stale"):
        acquirer.start(stale, session_id=92)
    unsequenced = _inactive_status()
    unsequenced = replace(
        unsequenced,
        control=replace(unsequenced.control, snapshot_generation=None),
    )
    with pytest.raises(UploadRejected, match="incoherent"):
        acquirer.start(unsequenced, session_id=93)
    assert queued == []
