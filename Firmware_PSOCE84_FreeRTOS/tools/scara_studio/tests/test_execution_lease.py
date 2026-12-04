from __future__ import annotations

from dataclasses import replace

import pytest

from scara_studio.execution_lease import ExecutionLeaseKeeper, ExecutionLeaseState
from scara_studio.protocol import (
    RUNTIME_FLAG_PROGRAM_BINDING_VALID,
    Operation,
    ProgramState,
)
from scara_studio.upload import UploadRejected

from test_live_session import INITIAL_TIME, SESSION_ID, _status


RUN_ID = 0x10203040
RUN_REQUEST_ID = 12
LAST_TOKEN = 5


def _running_status(now: float, *, lease=900, generation=20, program_state=ProgramState.RUNNING):
    base = _status(
        now,
        session_id=SESSION_ID,
        lease=lease,
        request_id=RUN_REQUEST_ID,
        generation=generation,
        runtime_generation=generation,
        result=1,
        upload_state=2,
        program_state=program_state,
    )
    return type(base)(
        replace(base.control, command_owner=2),
        replace(
            base.runtime,
            run_id=RUN_ID,
            command_owner=2,
            flags=base.runtime.flags | RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        ),
        now - 0.02,
        generation_changed_monotonic_s=now - 0.02,
    )


def _keeper(queue, clock):
    return ExecutionLeaseKeeper(
        queue,
        session_id=SESSION_ID,
        boot_id=123,
        run_id=RUN_ID,
        latest_nonheartbeat_request_id=RUN_REQUEST_ID,
        last_request_id=RUN_REQUEST_ID,
        last_commit_token=LAST_TOKEN,
        clock=clock,
    )


def test_execution_keeper_renews_same_run_without_publishing_commands():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    status = _running_status(now[0])

    keeper.start(status)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert queued == []

    now[0] += 0.1
    status = _running_status(
        now[0], lease=700, generation=status.control.snapshot_generation + 2
    )
    assert keeper.status_received(status)
    heartbeat = keeper.pending_request
    assert heartbeat is not None
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == RUN_REQUEST_ID + 1
    assert heartbeat.commit_token == LAST_TOKEN + 1
    assert heartbeat.run_id == 0
    assert len(queued) == 1
    assert keeper.request_published(heartbeat)

    now[0] += 0.1
    renewed = type(status)(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            heartbeat_token=heartbeat.commit_token,
            lease_remaining_ms=1000,
        ),
        replace(status.runtime, generation=status.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(renewed)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper.last_request_id == heartbeat.request_id
    assert keeper.last_commit_token == heartbeat.commit_token
    assert keeper.pending_request is None
    assert [request.operation for request in queued] == [Operation.HEARTBEAT]

    now[0] += 0.1
    terminal = type(renewed)(
        replace(renewed.control, snapshot_generation=renewed.control.snapshot_generation + 2,
                command_owner=0),
        replace(renewed.runtime, generation=renewed.runtime.generation + 2,
                program_state=ProgramState.DONE, command_owner=0),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(terminal)
    assert keeper.state == ExecutionLeaseState.COMPLETE
    assert [request.operation for request in queued] == [Operation.HEARTBEAT]


def test_execution_keeper_renews_paused_run_but_rejects_run_identity_drift():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    keeper.start(_running_status(now[0], program_state=ProgramState.PAUSED))

    now[0] += 0.1
    changed_run = _running_status(now[0], generation=22, program_state=ProgramState.PAUSED)
    changed_run = type(changed_run)(
        changed_run.control,
        replace(changed_run.runtime, run_id=RUN_ID + 1),
        changed_run.received_monotonic_s,
        changed_run.generation_changed_monotonic_s,
    )
    assert not keeper.status_received(changed_run)
    assert keeper.state == ExecutionLeaseState.FAILED
    assert "run identity changed" in keeper.error
    assert queued == []


def test_execution_keeper_requires_a_coherent_active_run_before_start():
    now = [INITIAL_TIME]
    status = _running_status(now[0])
    keeper = _keeper(lambda request: True, lambda: now[0])
    bad = type(status)(
        replace(status.control, capabilities=0),
        status.runtime,
        status.received_monotonic_s,
        status.generation_changed_monotonic_s,
    )
    with pytest.raises(UploadRejected, match="sequencer capability"):
        keeper.start(bad)
    assert keeper.state == ExecutionLeaseState.IDLE


def test_execution_keeper_stops_progression_on_binding_loss_and_keeps_correlated_stop():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    running = _running_status(now[0])
    keeper.start(running)

    now[0] += 0.1
    unbound = type(running)(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
        ),
        replace(
            running.runtime,
            generation=running.runtime.generation + 2,
            flags=running.runtime.flags & ~RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(unbound)
    assert keeper.state == ExecutionLeaseState.STOP_REQUIRED
    assert keeper.terminal_program_state is None
    assert queued == []
    with pytest.raises(RuntimeError, match="requires a correlated active run"):
        keeper.request_pause(unbound)

    stop = keeper.request_stop(unbound)
    assert stop.operation == Operation.STOP
    assert stop.request_id == RUN_REQUEST_ID + 1
    assert stop.commit_token == LAST_TOKEN + 1
    assert keeper.request_published(stop)

    now[0] += 0.1
    stopping = type(unbound)(
        replace(
            unbound.control,
            snapshot_generation=unbound.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
        ),
        replace(
            unbound.runtime,
            generation=unbound.runtime.generation + 2,
            program_state=ProgramState.STOPPING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(stopping)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper.terminal_program_state is None

    now[0] += 0.1
    aborted = type(stopping)(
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
    )
    assert keeper.status_received(aborted)
    assert keeper.state == ExecutionLeaseState.COMPLETE
    assert keeper.terminal_program_state == ProgramState.ABORTED
    assert queued == [stop]


def test_execution_keeper_can_adopt_unbound_active_run_only_into_stop_required():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    unbound = _running_status(now[0], lease=300)
    unbound = type(unbound)(
        unbound.control,
        replace(
            unbound.runtime,
            flags=unbound.runtime.flags & ~RUNTIME_FLAG_PROGRAM_BINDING_VALID,
        ),
        unbound.received_monotonic_s,
        generation_changed_monotonic_s=unbound.generation_changed_monotonic_s,
    )

    with pytest.raises(UploadRejected, match="program binding is invalid"):
        keeper.start(unbound)
    assert keeper.state == ExecutionLeaseState.IDLE

    keeper.start(unbound, allow_missing_binding=True)

    assert keeper.state == ExecutionLeaseState.STOP_REQUIRED
    assert keeper.error is not None and "correlated STOP is required" in keeper.error
    assert queued == []


def test_execution_keeper_does_not_retry_uncertain_published_heartbeat():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    status = _running_status(now[0], lease=700)
    keeper.start(status)
    heartbeat = keeper.pending_request
    assert heartbeat is not None
    assert keeper.request_published(heartbeat)

    assert keeper.request_rejected(heartbeat, "connection lost after FC16")
    assert keeper.state == ExecutionLeaseState.FAILED
    assert "outcome is uncertain" in keeper.error
    assert queued == [heartbeat]


def test_execution_keeper_never_claims_terminal_success_for_faulted_run():
    now = [INITIAL_TIME]
    keeper = _keeper(lambda request: True, lambda: now[0])
    status = _running_status(now[0])
    keeper.start(status)
    now[0] += 0.1
    fault = type(status)(
        replace(status.control, snapshot_generation=status.control.snapshot_generation + 2,
                command_owner=0),
        replace(status.runtime, generation=status.runtime.generation + 2,
                program_state=ProgramState.FAULT, error=14, command_owner=0),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(fault)
    assert keeper.state == ExecutionLeaseState.COMPLETE
    assert keeper.terminal_program_state == ProgramState.FAULT


def test_execution_keeper_does_not_replay_uncertain_stop_publication():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    status = _running_status(now[0])
    keeper.start(status)
    stop = keeper.request_stop(status)
    assert stop.operation == Operation.STOP
    assert stop.run_id == RUN_ID
    assert keeper.request_published(stop)

    assert keeper.request_rejected(stop, "connection lost after FC16")
    assert keeper.state == ExecutionLeaseState.FAILED
    assert "STOP request" in keeper.error
    assert "uncertain" in keeper.error
    assert queued == [stop]


def test_execution_keeper_bounds_plc_stop_monitor_wait():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    status = _running_status(now[0])
    keeper.start(status)
    stop = keeper.request_stop(status)
    assert keeper.request_published(stop)

    now[0] += 0.1
    stopping = type(status)(
        replace(
            status.control,
            snapshot_generation=status.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
        ),
        replace(
            status.runtime,
            generation=status.runtime.generation + 2,
            program_state=ProgramState.STOPPING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(stopping)
    assert keeper.state == ExecutionLeaseState.EXECUTING

    now[0] += 9.1
    assert keeper.tick(now_monotonic_s=now[0])
    assert keeper.state == ExecutionLeaseState.FAILED
    assert "STOP monitor" in keeper.error
    assert queued == [stop]


def test_execution_keeper_pause_and_resume_are_correlated_to_runtime_transitions():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    running = _running_status(now[0])
    keeper.start(running)

    pause = keeper.request_pause(running)
    assert pause.operation == Operation.PAUSE
    assert pause.run_id == RUN_ID
    assert pause.request_id == RUN_REQUEST_ID + 1
    assert pause.commit_token == LAST_TOKEN + 1
    assert keeper.request_published(pause)

    now[0] += 0.1
    pausing = type(running)(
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
    )
    assert keeper.status_received(pausing)
    assert keeper.state == ExecutionLeaseState.WAITING_FOR_PUBLISH
    heartbeat = keeper.pending_request
    assert heartbeat is not None and heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == pause.request_id + 1
    assert heartbeat.commit_token == pause.commit_token + 1
    assert keeper.request_published(heartbeat)

    now[0] += 0.1
    paused_pending = type(pausing)(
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
    )
    assert keeper.status_received(paused_pending)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper.pending_request is None
    assert keeper._control_operation == Operation.PAUSE

    now[0] += 0.1
    paused = type(paused_pending)(
        replace(
            paused_pending.control,
            snapshot_generation=paused_pending.control.snapshot_generation + 2,
            result=1,
        ),
        replace(paused_pending.runtime, generation=paused_pending.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(paused)
    assert keeper._control_operation is None
    assert keeper.latest_nonheartbeat_request_id == pause.request_id

    resume = keeper.request_resume(paused)
    assert resume.operation == Operation.RESUME
    assert resume.run_id == RUN_ID
    assert resume.request_id == heartbeat.request_id + 1
    assert resume.commit_token == heartbeat.commit_token + 1
    assert keeper.request_published(resume)
    now[0] += 0.1
    resumed = type(paused)(
        replace(
            paused.control,
            snapshot_generation=paused.control.snapshot_generation + 2,
            completed_request_id=resume.request_id,
            result=1,
        ),
        replace(
            paused.runtime,
            generation=paused.runtime.generation + 2,
            program_state=ProgramState.RUNNING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(resumed)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper._control_operation is None
    assert keeper.latest_nonheartbeat_request_id == resume.request_id
    assert [item.operation for item in queued] == [
        Operation.PAUSE, Operation.HEARTBEAT, Operation.RESUME
    ]


def test_execution_keeper_correlated_pause_rejection_preserves_active_run():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    running = _running_status(now[0])
    keeper.start(running)
    pause = keeper.request_pause(running)
    assert keeper.request_published(pause)

    now[0] += 0.1
    rejected = type(running)(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            completed_request_id=pause.request_id,
            result=2,
            reason=14,
        ),
        replace(running.runtime, generation=running.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(rejected)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper.last_request_id == pause.request_id
    assert keeper.last_commit_token == pause.commit_token
    assert keeper.latest_nonheartbeat_request_id == pause.request_id
    assert keeper.last_control_rejection_reason == 14
    assert keeper._control_operation is None
    assert keeper.pending_request is None

    now[0] += 0.1
    still_running = type(rejected)(
        replace(rejected.control, snapshot_generation=rejected.control.snapshot_generation + 2),
        replace(rejected.runtime, generation=rejected.runtime.generation + 2),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert not keeper.status_received(still_running)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    stop = keeper.request_stop(still_running)
    assert stop.request_id == pause.request_id + 1
    assert stop.commit_token == pause.commit_token + 1
    assert [item.operation for item in queued] == [Operation.PAUSE, Operation.STOP]


def test_execution_keeper_stop_preempts_only_a_plc_accepted_pause():
    now = [INITIAL_TIME]
    queued = []
    keeper = _keeper(lambda request: queued.append(request) or True, lambda: now[0])
    running = _running_status(now[0])
    keeper.start(running)
    pause = keeper.request_pause(running)
    assert keeper.request_published(pause)

    # Do not overtake a published PAUSE while the PLC still reports the old
    # request ID; doing so could create a sequence gap on the target.
    with pytest.raises(UploadRejected, match="Wait for PLC acceptance"):
        keeper.request_stop(running)
    assert keeper.state == ExecutionLeaseState.WAITING_FOR_ACK
    assert queued == [pause]

    now[0] += 0.1
    pausing = type(running)(
        replace(
            running.control,
            snapshot_generation=running.control.snapshot_generation + 2,
            completed_request_id=pause.request_id,
            result=3,
        ),
        replace(
            running.runtime,
            generation=running.runtime.generation + 2,
            program_state=ProgramState.PAUSING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    stop = keeper.request_stop(pausing)
    assert stop.operation == Operation.STOP
    assert stop.request_id == pause.request_id + 1
    assert stop.commit_token == pause.commit_token + 1
    assert keeper.state == ExecutionLeaseState.WAITING_FOR_PUBLISH
    assert keeper.request_published(stop)

    now[0] += 0.1
    stopping = type(pausing)(
        replace(
            pausing.control,
            snapshot_generation=pausing.control.snapshot_generation + 2,
            completed_request_id=stop.request_id,
            result=3,
        ),
        replace(
            pausing.runtime,
            generation=pausing.runtime.generation + 2,
            program_state=ProgramState.STOPPING,
        ),
        now[0] - 0.02,
        generation_changed_monotonic_s=now[0] - 0.02,
    )
    assert keeper.status_received(stopping)
    assert keeper.state == ExecutionLeaseState.EXECUTING
    assert keeper._stop_accepted
    assert [item.operation for item in queued] == [
        Operation.PAUSE, Operation.STOP
    ]
