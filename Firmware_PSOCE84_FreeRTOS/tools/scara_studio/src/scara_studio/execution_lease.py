"""Fail-closed lease renewal and correlated STOP for a PLC-owned program.

The caller must own a correlated session and observe its exact active run.
STOP is accepted only after the PLC confirms the request, the runtime enters
STOPPING, and the PLC reports successful terminal ABORTED state. No retry is
sent after an uncertain publication.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum

from .live_monitor import LiveStatus
from .protocol import (
    CAP_SEQUENCER,
    RUNTIME_FLAG_PROGRAM_BINDING_VALID,
    ControlRequest,
    Operation,
    ProgramState,
)
from .upload import UploadRejected

_ACTIVE_RUN_STATES = {
    ProgramState.RUNNING,
    ProgramState.PAUSING,
    ProgramState.PAUSED,
    ProgramState.STOPPING,
}
_TERMINAL_RUN_STATES = {
    ProgramState.DONE,
    ProgramState.ABORTED,
    ProgramState.FAULT,
}
_STOP_MONITOR_TIMEOUT_S = 9.0  # PLC stop monitor is bounded at 7 seconds.
_RUN_CONTROL_TIMEOUT_S = 3605.0  # One bounded instruction may run for up to 3600 s.


class ExecutionLeaseState(Enum):
    IDLE = "idle"
    EXECUTING = "executing"
    STOP_REQUIRED = "stop_required"
    WAITING_FOR_PUBLISH = "waiting_for_publish"
    WAITING_FOR_ACK = "waiting_for_ack"
    COMPLETE = "complete"
    FAILED = "failed"


class ExecutionLeaseKeeper:
    """Own heartbeat and one correlated STOP during a PLC program run.

    This owner never sends RUN, RESET, or RELEASE. An uncertain HEARTBEAT or
    STOP publication fails closed and is never replayed.
    """

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        session_id: int,
        boot_id: int,
        run_id: int,
        latest_nonheartbeat_request_id: int,
        last_request_id: int,
        last_commit_token: int,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_ms: int = 5000,
        max_status_age_ms: int = 1500,
        heartbeat_margin_ms: int = 800,
    ) -> None:
        if not callable(queue_request):
            raise TypeError("queue_request must be callable")
        for name, value in (
            ("session_id", session_id),
            ("boot_id", boot_id),
            ("run_id", run_id),
            ("latest_nonheartbeat_request_id", latest_nonheartbeat_request_id),
            ("last_request_id", last_request_id),
        ):
            if type(value) is not int or not 0 < value <= 0xFFFF_FFFF:
                raise ValueError(f"{name} must be a nonzero U32")
        if last_request_id < latest_nonheartbeat_request_id:
            raise ValueError("Last request ID cannot precede the active run request")
        if type(last_commit_token) is not int or not 0 <= last_commit_token <= 0xFFFF:
            raise ValueError("Last commit token must be a WORD")
        if not 100 <= request_timeout_ms <= 30000:
            raise ValueError("Request timeout must be 100..30000 ms")
        if not 100 <= max_status_age_ms <= 10000:
            raise ValueError("Maximum status age must be 100..10000 ms")
        if not 100 <= heartbeat_margin_ms <= 900:
            raise ValueError("Heartbeat margin must be 100..900 ms")

        self._queue_request = queue_request
        self._clock = clock
        self.session_id = session_id
        self.boot_id = boot_id
        self.run_id = run_id
        self.latest_nonheartbeat_request_id = latest_nonheartbeat_request_id
        self._last_request_id = last_request_id
        self._last_commit_token = last_commit_token
        self._request_timeout_s = request_timeout_ms / 1000.0
        self._max_status_age_ms = max_status_age_ms
        self._heartbeat_margin_ms = heartbeat_margin_ms
        self._last_control_generation: int | None = None
        self._request: ControlRequest | None = None
        self._published = False
        self._deadline: float | None = None
        self._stop_deadline: float | None = None
        self._stop_request_id: int | None = None
        self._stop_commit_token: int | None = None
        self._stop_accepted = False
        self._stop_accepted_control_generation: int | None = None
        self._stop_saw_stopping = False
        self._stop_stopping_runtime_generation: int | None = None
        self._stop_last_runtime_generation: int | None = None
        self._stop_terminal_seen = False
        self._binding_lost = False
        self._control_operation: Operation | None = None
        self._control_request_id: int | None = None
        self._control_target_state: ProgramState | None = None
        self._control_base_control_generation: int | None = None
        self._control_base_runtime_generation: int | None = None
        self._control_deadline: float | None = None
        self._last_rejected_control_request_id: int | None = None
        self.last_control_rejection_reason: int | None = None
        self.state = ExecutionLeaseState.IDLE
        self.error: str | None = None
        self.terminal_program_state: ProgramState | None = None

    @property
    def pending_request(self) -> ControlRequest | None:
        return self._request

    @property
    def last_request_id(self) -> int:
        return self._last_request_id

    @property
    def last_commit_token(self) -> int:
        return self._last_commit_token

    def request_stop(self, status: LiveStatus) -> ControlRequest:
        """Queue STOP for this exact run; final success still requires PLC proof."""
        preempted_request = None
        if (
            self.state == ExecutionLeaseState.WAITING_FOR_ACK
            and self._published
            and self._request is not None
            and self._request.operation in (Operation.PAUSE, Operation.RESUME)
        ):
            preempted_request = self._request
        elif self.state not in (
            ExecutionLeaseState.EXECUTING,
            ExecutionLeaseState.STOP_REQUIRED,
        ):
            raise RuntimeError("STOP requires an executing run with no prior STOP request")
        if self._stop_request_id is not None:
            raise RuntimeError("STOP was already requested for this run")
        if self._request is not None and preempted_request is None:
            raise UploadRejected("Wait for the in-flight session request before STOP")
        now = self._clock()
        if preempted_request is not None:
            program_state = self._validate_correlated_control_status(
                status, now, preempted_request.request_id
            )
            if (
                status.control.latest_nonheartbeat_request_id != preempted_request.request_id
                or status.control.result not in (1, 3)
                or self._control_base_control_generation is None
                or status.control.snapshot_generation <= self._control_base_control_generation
            ):
                raise UploadRejected(
                    "Wait for PLC acceptance of the in-flight run-control request before STOP"
                )
            if program_state not in (ProgramState.RUNNING, ProgramState.PAUSING, ProgramState.PAUSED):
                raise UploadRejected("Cannot preempt run control after the run became terminal/stopping")
            if status.control.command_owner != 2 or status.runtime.command_owner != 2:
                raise UploadRejected("Cannot preempt run control without confirmed AUTO ownership")
            # The published request may already have reached the PLC. Consume
            # its sequence before STOP; never replay or reuse its request ID.
            self._last_request_id = preempted_request.request_id
            self._last_commit_token = preempted_request.commit_token
            self.latest_nonheartbeat_request_id = preempted_request.request_id
        else:
            terminal = self._validate_status(
                status,
                now,
                allow_terminal=False,
                require_binding=not self._binding_lost,
            )
            if terminal:
                raise UploadRejected("Cannot STOP a run that is already terminal")
        if self._last_request_id >= 0xFFFF_FFFF or self._last_commit_token >= 0xFFFF:
            raise UploadRejected("Session request/token sequence exhausted; STOP not sent")
        request = ControlRequest(
            Operation.STOP,
            self._last_request_id + 1,
            session_id=self.session_id,
            boot_id=self.boot_id,
            run_id=self.run_id,
            commit_token=self._last_commit_token + 1,
        )
        self._stop_request_id = request.request_id
        self._stop_commit_token = request.commit_token
        self._last_control_generation = status.control.snapshot_generation
        self._stop_last_runtime_generation = status.runtime.generation
        self._request = request
        self._published = False
        self._deadline = now + self._request_timeout_s
        self._clear_control_transition()
        self.state = ExecutionLeaseState.WAITING_FOR_PUBLISH
        try:
            queued = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - transport boundary is injected
            self._fail(f"Could not queue execution STOP: {exc}")
            raise UploadRejected(self.error or "Could not queue execution STOP") from exc
        if not queued:
            self._fail("Worker did not accept execution STOP")
            raise UploadRejected(self.error or "Worker did not accept execution STOP")
        return request

    def request_pause(self, status: LiveStatus) -> ControlRequest:
        """Pause at the instruction boundary, retaining the active run identity."""
        return self._request_run_control(
            Operation.PAUSE, ProgramState.RUNNING, ProgramState.PAUSED, status
        )

    def request_resume(self, status: LiveStatus) -> ControlRequest:
        """Resume the same paused run; this never creates a new RUN ID."""
        return self._request_run_control(
            Operation.RESUME, ProgramState.PAUSED, ProgramState.RUNNING, status
        )

    def _request_run_control(
        self,
        operation: Operation,
        required_state: ProgramState,
        target_state: ProgramState,
        status: LiveStatus,
    ) -> ControlRequest:
        if self.state != ExecutionLeaseState.EXECUTING or self._binding_lost:
            raise RuntimeError(f"{operation.name} requires a correlated active run")
        if self._request is not None or self._control_operation is not None:
            raise UploadRejected("Wait for the current run-control request to settle")
        if self._stop_request_id is not None:
            raise UploadRejected("Cannot PAUSE or RESUME after STOP has been requested")
        now = self._clock()
        self._validate_status(status, now, allow_terminal=False)
        if ProgramState(status.runtime.program_state) != required_state:
            raise UploadRejected(
                f"{operation.name} requires runtime state {required_state.name}"
            )
        if self._last_request_id >= 0xFFFF_FFFF or self._last_commit_token >= 0xFFFF:
            raise UploadRejected("Session request/token sequence exhausted; run control not sent")
        request = ControlRequest(
            operation,
            self._last_request_id + 1,
            session_id=self.session_id,
            boot_id=self.boot_id,
            run_id=self.run_id,
            commit_token=self._last_commit_token + 1,
        )
        self._control_operation = operation
        self._control_request_id = request.request_id
        self._control_target_state = target_state
        self._control_base_control_generation = status.control.snapshot_generation
        self._control_base_runtime_generation = status.runtime.generation
        self._control_deadline = None
        self._request = request
        self._published = False
        self._deadline = now + self._request_timeout_s
        self.state = ExecutionLeaseState.WAITING_FOR_PUBLISH
        try:
            queued = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - transport boundary is injected
            self._fail(f"Could not queue execution {operation.name}: {exc}")
            raise UploadRejected(self.error or f"Could not queue {operation.name}") from exc
        if not queued:
            self._fail(f"Worker did not accept execution {operation.name}")
            raise UploadRejected(self.error or f"Worker did not accept {operation.name}")
        return request

    def start(self, status: LiveStatus, *, allow_missing_binding: bool = False) -> None:
        """Begin only after the matching RUN is already visible on the PLC."""
        if self.state != ExecutionLeaseState.IDLE:
            raise RuntimeError("Execution lease keeper can be started only once")
        binding_valid = bool(
            status.runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID
        )
        self._validate_status(
            status,
            self._clock(),
            allow_terminal=False,
            require_binding=not allow_missing_binding,
        )
        if status.control.capabilities & CAP_SEQUENCER == 0:
            raise UploadRejected("PLC does not advertise the sequencer capability")
        self._last_control_generation = status.control.snapshot_generation
        if not binding_valid:
            self._binding_lost = True
            self.error = "Active program binding is invalid; correlated STOP is required"
            self.state = ExecutionLeaseState.STOP_REQUIRED
            return
        self.state = ExecutionLeaseState.EXECUTING
        self._renew_if_due(status)

    def status_received(
        self, status: LiveStatus, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Consume fresh runtime snapshots and renew only when the lease is low."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if self.state == ExecutionLeaseState.STOP_REQUIRED:
            return False
        if (
            self.state in (
                ExecutionLeaseState.EXECUTING,
                ExecutionLeaseState.WAITING_FOR_PUBLISH,
                ExecutionLeaseState.WAITING_FOR_ACK,
            )
            and not self._stop_accepted
            and not (self._request is not None and self._request.operation == Operation.STOP)
            and not status.runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID
        ):
            self._binding_lost = True
            if self.state == ExecutionLeaseState.EXECUTING and self._request is None:
                try:
                    terminal = self._validate_status(
                        status, now, allow_terminal=True, require_binding=False
                    )
                except UploadRejected as exc:
                    self._fail(str(exc))
                    return False
                if terminal:
                    self._fail("PLC run reached a terminal state without valid program binding")
                    return False
                self.error = "Active program binding became invalid; correlated STOP is required"
                self.state = ExecutionLeaseState.STOP_REQUIRED
                return True
        if self.state == ExecutionLeaseState.EXECUTING and self._stop_accepted:
            previous_generation = self._last_control_generation
            handled = self._observe_stop(status, now)
            if (
                self.state == ExecutionLeaseState.EXECUTING
                and self._request is None
                and status.control.snapshot_generation != previous_generation
            ):
                self._last_control_generation = status.control.snapshot_generation
                self._renew_if_due(status)
            return handled
        if self.state == ExecutionLeaseState.EXECUTING and self._control_operation is not None:
            previous_generation = self._last_control_generation
            handled = self._observe_run_control_transition(status, now)
            if self.state == ExecutionLeaseState.EXECUTING and self._request is None:
                if status.control.snapshot_generation != previous_generation:
                    self._last_control_generation = status.control.snapshot_generation
                    self._renew_if_due(status)
            return handled
        if self.state == ExecutionLeaseState.EXECUTING:
            try:
                terminal = self._validate_status(status, now, allow_terminal=True)
            except UploadRejected as exc:
                self._fail(str(exc))
                return False
            if terminal:
                self.terminal_program_state = ProgramState(status.runtime.program_state)
                self.state = ExecutionLeaseState.COMPLETE
                return True
            generation = status.control.snapshot_generation
            if generation == self._last_control_generation:
                return False
            self._last_control_generation = generation
            self._renew_if_due(status)
            return self.state == ExecutionLeaseState.WAITING_FOR_PUBLISH

        if self.state == ExecutionLeaseState.WAITING_FOR_ACK:
            if self._request is not None and self._request.operation == Operation.STOP:
                return self._accept_stop(status, now)
            if self._request is not None and self._request.operation in (
                Operation.PAUSE, Operation.RESUME
            ):
                return self._accept_run_control(status, now)
            return self._accept_heartbeat(status, now)
        return False

    def request_published(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Record the worker's completed FC16 publication, not PLC acceptance."""
        if (
            self.state != ExecutionLeaseState.WAITING_FOR_PUBLISH
            or request != self._request
            or request.operation not in (
                Operation.HEARTBEAT, Operation.PAUSE, Operation.RESUME, Operation.STOP
            )
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self._published = True
        self._deadline = now + self._request_timeout_s
        self.state = ExecutionLeaseState.WAITING_FOR_ACK
        return True

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        if (
            request != self._request
            or self.state not in (
                ExecutionLeaseState.WAITING_FOR_PUBLISH,
                ExecutionLeaseState.WAITING_FOR_ACK,
            )
        ):
            return False
        if self._published:
            self._fail(
                f"{request.operation.name} request {request.request_id} outcome is uncertain after "
                f"publication: {reason}; no retry was sent"
            )
        else:
            self._fail(f"Worker rejected {request.operation.name} before publication: {reason}")
        return True

    def tick(
        self,
        *,
        status: LiveStatus | None = None,
        now_monotonic_s: float | None = None,
    ) -> bool:
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        status_handled = False
        if self.state == ExecutionLeaseState.EXECUTING and status is not None:
            status_handled = self.status_received(status, now_monotonic_s=now)
            if self.state != ExecutionLeaseState.EXECUTING:
                return status_handled
            if not self._stop_accepted and self._control_operation is None:
                return status_handled
        if (
            self.state in (
                ExecutionLeaseState.WAITING_FOR_PUBLISH,
                ExecutionLeaseState.WAITING_FOR_ACK,
            )
            and self._deadline is not None
            and now >= self._deadline
        ):
            request_id = self._request.request_id if self._request is not None else "?"
            uncertainty = " outcome is uncertain and" if self._published else ""
            operation = self._request.operation.name if self._request is not None else "HEARTBEAT"
            self._fail(f"{operation} request {request_id} timed out;{uncertainty} no retry was sent")
            return True
        if (
            self._stop_accepted
            and self._stop_deadline is not None
            and now >= self._stop_deadline
        ):
            self._fail("PLC STOP monitor did not confirm a safe terminal state before timeout")
            return True
        if (
            self._control_operation is not None
            and self._control_deadline is not None
            and not self._binding_lost
            and now >= self._control_deadline
        ):
            operation = self._control_operation.name
            self._fail(f"PLC did not confirm the {operation} runtime transition before timeout")
            return True
        return status_handled

    def _renew_if_due(self, status: LiveStatus) -> None:
        if status.control.lease_remaining_ms > self._heartbeat_margin_ms:
            return
        if self._binding_lost and not self._stop_accepted:
            return
        if self._last_request_id >= 0xFFFF_FFFF or self._last_commit_token >= 0xFFFF:
            self._fail("Session request/token sequence exhausted; do not renew by replay")
            return
        self._request = ControlRequest(
            Operation.HEARTBEAT,
            self._last_request_id + 1,
            session_id=self.session_id,
            boot_id=self.boot_id,
            commit_token=self._last_commit_token + 1,
        )
        self._published = False
        self._deadline = self._clock() + self._request_timeout_s
        self.state = ExecutionLeaseState.WAITING_FOR_PUBLISH
        try:
            queued = self._queue_request(self._request)
        except Exception as exc:  # noqa: BLE001 - transport boundary is injected
            self._fail(f"Could not queue execution HEARTBEAT: {exc}")
            return
        if not queued:
            self._fail("Worker did not accept execution HEARTBEAT")

    def _accept_heartbeat(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or not self._published:
            return False
        try:
            terminal = (
                self._validate_stop_status(status, now)
                if self._stop_accepted
                else self._validate_status(
                    status,
                    now,
                    allow_terminal=True,
                    require_binding=not self._binding_lost,
                )
            )
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        generation = status.control.snapshot_generation
        if generation == self._last_control_generation:
            return False
        self._last_control_generation = generation
        expected_nonheartbeat = (
            self._stop_request_id if self._stop_accepted else self.latest_nonheartbeat_request_id
        )
        if status.control.latest_nonheartbeat_request_id != expected_nonheartbeat:
            self._fail("PLC non-heartbeat request changed during execution HEARTBEAT")
            return False
        if status.control.heartbeat_token != request.commit_token:
            if terminal:
                self._fail("Run ended before the in-flight HEARTBEAT was confirmed")
            return False
        if status.control.lease_remaining_ms <= 0:
            self._fail("PLC reported an expired session after HEARTBEAT publication")
            return False
        self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self._request = None
        self._published = False
        self._deadline = None
        if self._stop_accepted:
            self.state = ExecutionLeaseState.EXECUTING
            self._observe_stop(status, now)
        elif self._control_operation is not None:
            self.state = ExecutionLeaseState.EXECUTING
            self._observe_run_control_transition(status, now)
        elif terminal and self._binding_lost:
            self._fail("PLC run reached a terminal state without valid program binding")
            return False
        elif terminal:
            self.terminal_program_state = ProgramState(status.runtime.program_state)
            self.state = ExecutionLeaseState.COMPLETE
        elif self._binding_lost and not self._stop_accepted:
            self.state = ExecutionLeaseState.STOP_REQUIRED
        elif self.state != ExecutionLeaseState.FAILED:
            self.state = ExecutionLeaseState.EXECUTING
        if self.state == ExecutionLeaseState.EXECUTING:
            if self._stop_accepted:
                if self._stop_terminal_seen:
                    self.state = ExecutionLeaseState.COMPLETE
                else:
                    self._renew_if_due(status)
            elif self._control_operation is not None:
                self._renew_if_due(status)
            else:
                self._renew_if_due(status)
        return True

    def _accept_stop(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or request.operation != Operation.STOP or not self._published:
            return False
        try:
            self._validate_stop_status(status, now)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        generation = status.control.snapshot_generation
        if generation == self._last_control_generation:
            return False
        self._last_control_generation = generation
        control = status.control
        if control.latest_nonheartbeat_request_id != request.request_id:
            return False
        self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self.latest_nonheartbeat_request_id = request.request_id
        self._request = None
        self._published = False
        self._deadline = None
        if control.result == 2:
            self._fail(f"PLC rejected STOP with reason {control.reason}; verify robot state")
            return False
        if control.result != 3:
            self._fail("PLC STOP request did not enter the confirmed pending state")
            return False
        self._stop_accepted = True
        self._stop_accepted_control_generation = control.snapshot_generation
        self._stop_deadline = now + _STOP_MONITOR_TIMEOUT_S
        self.state = ExecutionLeaseState.EXECUTING
        observed = self._observe_stop(status, now)
        if self.state == ExecutionLeaseState.EXECUTING and self._request is None:
            self._renew_if_due(status)
        return observed

    def _accept_run_control(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or request.operation not in (Operation.PAUSE, Operation.RESUME):
            return False
        if not self._published or request.request_id != self._control_request_id:
            return False
        try:
            program_state = self._validate_correlated_control_status(
                status, now, request.request_id
            )
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        generation = status.control.snapshot_generation
        if generation == self._last_control_generation:
            return False
        control = status.control
        if control.latest_nonheartbeat_request_id != request.request_id:
            return False
        if control.result not in (1, 2, 3):
            return False

        self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self.latest_nonheartbeat_request_id = request.request_id
        self._last_control_generation = generation
        self._request = None
        self._published = False
        self._deadline = None
        self.state = (
            ExecutionLeaseState.STOP_REQUIRED
            if self._binding_lost else ExecutionLeaseState.EXECUTING
        )
        if control.result == 2:
            self._last_rejected_control_request_id = request.request_id
            self.last_control_rejection_reason = control.reason
            expected_state = (
                ProgramState.RUNNING if request.operation == Operation.PAUSE
                else ProgramState.PAUSED
            )
            if program_state != expected_state or control.command_owner != 2 or status.runtime.command_owner != 2:
                self._fail(
                    f"PLC rejected {request.operation.name} but run status/ownership also changed"
                )
                return False
            self._clear_control_transition()
            self._renew_if_due(status)
            return True
        if control.result not in (1, 3):
            self._fail(f"PLC returned an invalid {request.operation.name} result")
            return False
        self._control_deadline = now + _RUN_CONTROL_TIMEOUT_S
        self._observe_run_control_transition(status, now)
        if self.state == ExecutionLeaseState.EXECUTING and self._request is None:
            self._renew_if_due(status)
        return self.state != ExecutionLeaseState.FAILED

    def _observe_run_control_transition(self, status: LiveStatus, now: float) -> bool:
        request_id = self._control_request_id
        operation = self._control_operation
        target_state = self._control_target_state
        if request_id is None or operation is None or target_state is None:
            return False
        try:
            program_state = self._validate_correlated_control_status(status, now, request_id)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        control = status.control
        if control.latest_nonheartbeat_request_id != request_id:
            self._fail(f"PLC non-heartbeat identity changed during {operation.name}")
            return False
        if program_state == ProgramState.FAULT:
            self._fail(f"PLC entered FAULT during {operation.name}")
            return False
        if program_state in (ProgramState.DONE, ProgramState.ABORTED):
            if self._binding_lost:
                self._fail("PLC run reached a terminal state without valid program binding")
                return False
            self.terminal_program_state = program_state
            self._clear_control_transition()
            self.state = ExecutionLeaseState.COMPLETE
            return True
        if control.result == 2:
            expected_state = (
                ProgramState.RUNNING if operation == Operation.PAUSE
                else ProgramState.PAUSED
            )
            if program_state != expected_state or control.command_owner != 2 or status.runtime.command_owner != 2:
                self._fail(f"PLC rejected {operation.name} after run state/ownership changed")
                return False
            self._last_rejected_control_request_id = request_id
            self.last_control_rejection_reason = control.reason
            self._clear_control_transition()
            self.state = (
                ExecutionLeaseState.STOP_REQUIRED
                if self._binding_lost else ExecutionLeaseState.EXECUTING
            )
            return True

        base_runtime_generation = self._control_base_runtime_generation
        base_control_generation = self._control_base_control_generation
        if (
            program_state == target_state
            and base_runtime_generation is not None
            and status.runtime.generation > base_runtime_generation
            and base_control_generation is not None
            and control.snapshot_generation > base_control_generation
            and control.result == 1
        ):
            self._clear_control_transition()
            self.state = ExecutionLeaseState.EXECUTING
            return True

        allowed_states = (
            (ProgramState.RUNNING, ProgramState.PAUSING, ProgramState.PAUSED)
            if operation == Operation.PAUSE
            else (ProgramState.PAUSED, ProgramState.RUNNING)
        )
        if program_state not in allowed_states:
            self._fail(f"PLC entered an unsupported runtime state during {operation.name}")
            return False
        if self._binding_lost:
            self._clear_control_transition()
            self.state = ExecutionLeaseState.STOP_REQUIRED
        return False

    def _validate_correlated_control_status(
        self, status: LiveStatus, now: float, request_id: int
    ) -> ProgramState:
        control = status.control
        runtime = status.runtime
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        generation_age_ms = status.snapshot_age_ms(now)
        if (
            not math.isfinite(transport_age_ms)
            or not 0 <= transport_age_ms <= self._max_status_age_ms
            or not math.isfinite(generation_age_ms)
            or not 0 <= generation_age_ms <= self._max_status_age_ms
        ):
            raise UploadRejected("PLC run-control status is stale")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC run-control status is incoherent")
        if (
            control.boot_id != self.boot_id
            or runtime.boot_id != self.boot_id
            or control.session_id != self.session_id
            or runtime.session_id != self.session_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/session/program identity changed during run control")
        if control.capabilities & CAP_SEQUENCER == 0:
            raise UploadRejected("PLC sequencer capability disappeared during run control")
        if (
            not runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID
            and not self._binding_lost
        ):
            raise UploadRejected("PLC active program binding became invalid during run control")
        if control.latest_nonheartbeat_request_id not in (
            self.latest_nonheartbeat_request_id, request_id
        ):
            raise UploadRejected("PLC non-heartbeat request identity changed during run control")
        if runtime.run_id != self.run_id:
            raise UploadRejected("PLC runtime run identity changed during run control")
        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state during run control") from exc
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC session lease expired during run control")
        if control.command_owner not in (0, 2) or runtime.command_owner not in (0, 2):
            raise UploadRejected("PLC command ownership changed unexpectedly during run control")
        return program_state

    def _clear_control_transition(self) -> None:
        self._control_operation = None
        self._control_request_id = None
        self._control_target_state = None
        self._control_base_control_generation = None
        self._control_base_runtime_generation = None
        self._control_deadline = None

    def _validate_stop_status(self, status: LiveStatus, now: float) -> bool:
        """Validate stable session/image identity while STOP changes request ID."""
        control = status.control
        runtime = status.runtime
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        generation_age_ms = status.snapshot_age_ms(now)
        if (
            not math.isfinite(transport_age_ms)
            or not 0 <= transport_age_ms <= self._max_status_age_ms
            or not math.isfinite(generation_age_ms)
            or not 0 <= generation_age_ms <= self._max_status_age_ms
        ):
            raise UploadRejected("PLC STOP status is stale")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC STOP status is incoherent")
        if (
            control.boot_id != self.boot_id
            or runtime.boot_id != self.boot_id
            or control.session_id != self.session_id
            or runtime.session_id != self.session_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/session/program identity changed during STOP")
        if control.capabilities & CAP_SEQUENCER == 0:
            raise UploadRejected("PLC sequencer capability disappeared during STOP")
        allowed_ids = {self.latest_nonheartbeat_request_id}
        if self._stop_request_id is not None:
            allowed_ids.add(self._stop_request_id)
        if control.latest_nonheartbeat_request_id not in allowed_ids:
            raise UploadRejected("PLC non-heartbeat request identity changed during STOP")
        if runtime.run_id != self.run_id:
            raise UploadRejected("PLC runtime run identity changed during STOP")
        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state during STOP") from exc
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC session lease expired during STOP")
        if control.command_owner not in (0, 2) or runtime.command_owner not in (0, 2):
            raise UploadRejected("PLC command ownership changed unexpectedly during STOP")
        return program_state in _TERMINAL_RUN_STATES

    def _observe_stop(self, status: LiveStatus, now: float) -> bool:
        try:
            self._validate_stop_status(status, now)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        control = status.control
        runtime = status.runtime
        if control.latest_nonheartbeat_request_id != self._stop_request_id:
            self._fail("PLC no longer reports the correlated STOP request")
            return False
        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError:  # already checked; retain defensive boundary
            self._fail("PLC reported an unknown program state during STOP")
            return False

        previous_runtime_generation = self._stop_last_runtime_generation
        runtime_advanced = (
            previous_runtime_generation is not None
            and runtime.generation > previous_runtime_generation
        )
        self._stop_last_runtime_generation = runtime.generation
        if program_state == ProgramState.STOPPING and runtime_advanced:
            self._stop_saw_stopping = True
            self._stop_stopping_runtime_generation = runtime.generation

        if program_state == ProgramState.FAULT:
            self._fail("PLC entered FAULT while processing STOP; verify robot state")
            return False
        if program_state == ProgramState.DONE:
            self._fail("PLC run completed naturally before STOP was confirmed")
            return False
        if program_state == ProgramState.ABORTED:
            if not self._stop_saw_stopping:
                self._fail("PLC reached ABORTED without an observed STOPPING state")
                return False
            if (
                self._stop_stopping_runtime_generation is None
                or runtime.generation <= self._stop_stopping_runtime_generation
                or self._stop_accepted_control_generation is None
                or control.snapshot_generation <= self._stop_accepted_control_generation
                or control.result != 1
                or control.command_owner != 0
                or runtime.command_owner != 0
            ):
                return False
            self._stop_terminal_seen = True
            self.terminal_program_state = ProgramState.ABORTED
            if self._request is None:
                self.state = ExecutionLeaseState.COMPLETE
            return True

        if self._stop_terminal_seen:
            return True
        # Keep the execution owner alive while the PLC's bounded three-axis
        # stop monitor runs; only STOPPING is a valid post-acceptance phase.
        if program_state not in (ProgramState.RUNNING, ProgramState.PAUSING,
                                 ProgramState.PAUSED, ProgramState.STOPPING):
            self._fail("PLC entered an unsupported runtime state while STOP was pending")
            return False
        return self.state != ExecutionLeaseState.FAILED

    def _validate_status(
        self,
        status: LiveStatus,
        now: float,
        *,
        allow_terminal: bool,
        require_binding: bool = True,
    ) -> bool:
        control = status.control
        runtime = status.runtime
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        generation_age_ms = status.snapshot_age_ms(now)
        if (
            not math.isfinite(transport_age_ms)
            or not 0 <= transport_age_ms <= self._max_status_age_ms
            or not math.isfinite(generation_age_ms)
            or not 0 <= generation_age_ms <= self._max_status_age_ms
        ):
            raise UploadRejected("PLC execution status is stale")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC execution status is incoherent")
        if (
            control.boot_id != self.boot_id
            or runtime.boot_id != self.boot_id
            or control.session_id != self.session_id
            or runtime.session_id != self.session_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/session/program identity changed during execution")
        if control.capabilities & CAP_SEQUENCER == 0:
            raise UploadRejected("PLC sequencer capability disappeared during execution")
        if require_binding and not runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID:
            raise UploadRejected("PLC active program binding is invalid during execution")
        if control.latest_nonheartbeat_request_id != self.latest_nonheartbeat_request_id:
            raise UploadRejected("PLC non-heartbeat request identity changed during execution")
        if (
            control.result == 2
            and control.latest_nonheartbeat_request_id
            != self._last_rejected_control_request_id
        ):
            raise UploadRejected(f"PLC rejected the active run with reason {control.reason}")
        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state") from exc
        if runtime.run_id != self.run_id:
            raise UploadRejected("PLC runtime run identity changed during execution")
        if program_state in _TERMINAL_RUN_STATES:
            if allow_terminal:
                return True
            raise UploadRejected("PLC run is already terminal")
        if program_state not in _ACTIVE_RUN_STATES:
            raise UploadRejected("PLC runtime is not executing the correlated run")
        if control.command_owner != 2 or runtime.command_owner != 2:
            raise UploadRejected("PLC AUTO command ownership changed during execution")
        if runtime.error or runtime.controller_fault_word:
            raise UploadRejected("PLC reported a run/controller fault")
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC session lease expired during execution")
        return False

    def _fail(self, reason: str) -> None:
        self.error = reason
        self._request = None
        self._published = False
        self._deadline = None
        self.state = ExecutionLeaseState.FAILED
