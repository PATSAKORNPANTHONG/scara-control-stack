"""Whole-sequence CODESYS execution adapter over the existing lifecycle.

This module owns no transport and cannot enable an application write gate. A
caller injects the already-guarded request queue and forwards its publication,
rejection, and read-only status events here.
"""

from __future__ import annotations

import copy
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from ..live_eligibility import (
    MAX_LIVE_STATUS_AGE_MS,
    analyze_live_draft,
    evaluate_live_eligibility,
)
from ..live_monitor import LiveStatus
from ..live_session import LiveSessionLifecycle, LiveSessionState
from ..protocol import ControlRequest, Operation, ProgramState
from ..upload import UploadRejected
from ..upload_coordinator import UploadCoordinatorState

_EXPECTED_SESSION_INACTIVE = "session_inactive"
_QUIESCENT_TERMINAL_STATES = {ProgramState.DONE, ProgramState.ABORTED}


class CodesysSequencePhase(Enum):
    IDLE = "idle"
    ACQUIRING = "acquiring"
    UPLOADING = "uploading"
    STARTING = "starting"
    RUNNING = "running"
    PAUSING = "pausing"
    PAUSED = "paused"
    RESUMING = "resuming"
    STOPPING = "stopping"
    RELEASING = "releasing"
    COMPLETED = "completed"
    FAULTED = "faulted"
    FAILED = "failed"


class RequestPhase(Enum):
    QUEUED = "queued"
    PUBLISHED = "published"
    ACCEPTED = "accepted"


@dataclass(frozen=True)
class CodesysSequenceStatus:
    phase: CodesysSequencePhase
    detail: str
    progress: float | None
    current_request: ControlRequest | None
    request_phase: RequestPhase | None
    last_accepted_request: ControlRequest | None
    terminal_state: ProgramState | None
    error: str | None
    active_pc: int | None
    instruction_count: int | None
    elapsed_run_ms: int | None
    completed_action_id: int | None


class CodesysSequenceMode:
    """Acquire, upload, RUN, supervise, and explicitly release one sequence.

    The sequence is single-use. All identities come from ``id_factory`` (or
    cryptographically random U32s) and are allocated before HELLO is queued.
    """

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        clock: Callable[[], float] = time.monotonic,
        id_factory: Callable[[str], int] | None = None,
    ) -> None:
        if not callable(queue_request):
            raise TypeError("queue_request must be callable")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if id_factory is not None and not callable(id_factory):
            raise TypeError("id_factory must be callable")
        self._clock = clock
        self._id_factory = id_factory or (lambda _kind: secrets.randbelow(0xFFFF_FFFF) + 1)
        self._allocated_ids: dict[str, set[int]] = {}
        self._request_queue = queue_request
        self._current_request: ControlRequest | None = None
        self._request_phase: RequestPhase | None = None
        self._request_base_control_generation: int | None = None
        self._last_accepted_request: ControlRequest | None = None
        self._last_status: LiveStatus | None = None
        self._document: dict | None = None
        self._upload_id: int | None = None
        self._run_id: int | None = None
        self._upload_started = False
        self._run_started = False
        self._release_started = False
        self._started = False
        self._terminal_state: ProgramState | None = None
        self._error: str | None = None
        self._phase = CodesysSequencePhase.IDLE
        self.lifecycle = LiveSessionLifecycle(self._queue, clock=clock)

    @property
    def status(self) -> CodesysSequenceStatus:
        status = self._last_status
        runtime = status.runtime if status is not None else None
        return CodesysSequenceStatus(
            phase=self._phase,
            detail=self._detail(),
            progress=self._upload_progress(),
            current_request=self._current_request,
            request_phase=self._request_phase,
            last_accepted_request=self._last_accepted_request,
            terminal_state=self._terminal_state,
            error=self._error or self.lifecycle.error,
            active_pc=runtime.active_pc if runtime is not None else None,
            instruction_count=runtime.instruction_count if runtime is not None else None,
            elapsed_run_ms=runtime.elapsed_run_ms if runtime is not None else None,
            completed_action_id=runtime.completed_action_id if runtime is not None else None,
        )

    def start(
        self,
        document: dict,
        status: LiveStatus,
        *,
        execution_mode: str | None = None,
    ) -> ControlRequest:
        """Preflight all live blockers, then queue the first HELLO exactly once."""
        if self._started:
            raise RuntimeError("A CODESYS sequence adapter can start only once")
        self._started = True
        try:
            candidate = copy.deepcopy(document)
            self._validate_execution_mode(candidate, execution_mode)
            draft = analyze_live_draft(candidate)
            if draft.compiled is None:
                raise UploadRejected(
                    "Live sequence precheck blocked: " + (draft.blocker or "draft_invalid")
                )
            eligibility = evaluate_live_eligibility(
                draft,
                status,
                self._clock(),
                max_status_age_ms=MAX_LIVE_STATUS_AGE_MS,
            )
            blockers = tuple(
                blocker
                for blocker in eligibility.blockers
                if blocker != _EXPECTED_SESSION_INACTIVE
            )
            if blockers:
                raise UploadRejected(
                    "Live sequence precheck blocked: " + ", ".join(blockers)
                )

            # Allocate every identity before the first queue call. A malformed
            # deterministic factory must not leave a half-started PLC session.
            session_id = self._allocate_id("session")
            self._upload_id = self._allocate_id("upload")
            self._run_id = self._allocate_id("run")
            self._document = candidate
            self._last_status = status
            request = self.lifecycle.acquire(status, session_id=session_id)
            self._sync_phase()
            return request
        except (UploadRejected, RuntimeError, TypeError, ValueError) as exc:
            self._fail(str(exc))
            if isinstance(exc, UploadRejected):
                raise
            raise UploadRejected(str(exc)) from exc

    def request_published(self, request: ControlRequest) -> bool:
        """Forward the exact worker publication event; this is not PLC ACK."""
        accepted = self.lifecycle.request_published(request)
        if accepted and request == self._current_request:
            self._request_phase = RequestPhase.PUBLISHED
        self._sync_phase()
        return accepted

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        """Forward a queue rejection without replaying uncertain requests."""
        handled = self.lifecycle.request_rejected(request, reason)
        self._sync_phase()
        return handled

    def status_received(self, status: LiveStatus) -> CodesysSequenceStatus:
        """Forward one fresh LiveStatus and drive only lifecycle-approved steps."""
        previous_request = self._current_request
        previous_phase = self._request_phase
        previous_generation = self._request_base_control_generation
        self._last_status = status
        self.lifecycle.status_received(status)
        if (
            previous_request is not None
            and previous_phase in (RequestPhase.PUBLISHED, RequestPhase.ACCEPTED)
            and self.lifecycle.state != LiveSessionState.FAILED
            and self._request_acknowledged(previous_request, status, previous_generation)
        ):
            self._last_accepted_request = previous_request
            if self._current_request == previous_request:
                self._request_phase = RequestPhase.ACCEPTED
        self._sync_phase()
        if self.lifecycle.state != LiveSessionState.FAILED:
            self._drive(status)
        self._sync_phase()
        return self.status

    def tick(self, *, status: LiveStatus | None = None) -> CodesysSequenceStatus:
        """Advance lifecycle deadlines; optionally process a caller snapshot."""
        previous_request = self._current_request
        previous_phase = self._request_phase
        previous_generation = self._request_base_control_generation
        if status is not None:
            self._last_status = status
        self.lifecycle.tick(status=status, now_monotonic_s=self._clock())
        if status is not None:
            if (
                previous_request is not None
                and previous_phase in (RequestPhase.PUBLISHED, RequestPhase.ACCEPTED)
                and self.lifecycle.state != LiveSessionState.FAILED
                and self._request_acknowledged(previous_request, status, previous_generation)
            ):
                self._last_accepted_request = previous_request
                if self._current_request == previous_request:
                    self._request_phase = RequestPhase.ACCEPTED
            if self.lifecycle.state != LiveSessionState.FAILED:
                self._drive(status)
        self._sync_phase()
        return self.status

    def stop(self, status: LiveStatus) -> ControlRequest:
        """Request lifecycle STOP; terminal ABORTED must still be observed."""
        request = self.lifecycle.request_stop(status)
        self._last_status = status
        self._sync_phase()
        return request

    def pause(self, status: LiveStatus) -> ControlRequest:
        """Pause the current run at the PLC's next instruction boundary."""
        request = self.lifecycle.request_pause(status)
        self._last_status = status
        self._sync_phase()
        return request

    def resume(self, status: LiveStatus) -> ControlRequest:
        """Resume the same run; STOP priority is enforced by the lifecycle."""
        request = self.lifecycle.request_resume(status)
        self._last_status = status
        self._sync_phase()
        return request

    def _validate_execution_mode(
        self, document: dict, requested_mode: str | None
    ) -> None:
        mode = "codesys" if requested_mode is None else requested_mode
        document_mode = document.get("execution_mode", "codesys")
        if mode != "codesys" or document_mode != "codesys":
            raise UploadRejected(
                f"CODESYS sequence adapter cannot run execution mode {document_mode!r}"
            )
        try:
            from ..domain import validate_execution_mode
        except ImportError:
            validate_execution_mode = None
        if validate_execution_mode is not None:
            try:
                errors = validate_execution_mode(document, mode)
            except (TypeError, ValueError, KeyError) as exc:
                raise UploadRejected(f"Execution mode validation failed: {exc}") from exc
            if errors:
                raise UploadRejected("Execution mode validation blocked: " + "; ".join(errors))

    def _allocate_id(self, kind: str) -> int:
        value = self._id_factory(kind)
        if type(value) is not int or not 1 <= value <= 0xFFFF_FFFF:
            raise UploadRejected(f"Injected {kind} ID must be a nonzero U32")
        used = self._allocated_ids.setdefault(kind, set())
        if value in used:
            raise UploadRejected(f"Injected {kind} ID was already used in this lifecycle")
        used.add(value)
        return value

    def _queue(self, request: ControlRequest) -> bool:
        self._current_request = request
        self._request_phase = RequestPhase.QUEUED
        self._request_base_control_generation = (
            self._last_status.control.snapshot_generation
            if self._last_status is not None
            else None
        )
        return self._request_queue(request)

    def _drive(self, status: LiveStatus) -> None:
        try:
            if self.lifecycle.state != LiveSessionState.ACTIVE:
                return
            if not self._upload_started:
                assert self._document is not None and self._upload_id is not None
                self.lifecycle.start_upload(self._document, status, self._upload_id)
                self._upload_started = True
                return
            if not self._run_started:
                assert self._document is not None and self._run_id is not None
                self.lifecycle.start_run(self._document, status, run_id=self._run_id)
                self._run_started = True
                return
            if self.lifecycle.terminal_program_state is not None:
                self._terminal_state = self.lifecycle.terminal_program_state
                if self._terminal_state not in _QUIESCENT_TERMINAL_STATES:
                    self._phase = CodesysSequencePhase.FAULTED
                    self._error = (
                        f"PLC terminal state {self._terminal_state.name}; "
                        "session release is not safe"
                    )
                    return
                if not self._release_started:
                    self.lifecycle.release(status)
                    self._release_started = True
        except (UploadRejected, RuntimeError, TypeError, ValueError) as exc:
            self._fail(str(exc))

    def _request_acknowledged(
        self,
        request: ControlRequest,
        status: LiveStatus,
        base_generation: int | None,
    ) -> bool:
        control = status.control
        if (
            base_generation is None
            or control.snapshot_generation is None
            or control.snapshot_generation <= base_generation
        ):
            return False
        if request.operation == Operation.HEARTBEAT:
            return (
                control.boot_id == request.boot_id
                and control.session_id == request.session_id
                and control.heartbeat_token == request.commit_token
            )
        if request.operation in (Operation.RUN, Operation.PAUSE, Operation.RESUME, Operation.STOP):
            return (
                control.boot_id == request.boot_id
                and control.session_id == request.session_id
                and control.latest_nonheartbeat_request_id == request.request_id
                and control.result in (1, 3)
            )
        if request.operation == Operation.RELEASE_SESSION:
            return (
                control.latest_nonheartbeat_request_id == request.request_id
                and control.result == 1
            )
        return (
            control.completed_request_id == request.request_id
            and control.result == 1
        )

    def _upload_progress(self) -> float | None:
        coordinator = self.lifecycle.upload
        if coordinator is None or coordinator.uploader is None:
            return 0.0 if self._upload_started else None
        prepared = coordinator.uploader.prepared
        if prepared is None:
            return 0.0
        if coordinator.state == UploadCoordinatorState.COMPLETE:
            return 1.0
        total_words = prepared.compiled.total_words
        if total_words <= 0 or self._last_status is None:
            return 0.0
        received = self._last_status.control.received_words
        return min(1.0, max(0.0, received / total_words))

    def _sync_phase(self) -> None:
        if self.lifecycle.state == LiveSessionState.FAILED:
            self._phase = CodesysSequencePhase.FAILED
            return
        if self.lifecycle.state == LiveSessionState.RELEASED:
            self._phase = CodesysSequencePhase.COMPLETED
            return
        if self._terminal_state == ProgramState.FAULT:
            self._phase = CodesysSequencePhase.FAULTED
            return
        if self._error is not None:
            self._phase = CodesysSequencePhase.FAILED
            return
        state = self.lifecycle.state
        if state == LiveSessionState.ACQUIRING:
            self._phase = CodesysSequencePhase.ACQUIRING
        elif state == LiveSessionState.UPLOADING:
            self._phase = CodesysSequencePhase.UPLOADING
        elif state in (LiveSessionState.WAITING_FOR_RUN_PUBLISH, LiveSessionState.WAITING_FOR_RUN_ACK):
            self._phase = CodesysSequencePhase.STARTING
        elif state == LiveSessionState.EXECUTING:
            runtime_state = None
            if self._last_status is not None:
                try:
                    runtime_state = ProgramState(self._last_status.runtime.program_state)
                except ValueError:
                    pass
            operation = (
                self._current_request.operation
                if self._current_request is not None
                else None
            )
            phase_by_state = {
                ProgramState.RUNNING: CodesysSequencePhase.RUNNING,
                ProgramState.PAUSING: CodesysSequencePhase.PAUSING,
                ProgramState.PAUSED: CodesysSequencePhase.PAUSED,
                ProgramState.STOPPING: CodesysSequencePhase.STOPPING,
            }
            self._phase = phase_by_state.get(runtime_state, CodesysSequencePhase.STARTING)
            if operation == Operation.STOP and runtime_state != ProgramState.STOPPING:
                self._phase = CodesysSequencePhase.STOPPING
            elif operation == Operation.PAUSE and runtime_state == ProgramState.RUNNING:
                self._phase = CodesysSequencePhase.PAUSING
            elif operation == Operation.RESUME and runtime_state == ProgramState.PAUSED:
                self._phase = CodesysSequencePhase.RESUMING
        elif state in (LiveSessionState.WAITING_FOR_RELEASE_PUBLISH, LiveSessionState.WAITING_FOR_RELEASE_ACK):
            self._phase = CodesysSequencePhase.RELEASING
        elif state == LiveSessionState.ACTIVE:
            self._phase = (
                CodesysSequencePhase.RUNNING
                if self._run_started
                else CodesysSequencePhase.ACQUIRING
            )

    def _detail(self) -> str:
        if self._error or self.lifecycle.error:
            return self._error or self.lifecycle.error or "Sequence failed"
        details = {
            CodesysSequencePhase.IDLE: "Ready to start a CODESYS sequence",
            CodesysSequencePhase.ACQUIRING: "Acquiring PLC control session",
            CodesysSequencePhase.UPLOADING: "Uploading fixed-WORD program image",
            CodesysSequencePhase.STARTING: "Waiting for exact-image RUN acceptance",
            CodesysSequencePhase.RUNNING: "PLC owns the active run lease",
            CodesysSequencePhase.PAUSING: "Waiting for correlated pause transition",
            CodesysSequencePhase.PAUSED: "PLC run is paused",
            CodesysSequencePhase.RESUMING: "Waiting for correlated resume transition",
            CodesysSequencePhase.STOPPING: "Waiting for correlated STOP terminal state",
            CodesysSequencePhase.RELEASING: "Waiting for PLC session release confirmation",
            CodesysSequencePhase.COMPLETED: "Sequence completed and PLC session released",
            CodesysSequencePhase.FAULTED: self._error or "PLC ended in FAULT; session remains owned",
            CodesysSequencePhase.FAILED: "Sequence failed; no request was replayed",
        }
        return details[self._phase]

    def _fail(self, reason: str) -> None:
        self._error = reason
        self._phase = CodesysSequencePhase.FAILED
