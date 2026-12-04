"""One offline-testable owner for PLC session, upload, lease, and release flow.

This module does not open a connection. Production callers must inject the
shared worker's guarded queue; the shipped GUI intentionally supplies none.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum

from .execution_lease import ExecutionLeaseKeeper, ExecutionLeaseState
from .live_eligibility import analyze_live_draft, evaluate_live_eligibility
from .live_monitor import LiveStatus
from .protocol import (
    RUNTIME_FLAG_PROGRAM_BINDING_VALID,
    ControlRequest,
    Operation,
    ProgramState,
)
from .session import AcquiredSession, SessionAcquirer, SessionAcquisitionState
from .upload import UploadRejected
from .upload_coordinator import CorrelatedUploadCoordinator, UploadCoordinatorState

_QUIESCENT_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}


class LiveSessionState(Enum):
    IDLE = "idle"
    ACQUIRING = "acquiring"
    ACTIVE = "active"
    UPLOADING = "uploading"
    WAITING_FOR_HEARTBEAT_PUBLISH = "waiting_for_heartbeat_publish"
    WAITING_FOR_HEARTBEAT_ACK = "waiting_for_heartbeat_ack"
    WAITING_FOR_RUN_PUBLISH = "waiting_for_run_publish"
    WAITING_FOR_RUN_ACK = "waiting_for_run_ack"
    EXECUTING = "executing"
    WAITING_FOR_RELEASE_PUBLISH = "waiting_for_release_publish"
    WAITING_FOR_RELEASE_ACK = "waiting_for_release_ack"
    RELEASED = "released"
    FAILED = "failed"


class LiveSessionLifecycle:
    """Serialize HELLO, upload, RUN, lease heartbeats, and explicit release.

    Exactly one request may be outstanding in the PLC mailbox. Any uncertain
    outcome stops this owner; it never replays a command or guesses ownership.
    The class is intentionally transport-agnostic and is not GUI-wired yet.
    """

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_ms: int = 5000,
        max_status_age_ms: int = 1500,
        heartbeat_margin_ms: int = 800,
    ) -> None:
        if not callable(queue_request):
            raise TypeError("queue_request must be callable")
        if not 100 <= request_timeout_ms <= 30000:
            raise ValueError("Request timeout must be 100..30000 ms")
        if not 100 <= max_status_age_ms <= 10000:
            raise ValueError("Maximum status age must be 100..10000 ms")
        if not 100 <= heartbeat_margin_ms <= 900:
            raise ValueError("Heartbeat margin must be 100..900 ms")
        self._queue_request = queue_request
        self._clock = clock
        self._request_timeout_s = request_timeout_ms / 1000.0
        self._max_status_age_ms = max_status_age_ms
        self._heartbeat_margin_ms = heartbeat_margin_ms
        self.state = LiveSessionState.IDLE
        self.error: str | None = None
        self.session: AcquiredSession | None = None
        self.upload: CorrelatedUploadCoordinator | None = None
        self.execution_lease: ExecutionLeaseKeeper | None = None
        self.terminal_program_state: ProgramState | None = None
        self.last_run_rejection_reason: int | None = None
        self._acquirer: SessionAcquirer | None = None
        self._request: ControlRequest | None = None
        self._run_required_capabilities = 0
        self._run_base_control_generation: int | None = None
        self._run_base_runtime_generation: int | None = None
        self._run_control_accepted = False
        self._issued_run_ids: set[int] = set()
        self._published = False
        self._deadline: float | None = None
        self._boot_id: int | None = None
        self._session_id: int | None = None
        self._last_request_id: int | None = None
        self._last_nonheartbeat_request_id: int | None = None
        self._last_commit_token: int | None = None
        self._last_control_generation: int | None = None

    @property
    def pending_request(self) -> ControlRequest | None:
        if self.state == LiveSessionState.ACQUIRING and self._acquirer is not None:
            return self._acquirer.request
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            return self.upload.pending_request
        if self.state == LiveSessionState.EXECUTING and self.execution_lease is not None:
            return self.execution_lease.pending_request
        return self._request

    def acquire(self, status: LiveStatus, *, session_id: int) -> ControlRequest:
        """Queue one HELLO after a fail-closed read-only precheck."""
        if self.state != LiveSessionState.IDLE:
            raise RuntimeError("A PLC session lifecycle can acquire only once")
        self.state = LiveSessionState.ACQUIRING
        self._acquirer = SessionAcquirer(
            self._queue_request,
            clock=self._clock,
            request_timeout_ms=round(self._request_timeout_s * 1000),
            max_status_age_ms=self._max_status_age_ms,
        )
        try:
            return self._acquirer.start(status, session_id=session_id)
        except Exception as exc:
            self._fail(str(exc))
            raise

    def start_upload(self, document: dict, status: LiveStatus, upload_id: int) -> None:
        """Upload only inside the acquired session and current shared sequence."""
        if self.state != LiveSessionState.ACTIVE or self.session is None:
            raise UploadRejected("An active owned session is required before upload")
        self._validate_active_snapshot(status, self._clock())
        if (
            self._last_request_id is None
            or self._last_commit_token is None
            or self._last_nonheartbeat_request_id is None
        ):
            raise UploadRejected("Session request sequence is unavailable")
        if status.control.latest_nonheartbeat_request_id != self._last_nonheartbeat_request_id:
            raise UploadRejected("PLC non-heartbeat request identity changed outside this session owner")
        self.upload = CorrelatedUploadCoordinator(
            self._queue_request,
            clock=self._clock,
            request_timeout_ms=round(self._request_timeout_s * 1000),
            max_status_age_ms=self._max_status_age_ms,
            heartbeat_margin_ms=self._heartbeat_margin_ms,
        )
        self.state = LiveSessionState.UPLOADING
        try:
            self.upload.start(
                document,
                status,
                upload_id,
                last_request_id=self._last_request_id,
                last_commit_token=self._last_commit_token,
            )
        except Exception as exc:
            self._sync_upload_failure()
            if self.state != LiveSessionState.FAILED:
                self._fail(str(exc))
            raise

    def attach_execution(self, run_request: ControlRequest, status: LiveStatus) -> None:
        """Adopt a RUN already issued by this session's command coordinator.

        The request must be exactly next in this lifecycle's sequence and the
        supplied status must prove that the PLC accepted that request and is
        executing the same run/image. This method never sends RUN; after
        adoption this lifecycle owns lease HEARTBEAT traffic and may issue one
        correlated STOP until the matching run reaches a terminal state.
        """
        if self.state != LiveSessionState.ACTIVE or self.session is None:
            raise UploadRejected("Execution adoption requires an active owned session")
        if run_request.operation != Operation.RUN:
            raise UploadRejected("Only a RUN request can be adopted as an execution")
        if (
            self._last_request_id is None
            or self._last_commit_token is None
            or self._last_nonheartbeat_request_id is None
            or self._session_id is None
            or self._boot_id is None
        ):
            raise UploadRejected("Session request sequence is unavailable")
        if (
            run_request.session_id != self._session_id
            or run_request.boot_id != self._boot_id
            or run_request.request_id != self._last_request_id + 1
            or run_request.commit_token != self._last_commit_token + 1
        ):
            self._fail("RUN request sequence diverged; session ownership is no longer trusted")
            raise UploadRejected("RUN request does not continue this session's request/token sequence")
        if run_request.request_id != status.control.latest_nonheartbeat_request_id:
            self._fail("PLC request identity changed while adopting RUN")
            raise UploadRejected("PLC status does not confirm this exact RUN request and image")
        if (
            run_request.program_revision != status.control.active_revision
            or run_request.image_crc32 != status.control.active_crc32
        ):
            self._fail("PLC active program changed while adopting RUN")
            raise UploadRejected("PLC status does not confirm this exact RUN request and image")
        if status.control.result == 2:
            try:
                self._validate_active_snapshot(status, self._clock())
            except UploadRejected as exc:
                self._fail(str(exc))
                raise
            self._last_request_id = run_request.request_id
            self._last_commit_token = run_request.commit_token
            self._last_nonheartbeat_request_id = run_request.request_id
            self._last_control_generation = status.control.snapshot_generation
            raise UploadRejected(f"PLC rejected RUN with reason {status.control.reason}")
        if status.control.result not in (1, 3):
            self._fail("RUN request has no correlated PLC acceptance result")
            raise UploadRejected("PLC status does not confirm this exact RUN request and image")
        keeper = ExecutionLeaseKeeper(
            self._queue_request,
            session_id=self._session_id,
            boot_id=self._boot_id,
            run_id=run_request.run_id,
            latest_nonheartbeat_request_id=run_request.request_id,
            last_request_id=run_request.request_id,
            last_commit_token=run_request.commit_token,
            clock=self._clock,
            request_timeout_ms=round(self._request_timeout_s * 1000),
            max_status_age_ms=self._max_status_age_ms,
            heartbeat_margin_ms=self._heartbeat_margin_ms,
        )
        self._last_request_id = run_request.request_id
        self._last_commit_token = run_request.commit_token
        self._last_nonheartbeat_request_id = run_request.request_id
        self._last_control_generation = status.control.snapshot_generation
        self.execution_lease = keeper
        try:
            keeper.start(status, allow_missing_binding=True)
        except Exception as exc:
            self._fail(str(exc))
            raise
        if keeper.state == ExecutionLeaseState.FAILED:
            self._fail(keeper.error or "Execution lease adoption failed")
            raise UploadRejected(self.error)
        self.state = LiveSessionState.EXECUTING

    def start_run(self, document: dict, status: LiveStatus, *, run_id: int) -> ControlRequest:
        """Queue one RUN only for the exact, already-active compiled image.

        This is a transport-agnostic command path for controlled integration
        tests. The shipped GUI still supplies no writer gate, and this method
        cannot enable one. The PLC must advertise every capability required by
        the image; unknown/stale status or a different active image rejects
        before the injected queue is called.
        """
        if self.state != LiveSessionState.ACTIVE or self.session is None:
            raise UploadRejected("An active owned session is required before RUN")
        if type(run_id) is not int or not 1 <= run_id <= 0xFFFF_FFFF:
            raise UploadRejected("RUN ID must be a nonzero U32")
        if run_id in self._issued_run_ids:
            raise UploadRejected("RUN ID was already used in this session")

        now = self._clock()
        self._validate_active_snapshot(status, now)
        if not status.runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID:
            raise UploadRejected("PLC active program binding is not valid for RUN")
        if (
            self._last_request_id is None
            or self._last_commit_token is None
            or self._last_nonheartbeat_request_id is None
            or self._session_id is None
            or self._boot_id is None
        ):
            raise UploadRejected("Session request sequence is unavailable")
        if status.control.latest_nonheartbeat_request_id != self._last_nonheartbeat_request_id:
            raise UploadRejected("PLC request identity changed outside this session owner")

        draft = analyze_live_draft(document)
        eligibility = evaluate_live_eligibility(
            draft, status, now, max_status_age_ms=self._max_status_age_ms
        )
        if not eligibility.eligible or draft.compiled is None:
            blockers = ", ".join(eligibility.blockers) or "draft_invalid"
            raise UploadRejected(f"Live RUN precheck blocked: {blockers}")
        compiled = draft.compiled
        if (
            status.control.active_revision != compiled.revision
            or status.control.active_crc32 != compiled.image_crc32
            or status.runtime.program_revision != compiled.revision
            or status.runtime.image_crc32 != compiled.image_crc32
        ):
            raise UploadRejected("PLC active image does not exactly match the compiled program")
        try:
            program_state = ProgramState(status.runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state") from exc
        if program_state not in (ProgramState.READY, ProgramState.DONE):
            raise UploadRejected("RUN requires a READY or DONE program; reset/recover first")

        request_id, token = self._next_sequence()
        request = ControlRequest(
            Operation.RUN,
            request_id,
            session_id=self._session_id,
            boot_id=self._boot_id,
            run_id=run_id,
            program_revision=compiled.revision,
            image_crc32=compiled.image_crc32,
            commit_token=token,
        )
        self._issued_run_ids.add(run_id)
        self._run_required_capabilities = eligibility.required_capabilities
        self._run_base_control_generation = status.control.snapshot_generation
        self._run_base_runtime_generation = status.runtime.generation
        self._run_control_accepted = False
        self.last_run_rejection_reason = None
        self.terminal_program_state = None
        self._queue(request, LiveSessionState.WAITING_FOR_RUN_PUBLISH)
        return request

    def request_stop(self, status: LiveStatus) -> ControlRequest:
        """Request one PLC-owned stop and await the monitor's terminal proof.

        FC16 publication or an initial pending acknowledgement is not success;
        the execution lease owner requires correlated STOPPING and ABORTED.
        """
        if self.state != LiveSessionState.EXECUTING or self.execution_lease is None:
            raise UploadRejected("STOP requires an active PLC-owned run")
        try:
            return self.execution_lease.request_stop(status)
        except Exception as exc:
            self._sync_execution_failure()
            if isinstance(exc, UploadRejected):
                raise
            raise UploadRejected(str(exc)) from exc

    def request_pause(self, status: LiveStatus) -> ControlRequest:
        """Pause the existing run at its next instruction boundary."""
        return self._request_execution_control("pause", status)

    def request_resume(self, status: LiveStatus) -> ControlRequest:
        """Resume the same paused run without allocating a new run ID."""
        return self._request_execution_control("resume", status)

    def _request_execution_control(
        self, operation: str, status: LiveStatus
    ) -> ControlRequest:
        if self.state != LiveSessionState.EXECUTING or self.execution_lease is None:
            raise UploadRejected(f"{operation.upper()} requires an active PLC-owned run")
        try:
            method = (
                self.execution_lease.request_pause
                if operation == "pause"
                else self.execution_lease.request_resume
            )
            return method(status)
        except Exception as exc:
            self._sync_execution_failure()
            if isinstance(exc, UploadRejected):
                raise
            raise UploadRejected(str(exc)) from exc

    def request_published(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Forward the exact worker FC16-complete event to the active phase."""
        if self.state == LiveSessionState.ACQUIRING and self._acquirer is not None:
            return self._acquirer.request_published(request, now_monotonic_s=now_monotonic_s)
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            return self.upload.request_published(request, now_monotonic_s=now_monotonic_s)
        if self.state == LiveSessionState.EXECUTING and self.execution_lease is not None:
            return self.execution_lease.request_published(
                request, now_monotonic_s=now_monotonic_s
            )
        if request != self._request or self.state not in (
            LiveSessionState.WAITING_FOR_HEARTBEAT_PUBLISH,
            LiveSessionState.WAITING_FOR_RUN_PUBLISH,
            LiveSessionState.WAITING_FOR_RELEASE_PUBLISH,
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self._published = True
        self._deadline = now + self._request_timeout_s
        if request.operation == Operation.HEARTBEAT:
            self.state = LiveSessionState.WAITING_FOR_HEARTBEAT_ACK
        elif request.operation == Operation.RUN:
            self.state = LiveSessionState.WAITING_FOR_RUN_ACK
        else:
            self.state = LiveSessionState.WAITING_FOR_RELEASE_ACK
        return True

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        """Forward worker rejection; published failures remain uncertain."""
        if self.state == LiveSessionState.ACQUIRING and self._acquirer is not None:
            handled = self._acquirer.request_rejected(request, reason)
            self._sync_acquisition_failure()
            return handled
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            handled = self.upload.request_rejected(request, reason)
            self._sync_upload_failure()
            return handled
        if self.state == LiveSessionState.EXECUTING and self.execution_lease is not None:
            handled = self.execution_lease.request_rejected(request, reason)
            self._sync_execution_failure()
            return handled
        if request != self._request or self.state not in (
            LiveSessionState.WAITING_FOR_HEARTBEAT_PUBLISH,
            LiveSessionState.WAITING_FOR_HEARTBEAT_ACK,
            LiveSessionState.WAITING_FOR_RUN_PUBLISH,
            LiveSessionState.WAITING_FOR_RUN_ACK,
            LiveSessionState.WAITING_FOR_RELEASE_PUBLISH,
            LiveSessionState.WAITING_FOR_RELEASE_ACK,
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

    def status_received(
        self, status: LiveStatus, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Advance acquisition/upload/heartbeat/release from correlated snapshots."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if self.state == LiveSessionState.ACQUIRING and self._acquirer is not None:
            acquired = self._acquirer.status_received(status, now_monotonic_s=now)
            if self._acquirer.state == SessionAcquisitionState.FAILED:
                self._fail(self._acquirer.error or "PLC session acquisition failed")
                return False
            if acquired is None:
                return False
            self.session = acquired
            self._boot_id = acquired.boot_id
            self._session_id = acquired.session_id
            self._last_request_id = acquired.last_nonheartbeat_request_id
            self._last_nonheartbeat_request_id = acquired.last_nonheartbeat_request_id
            self._last_commit_token = acquired.last_heartbeat_token
            self._last_control_generation = status.control.snapshot_generation
            self.state = LiveSessionState.ACTIVE
            self._renew_if_due(status)
            return True
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            advanced = self.upload.status_received(status, now_monotonic_s=now)
            self._sync_upload_failure()
            if self.state == LiveSessionState.FAILED:
                return False
            if self.upload.state == UploadCoordinatorState.COMPLETE:
                assert self.upload.uploader is not None
                self._last_request_id = self.upload.uploader.last_request_id
                self._last_commit_token = self.upload.uploader.last_commit_token
                self._last_nonheartbeat_request_id = status.control.latest_nonheartbeat_request_id
                self._last_control_generation = status.control.snapshot_generation
                self.state = LiveSessionState.ACTIVE
                return True
            return advanced
        if self.state == LiveSessionState.EXECUTING and self.execution_lease is not None:
            handled = self.execution_lease.status_received(status, now_monotonic_s=now)
            self._sync_execution_failure()
            if self.state == LiveSessionState.FAILED:
                return False
            self._last_request_id = self.execution_lease.last_request_id
            self._last_commit_token = self.execution_lease.last_commit_token
            self._last_nonheartbeat_request_id = (
                self.execution_lease.latest_nonheartbeat_request_id
            )
            if self.execution_lease.state == ExecutionLeaseState.COMPLETE:
                self.terminal_program_state = self.execution_lease.terminal_program_state
                self.state = LiveSessionState.ACTIVE
                self._last_control_generation = status.control.snapshot_generation
                return True
            return handled
        if self.state == LiveSessionState.WAITING_FOR_HEARTBEAT_ACK:
            return self._accept_heartbeat(status, now)
        if self.state == LiveSessionState.WAITING_FOR_RUN_ACK:
            return self._accept_run(status, now)
        if self.state == LiveSessionState.WAITING_FOR_RELEASE_ACK:
            return self._accept_release(status, now)
        if self.state == LiveSessionState.ACTIVE:
            try:
                self._validate_active_snapshot(status, now)
            except UploadRejected as exc:
                self._fail(str(exc))
                return False
            if status.control.latest_nonheartbeat_request_id != self._last_nonheartbeat_request_id:
                self._fail("PLC non-heartbeat request changed outside this session owner")
                return False
            self._renew_if_due(status)
            return self.state != LiveSessionState.FAILED
        return False

    def tick(self, *, status: LiveStatus | None = None, now_monotonic_s: float | None = None) -> bool:
        """Check bounded waits and renew only from a fresh caller-provided snapshot."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if self.state == LiveSessionState.ACQUIRING and self._acquirer is not None:
            expired = self._acquirer.tick(now_monotonic_s=now)
            self._sync_acquisition_failure()
            return expired
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            expired = self.upload.tick(now_monotonic_s=now)
            self._sync_upload_failure()
            return expired
        if self.state == LiveSessionState.EXECUTING and self.execution_lease is not None:
            expired = self.execution_lease.tick(
                status=status, now_monotonic_s=now
            )
            self._sync_execution_failure()
            if self.state == LiveSessionState.FAILED:
                return expired
            self._last_request_id = self.execution_lease.last_request_id
            self._last_commit_token = self.execution_lease.last_commit_token
            self._last_nonheartbeat_request_id = (
                self.execution_lease.latest_nonheartbeat_request_id
            )
            if self.execution_lease.state == ExecutionLeaseState.COMPLETE:
                self.terminal_program_state = self.execution_lease.terminal_program_state
                self.state = LiveSessionState.ACTIVE
                return True
            return expired
        if self.state in (
            LiveSessionState.WAITING_FOR_HEARTBEAT_PUBLISH,
            LiveSessionState.WAITING_FOR_HEARTBEAT_ACK,
            LiveSessionState.WAITING_FOR_RUN_PUBLISH,
            LiveSessionState.WAITING_FOR_RUN_ACK,
            LiveSessionState.WAITING_FOR_RELEASE_PUBLISH,
            LiveSessionState.WAITING_FOR_RELEASE_ACK,
        ):
            if self._deadline is not None and now >= self._deadline:
                request_id = self._request.request_id if self._request is not None else "?"
                operation = self._request.operation.name if self._request is not None else "session"
                uncertainty = "ownership is uncertain and " if self._published else ""
                self._fail(f"{operation} request {request_id} timed out; {uncertainty}no retry was sent")
                return True
            return False
        if self.state == LiveSessionState.ACTIVE and status is not None:
            previous = self.state
            self.status_received(status, now_monotonic_s=now)
            return previous != self.state or self.state == LiveSessionState.WAITING_FOR_HEARTBEAT_PUBLISH
        return False

    def release(self, status: LiveStatus) -> ControlRequest:
        """Explicitly release an idle session; never release during upload/run."""
        if self.state != LiveSessionState.ACTIVE:
            raise UploadRejected("Session release requires an active, idle lifecycle")
        now = self._clock()
        self._validate_active_snapshot(status, now)
        if status.control.latest_nonheartbeat_request_id != self._last_nonheartbeat_request_id:
            raise UploadRejected("Cannot release: PLC request identity changed outside this lifecycle")
        return self._queue_release()

    def abort(self, reason: str = "Live session lifecycle canceled by caller") -> None:
        """Stop local progression only; never infer whether a request reached PLC."""
        if self.state == LiveSessionState.UPLOADING and self.upload is not None:
            self.upload.abort(reason)
        if self.state not in (LiveSessionState.RELEASED, LiveSessionState.FAILED):
            self._fail(reason)

    def _renew_if_due(self, status: LiveStatus) -> None:
        if status.control.lease_remaining_ms <= self._heartbeat_margin_ms:
            try:
                self._queue_heartbeat()
            except UploadRejected as exc:
                self._fail(str(exc))

    def _queue_heartbeat(self) -> None:
        request_id, token = self._next_sequence()
        assert self._session_id is not None and self._boot_id is not None
        request = ControlRequest(
            Operation.HEARTBEAT,
            request_id,
            session_id=self._session_id,
            boot_id=self._boot_id,
            commit_token=token,
        )
        self._queue(request, LiveSessionState.WAITING_FOR_HEARTBEAT_PUBLISH)

    def _queue_release(self) -> ControlRequest:
        request_id, token = self._next_sequence()
        assert self._session_id is not None and self._boot_id is not None
        request = ControlRequest(
            Operation.RELEASE_SESSION,
            request_id,
            session_id=self._session_id,
            boot_id=self._boot_id,
            commit_token=token,
        )
        self._queue(request, LiveSessionState.WAITING_FOR_RELEASE_PUBLISH)
        return request

    def _next_sequence(self) -> tuple[int, int]:
        if self._last_request_id is None or self._last_commit_token is None:
            raise UploadRejected("Session request sequence is unavailable")
        if self._last_request_id >= 0xFFFF_FFFF or self._last_commit_token >= 0xFFFF:
            self._fail("Session request/token sequence exhausted; reacquire a new session")
            raise UploadRejected(self.error)
        self._last_request_id += 1
        self._last_commit_token += 1
        return self._last_request_id, self._last_commit_token

    def _accept_heartbeat(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or not self._published:
            return False
        try:
            self._validate_active_snapshot(status, now)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        generation = status.control.snapshot_generation
        if generation == self._last_control_generation:
            return False
        self._last_control_generation = generation
        if status.control.latest_nonheartbeat_request_id != self._last_nonheartbeat_request_id:
            self._fail("PLC non-heartbeat request changed during session heartbeat")
            return False
        if status.control.heartbeat_token != request.commit_token:
            return False
        self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self._request = None
        self._published = False
        self._deadline = None
        self.state = LiveSessionState.ACTIVE
        return True

    def _accept_run(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or not self._published:
            return False
        try:
            program_state = self._validate_run_snapshot(status, now, request)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False

        base_control_generation = self._run_base_control_generation
        base_runtime_generation = self._run_base_runtime_generation
        if base_control_generation is None or base_runtime_generation is None:
            self._fail("RUN status generation baseline is unavailable")
            return False
        control_generation = status.control.snapshot_generation
        runtime_generation = status.runtime.generation
        if (
            control_generation < base_control_generation
            or runtime_generation < base_runtime_generation
        ):
            self._fail("PLC status generation rolled back while confirming RUN")
            return False
        if status.control.latest_nonheartbeat_request_id > request.request_id:
            self._fail("PLC request identity advanced past the pending RUN")
            return False
        if status.control.latest_nonheartbeat_request_id < request.request_id:
            if program_state in (
                ProgramState.RUNNING,
                ProgramState.PAUSING,
                ProgramState.PAUSED,
                ProgramState.STOPPING,
                ProgramState.FAULT,
            ) and status.runtime.run_id != request.run_id:
                self._fail("A different PLC run became active while RUN was pending")
            return False

        if control_generation > base_control_generation:
            if status.control.result == 2:
                if (
                    program_state not in _QUIESCENT_STATES
                    or status.runtime.run_id == request.run_id
                    or status.control.command_owner != 0
                    or status.runtime.command_owner != 0
                ):
                    self._fail("PLC RUN rejection conflicts with runtime/owner state")
                    return False
                try:
                    self._validate_active_snapshot(status, now)
                except UploadRejected as exc:
                    self._fail(str(exc))
                    return False
                self._consume_run_sequence(request, status)
                self.last_run_rejection_reason = status.control.reason
                self._clear_run_wait()
                self.state = LiveSessionState.ACTIVE
                return True
            if status.control.result in (1, 3):
                self._run_control_accepted = True

        if not self._run_control_accepted:
            return False
        if runtime_generation <= base_runtime_generation:
            return False

        runtime = status.runtime
        if runtime.run_id != request.run_id:
            if program_state in _QUIESCENT_STATES and runtime.command_owner == 0:
                # The control and runtime windows are published separately;
                # keep waiting for the runtime window to show this exact run.
                return False
            self._fail("PLC runtime does not match the accepted RUN identity")
            return False

        if program_state in (
            ProgramState.RUNNING,
            ProgramState.PAUSING,
            ProgramState.PAUSED,
            ProgramState.STOPPING,
        ):
            if status.control.command_owner != 2 or runtime.command_owner != 2:
                if status.control.command_owner == 0 or runtime.command_owner == 0:
                    # The two guarded windows can publish on different PLC
                    # cycles. Do not begin execution lease traffic until both
                    # independently confirm AUTO ownership.
                    return False
                self._fail("PLC AUTO command ownership was not confirmed for RUN")
                return False
            self._consume_run_sequence(request, status)
            self._clear_run_wait()
            keeper = ExecutionLeaseKeeper(
                self._queue_request,
                session_id=self._session_id,
                boot_id=self._boot_id,
                run_id=request.run_id,
                latest_nonheartbeat_request_id=request.request_id,
                last_request_id=request.request_id,
                last_commit_token=request.commit_token,
                clock=self._clock,
                request_timeout_ms=round(self._request_timeout_s * 1000),
                max_status_age_ms=self._max_status_age_ms,
                heartbeat_margin_ms=self._heartbeat_margin_ms,
            )
            self.execution_lease = keeper
            self.state = LiveSessionState.EXECUTING
            try:
                keeper.start(status, allow_missing_binding=True)
            except Exception as exc:
                self._fail(str(exc))
                return False
            if keeper.state == ExecutionLeaseState.FAILED:
                self._fail(keeper.error or "Execution lease start failed")
                return False
            return True

        if program_state in (ProgramState.DONE, ProgramState.ABORTED, ProgramState.FAULT):
            self._consume_run_sequence(request, status)
            self._clear_run_wait()
            if (
                program_state != ProgramState.FAULT
                and not status.runtime.flags & RUNTIME_FLAG_PROGRAM_BINDING_VALID
            ):
                self._fail("PLC RUN reached a terminal state without valid program binding")
                return False
            self.terminal_program_state = program_state
            if program_state == ProgramState.FAULT:
                self._fail("PLC accepted RUN but the correlated program entered FAULT")
                return False
            self.state = LiveSessionState.ACTIVE
            return True

        # A matching RUN ID can be published before the sequencer transitions
        # READY to RUNNING. Stay bounded by the original request deadline.
        if program_state in (ProgramState.EMPTY, ProgramState.READY):
            return False
        self._fail("PLC reported an unsupported state while confirming RUN")
        return False

    def _validate_run_snapshot(
        self, status: LiveStatus, now: float, request: ControlRequest
    ) -> ProgramState:
        control = status.control
        runtime = status.runtime
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        snapshot_age_ms = status.snapshot_age_ms(now)
        if (
            not math.isfinite(transport_age_ms)
            or not 0 <= transport_age_ms <= self._max_status_age_ms
            or not math.isfinite(snapshot_age_ms)
            or not 0 <= snapshot_age_ms <= self._max_status_age_ms
        ):
            raise UploadRejected("PLC RUN status became stale")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC RUN status is incoherent")
        if (
            control.boot_id != self._boot_id
            or runtime.boot_id != self._boot_id
            or control.session_id != self._session_id
            or runtime.session_id != self._session_id
            or control.active_revision != request.program_revision
            or runtime.program_revision != request.program_revision
            or control.active_crc32 != request.image_crc32
            or runtime.image_crc32 != request.image_crc32
        ):
            raise UploadRejected("PLC session or active-image identity changed while confirming RUN")
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC session lease expired while confirming RUN")
        if control.capabilities & self._run_required_capabilities != self._run_required_capabilities:
            raise UploadRejected("PLC required capability bits disappeared while confirming RUN")
        if control.upload_state == 1:
            raise UploadRejected("PLC began another upload while confirming RUN")
        if control.command_owner not in (0, 2) or runtime.command_owner not in (0, 2):
            raise UploadRejected("PLC command owner changed to an unsupported owner during RUN")
        try:
            return ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state during RUN") from exc

    def _consume_run_sequence(self, request: ControlRequest, status: LiveStatus) -> None:
        self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self._last_nonheartbeat_request_id = request.request_id
        self._last_control_generation = status.control.snapshot_generation

    def _clear_run_wait(self) -> None:
        self._request = None
        self._published = False
        self._deadline = None
        self._run_control_accepted = False
        self._run_base_control_generation = None
        self._run_base_runtime_generation = None

    def _accept_release(self, status: LiveStatus, now: float) -> bool:
        request = self._request
        if request is None or not self._published:
            return False
        try:
            self._validate_active_snapshot(status, now, allow_released=True)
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
        if control.result in (0, 3):
            return False
        if control.result != 1:
            self._fail(f"PLC rejected RELEASE_SESSION with reason {control.reason}")
            return False
        if control.session_id != 0 or status.runtime.session_id != 0 or control.lease_remaining_ms != 0:
            # Control and runtime are separate guarded windows. A matching
            # accepted RELEASE may become visible in one before the other;
            # wait for convergence, but never claim release early.
            allowed_ids = {0, self._session_id}
            if control.session_id not in allowed_ids or status.runtime.session_id not in allowed_ids:
                self._fail("PLC RELEASE_SESSION changed to an unexpected session identity")
            return False
        self._last_request_id = request.request_id
        self._last_nonheartbeat_request_id = request.request_id
        self._last_commit_token = request.commit_token
        self.session = None
        self._request = None
        self._published = False
        self._deadline = None
        self.state = LiveSessionState.RELEASED
        return True

    def _validate_active_snapshot(
        self, status: LiveStatus, now: float, *, allow_released: bool = False
    ) -> None:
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
            raise UploadRejected("PLC status became stale during active session")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC active-session snapshot is incoherent")
        if (
            self._boot_id is None
            or control.boot_id != self._boot_id
            or runtime.boot_id != self._boot_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/program identity changed during session")
        if allow_released:
            session_ids_ok = control.session_id in (0, self._session_id) and runtime.session_id in (
                0,
                self._session_id,
            )
        else:
            session_ids_ok = (
                control.session_id == self._session_id
                and runtime.session_id == self._session_id
            )
        if not session_ids_ok:
            raise UploadRejected("PLC control/runtime session identity changed")
        if not allow_released and control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC session lease expired")
        if control.capabilities == 0:
            raise UploadRejected("PLC live-control capabilities disappeared")
        if (control.result == 3 and not allow_released) or control.upload_state == 1:
            raise UploadRejected("PLC has a pending operation/upload outside this lifecycle")
        try:
            state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state") from exc
        if state not in _QUIESCENT_STATES:
            raise UploadRejected("PLC program is not idle for this session operation")
        if runtime.error or runtime.controller_fault_word:
            raise UploadRejected("PLC reports a controller fault")
        if control.command_owner != 0 or runtime.command_owner != 0:
            raise UploadRejected("PLC command owner is not NONE")

    def _queue(self, request: ControlRequest, state: LiveSessionState) -> None:
        self._request = request
        self._published = False
        self._deadline = self._clock() + self._request_timeout_s
        self.state = state
        try:
            accepted = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - injected transport boundary
            self._fail(f"Could not queue {request.operation.name}: {exc}")
            raise UploadRejected(self.error) from exc
        if not accepted:
            self._fail(f"Worker did not accept {request.operation.name}")
            raise UploadRejected(self.error)

    def _sync_acquisition_failure(self) -> None:
        if self._acquirer is not None and self._acquirer.state == SessionAcquisitionState.FAILED:
            self._fail(self._acquirer.error or "PLC session acquisition failed")

    def _sync_upload_failure(self) -> None:
        if self.upload is not None and self.upload.state == UploadCoordinatorState.FAILED:
            self._fail(self.upload.error or "PLC upload failed")

    def _sync_execution_failure(self) -> None:
        if (
            self.execution_lease is not None
            and self.execution_lease.state == ExecutionLeaseState.FAILED
        ):
            self._fail(self.execution_lease.error or "PLC execution lease failed")

    def _fail(self, reason: str) -> None:
        self.error = reason
        self._request = None
        self._published = False
        self._deadline = None
        self.state = LiveSessionState.FAILED
