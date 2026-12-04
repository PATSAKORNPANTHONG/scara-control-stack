"""Fail-closed PLC control-session acquisition for an injected transport."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from .live_monitor import LiveStatus
from .protocol import ControlRequest, Operation, ProgramState
from .upload import UploadRejected

MAX_SESSION_STATUS_AGE_MS = 1500
SESSION_REQUEST_TIMEOUT_MS = 5000
_QUIESCENT_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}


class SessionAcquisitionState(Enum):
    IDLE = "idle"
    WAITING_FOR_PUBLISH = "waiting_for_publish"
    WAITING_FOR_ACK = "waiting_for_ack"
    ACTIVE = "active"
    FAILED = "failed"


@dataclass(frozen=True)
class AcquiredSession:
    boot_id: int
    session_id: int
    last_nonheartbeat_request_id: int
    last_heartbeat_token: int


class SessionAcquirer:
    """Acquire one PLC session; no transport is opened and no retry is sent.

    Acquisition is deliberately separate from upload or execution. A caller
    must pass a fresh read-only snapshot and supply an explicit session ID,
    then forward the worker's FC16-published signal and later snapshots.
    """

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_ms: int = SESSION_REQUEST_TIMEOUT_MS,
        max_status_age_ms: int = MAX_SESSION_STATUS_AGE_MS,
    ) -> None:
        if not callable(queue_request):
            raise TypeError("queue_request must be callable")
        if not 100 <= request_timeout_ms <= 30000:
            raise ValueError("Request timeout must be 100..30000 ms")
        if not 100 <= max_status_age_ms <= 10000:
            raise ValueError("Maximum status age must be 100..10000 ms")
        self._queue_request = queue_request
        self._clock = clock
        self._request_timeout_s = request_timeout_ms / 1000.0
        self._max_status_age_ms = max_status_age_ms
        self.state = SessionAcquisitionState.IDLE
        self.error: str | None = None
        self.request: ControlRequest | None = None
        self.session: AcquiredSession | None = None
        self._published = False
        self._deadline: float | None = None
        self._last_control_generation: int | None = None
        self._expected_boot_id: int | None = None
        self._candidate_session_id: int | None = None

    def start(self, status: LiveStatus, *, session_id: int) -> ControlRequest:
        """Validate an idle/unowned PLC and queue HELLO once."""
        if self.state != SessionAcquisitionState.IDLE:
            raise RuntimeError("Session acquisition can be started only once")
        now = self._clock()
        self._validate_snapshot(status, now, allow_active=False)
        if type(session_id) is not int or not 1 <= session_id <= 0xFFFF_FFFF:
            raise UploadRejected("Session ID must be a nonzero U32")
        control = status.control
        request_id = control.latest_nonheartbeat_request_id + 1
        if request_id > 0xFFFF_FFFF:
            raise UploadRejected("Request ID exhausted; restart the PLC before acquiring a session")
        self._last_control_generation = control.snapshot_generation
        self._expected_boot_id = control.boot_id
        self._candidate_session_id = session_id
        request = ControlRequest(
            Operation.HELLO,
            request_id,
            session_id=session_id,
            boot_id=0,
            commit_token=1,
        )
        self._queue(request)
        return request

    def request_published(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Mark only the exact HELLO after its FC16 write completed."""
        if request != self.request or self.state != SessionAcquisitionState.WAITING_FOR_PUBLISH:
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self._published = True
        self._deadline = now + self._request_timeout_s
        self.state = SessionAcquisitionState.WAITING_FOR_ACK
        return True

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        """Fail without replay if the worker discards the HELLO."""
        if request != self.request or self.state not in (
            SessionAcquisitionState.WAITING_FOR_PUBLISH,
            SessionAcquisitionState.WAITING_FOR_ACK,
        ):
            return False
        if self._published:
            self._fail(
                f"HELLO request {request.request_id} outcome is uncertain after publication: "
                f"{reason}; no retry was sent"
            )
        else:
            self._fail(f"Worker rejected HELLO request {request.request_id} before publication: {reason}")
        return True

    def status_received(
        self, status: LiveStatus, *, now_monotonic_s: float | None = None
    ) -> AcquiredSession | None:
        """Return a session only after a fresh, exact, accepted HELLO result."""
        if self.state not in (
            SessionAcquisitionState.WAITING_FOR_PUBLISH,
            SessionAcquisitionState.WAITING_FOR_ACK,
        ):
            return None
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self.tick(now_monotonic_s=now)
        if self.state == SessionAcquisitionState.FAILED:
            return None
        try:
            self._validate_snapshot(status, now, allow_active=True)
        except UploadRejected as exc:
            self._fail(str(exc))
            return None
        control = status.control
        generation = control.snapshot_generation
        if generation == self._last_control_generation:
            return None
        self._last_control_generation = generation
        if not self._published or self.request is None:
            return None
        if control.latest_nonheartbeat_request_id != self.request.request_id:
            return None
        if control.result == 3 or control.result == 0:
            return None
        if control.result != 1:
            self._fail(f"PLC rejected HELLO with reason {control.reason}")
            return None
        if (
            control.session_id != self._candidate_session_id
            or status.runtime.session_id != self._candidate_session_id
            or control.boot_id != self._expected_boot_id
            or status.runtime.boot_id != self._expected_boot_id
            or control.lease_remaining_ms <= 0
        ):
            # A control result may publish before the runtime window catches
            # up (or the separately read runtime window may lead it). Keep
            # waiting only while the pair is still {none, our candidate}.
            if {
                control.session_id,
                status.runtime.session_id,
            } == {0, self._candidate_session_id}:
                return None
            self._fail("PLC HELLO result does not establish the requested session identity")
            return None
        self.session = AcquiredSession(
            boot_id=control.boot_id,
            session_id=control.session_id,
            last_nonheartbeat_request_id=control.latest_nonheartbeat_request_id,
            last_heartbeat_token=control.heartbeat_token,
        )
        self.request = None
        self._deadline = None
        self.state = SessionAcquisitionState.ACTIVE
        return self.session

    def tick(self, *, now_monotonic_s: float | None = None) -> bool:
        """Timeout HELLO without retry; a lost response is an uncertain lease."""
        if self._deadline is None or self.state not in (
            SessionAcquisitionState.WAITING_FOR_PUBLISH,
            SessionAcquisitionState.WAITING_FOR_ACK,
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if now < self._deadline:
            return False
        request_id = self.request.request_id if self.request is not None else "?"
        self._fail(f"HELLO request {request_id} timed out; session ownership is uncertain and no retry was sent")
        return True

    def _validate_snapshot(self, status: LiveStatus, now: float, *, allow_active: bool) -> None:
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
            raise UploadRejected("PLC status became stale during HELLO")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC returned an incoherent HELLO status snapshot")
        if (
            control.boot_id == 0
            or control.boot_id != runtime.boot_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/program identity is inconsistent during HELLO")
        if self._expected_boot_id is not None and control.boot_id != self._expected_boot_id:
            raise UploadRejected("PLC rebooted during HELLO")
        if not control.capabilities:
            raise UploadRejected("PLC has not advertised coherent live-control capabilities")
        if (
            (control.max_instructions, control.instruction_words, control.max_chunk_words)
            != (256, 24, 120)
        ):
            raise UploadRejected("PLC control protocol geometry is incompatible")
        if control.result == 3 or control.upload_state == 1:
            raise UploadRejected("PLC already has a pending operation or upload")
        if (control.staging_upload_id or control.next_chunk_index or control.received_words) and not allow_active:
            raise UploadRejected("PLC reports stale staged-upload state; reconcile before HELLO")
        if allow_active:
            if self._candidate_session_id is not None and control.session_id not in (0, self._candidate_session_id):
                raise UploadRejected("Another PLC session became active during HELLO")
        elif control.session_id != 0 or runtime.session_id != 0 or control.lease_remaining_ms != 0:
            raise UploadRejected("PLC already has an active control session")
        if control.session_id != runtime.session_id and not (
            allow_active
            and {control.session_id, runtime.session_id}
            == {0, self._candidate_session_id}
        ):
            raise UploadRejected("Control/runtime session identities disagree during HELLO")
        try:
            state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state during HELLO") from exc
        if state not in _QUIESCENT_STATES:
            raise UploadRejected("PLC program is not idle for session acquisition")
        if runtime.error or runtime.controller_fault_word:
            raise UploadRejected("PLC reports a controller fault during HELLO")
        if control.command_owner != 0 or runtime.command_owner != 0:
            raise UploadRejected("PLC command owner is not NONE during HELLO")

    def _queue(self, request: ControlRequest) -> None:
        self.request = request
        self._published = False
        self._deadline = self._clock() + self._request_timeout_s
        self.state = SessionAcquisitionState.WAITING_FOR_PUBLISH
        try:
            accepted = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - injected transport boundary
            self._fail(f"Could not queue HELLO request: {exc}")
            raise UploadRejected(self.error) from exc
        if not accepted:
            self._fail("Worker did not accept the HELLO request")
            raise UploadRejected(self.error)

    def _fail(self, reason: str) -> None:
        self.error = reason
        self.request = None
        self._published = False
        self._deadline = None
        self.state = SessionAcquisitionState.FAILED
