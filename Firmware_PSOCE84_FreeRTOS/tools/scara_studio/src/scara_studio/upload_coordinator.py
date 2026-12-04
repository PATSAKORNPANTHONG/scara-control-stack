"""Coordinate gated upload writes with correlated, fresh PLC acknowledgements.

The coordinator has no transport of its own. A caller supplies the worker's
queue method and forwards its published/rejected/status signals. It never
retries or replays a request after an uncertain result.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum

from .live_eligibility import analyze_live_draft, evaluate_live_eligibility
from .live_monitor import LiveStatus
from .protocol import ControlRequest, Operation, ProgramState, required_capabilities
from .upload import ProgramUploader, UploadRejected, UploadState

MAX_ACK_AGE_MS = 1500
DEFAULT_REQUEST_TIMEOUT_MS = 5000
_QUIESCENT_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}


class UploadCoordinatorState(Enum):
    IDLE = "idle"
    WAITING_FOR_PUBLISH = "waiting_for_publish"
    WAITING_FOR_ACK = "waiting_for_ack"
    COMPLETE = "complete"
    FAILED = "failed"


class CorrelatedUploadCoordinator:
    """Send one upload request at a time and advance only on fresh PLC ACKs."""

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_ms: int = DEFAULT_REQUEST_TIMEOUT_MS,
        max_status_age_ms: int = MAX_ACK_AGE_MS,
        heartbeat_margin_ms: int = 500,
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
        self.state = UploadCoordinatorState.IDLE
        self.error: str | None = None
        self.uploader: ProgramUploader | None = None
        self.pending_request: ControlRequest | None = None
        self._pending_kind: str | None = None
        self._pending_published = False
        self._deadline: float | None = None
        self._last_control_generation: int | None = None
        self._boot_id: int | None = None
        self._session_id: int | None = None
        self._required_capabilities = 0
        self._calibration_fingerprint: int | None = None
        self._tool_fingerprint: int | None = None

    def start(
        self,
        document: dict,
        status: LiveStatus,
        upload_id: int,
        *,
        last_request_id: int | None = None,
        last_commit_token: int | None = None,
    ) -> None:
        """Validate live eligibility, create the uploader, and queue BEGIN.

        The optional sequence values let a session owner include prior
        HEARTBEAT requests, whose request IDs are not exposed in the PLC's
        latest-nonheartbeat result field.
        """
        if self.state != UploadCoordinatorState.IDLE:
            raise RuntimeError("Upload coordinator can be started only once")
        now = self._clock()
        draft = analyze_live_draft(document)
        report = evaluate_live_eligibility(draft, status, now)
        if not report.eligible:
            raise UploadRejected("Live upload precheck blocked: " + ", ".join(report.blockers))
        assert draft.compiled is not None
        control = status.control
        if last_request_id is None:
            last_request_id = control.latest_nonheartbeat_request_id
        if last_commit_token is None:
            last_commit_token = control.heartbeat_token
        if type(last_request_id) is not int or not 0 <= last_request_id <= 0xFFFF_FFFF:
            raise UploadRejected("Last session request ID is outside U32 range")
        if type(last_commit_token) is not int or not 0 <= last_commit_token <= 0xFFFF:
            raise UploadRejected("Last session commit token is outside WORD range")
        binding = draft.compiled.machine_binding
        assert binding is not None
        self._boot_id = control.boot_id
        self._session_id = control.session_id
        self._required_capabilities = required_capabilities(draft.compiled.image)
        self._calibration_fingerprint = int(binding.calibration_fingerprint, 16)
        self._tool_fingerprint = int(binding.tool_fingerprint, 16)
        self._last_control_generation = control.snapshot_generation
        self.uploader = ProgramUploader(
            session_id=control.session_id,
            boot_id=control.boot_id,
            last_request_id=last_request_id,
            last_commit_token=last_commit_token,
            capabilities=control.capabilities,
            max_instructions=control.max_instructions,
            instruction_words=control.instruction_words,
            max_chunk_words=control.max_chunk_words,
            calibration_fingerprint=control.calibration_fingerprint,
            tool_fingerprint=control.tool_fingerprint,
        )
        try:
            request = self.uploader.start(document, upload_id)
        except Exception as exc:
            self._fail(str(exc))
            raise
        self._queue(request)

    def request_published(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Accept the worker's FC16-completed signal for the exact pending request."""
        if request != self.pending_request or self.state != UploadCoordinatorState.WAITING_FOR_PUBLISH:
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self._pending_published = True
        self.state = UploadCoordinatorState.WAITING_FOR_ACK
        self._deadline = now + self._request_timeout_s
        return True

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        """Fail closed if the worker rejects this pending request before publication."""
        if request != self.pending_request or self.state not in (
            UploadCoordinatorState.WAITING_FOR_PUBLISH,
            UploadCoordinatorState.WAITING_FOR_ACK,
        ):
            return False
        if self._pending_published:
            self._fail(
                f"Upload request {request.request_id} outcome is uncertain after publication: "
                f"{reason}; no retry was sent"
            )
        else:
            self._fail(
                f"Worker rejected upload request {request.request_id} before publication: {reason}"
            )
        return True

    def status_received(
        self, status: LiveStatus, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Consume a new coherent snapshot; return True only when it advances upload."""
        if self.state not in (
            UploadCoordinatorState.WAITING_FOR_PUBLISH,
            UploadCoordinatorState.WAITING_FOR_ACK,
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        self.tick(now_monotonic_s=now)
        if self.state == UploadCoordinatorState.FAILED:
            return False
        try:
            self._validate_status(status, now)
        except UploadRejected as exc:
            self._fail(str(exc))
            return False
        control_generation = status.control.snapshot_generation
        if control_generation == self._last_control_generation:
            return False
        # Control-result publication is the ACK freshness clock. Runtime
        # telemetry can advance independently, so it must not suppress a new
        # correlated upload result (or make a repeated result look new).
        self._last_control_generation = control_generation
        if not self._pending_published or self.uploader is None:
            return False
        pending = self.pending_request
        if pending is None:
            self._fail("Coordinator lost its pending request")
            return False
        control = status.control
        if self._pending_kind == "heartbeat":
            if control.heartbeat_token != pending.commit_token:
                return False
            try:
                next_request = self.uploader.next_request()
            except (UploadRejected, RuntimeError, ValueError) as exc:
                self._fail(str(exc))
                return False
            self._queue(next_request)
            return True
        # A status update from another operation or an unfinished request must
        # never acknowledge the upload request that is currently in flight.
        if control.completed_request_id != pending.request_id or control.result in (0, 3):
            return False
        try:
            next_request = self.uploader.accept_result(control, defer_next=True)
        except (UploadRejected, RuntimeError, ValueError) as exc:
            self._fail(str(exc))
            return False
        if self.uploader.state == UploadState.COMPLETE:
            self.pending_request = None
            self._pending_kind = None
            self._deadline = None
            self.state = UploadCoordinatorState.COMPLETE
            return True
        if self.uploader.state == UploadState.BETWEEN_REQUESTS:
            try:
                if control.lease_remaining_ms <= self._heartbeat_margin_ms:
                    next_request = self.uploader.make_heartbeat_request()
                else:
                    next_request = self.uploader.next_request()
            except (UploadRejected, RuntimeError, ValueError) as exc:
                self._fail(str(exc))
                return False
        if next_request is None:
            return False
        self._queue(next_request)
        return True

    def tick(self, *, now_monotonic_s: float | None = None) -> bool:
        """Apply the request deadline; a timeout never triggers a blind retry."""
        if self._deadline is None or self.state not in (
            UploadCoordinatorState.WAITING_FOR_PUBLISH,
            UploadCoordinatorState.WAITING_FOR_ACK,
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if now < self._deadline:
            return False
        request_id = self.pending_request.request_id if self.pending_request is not None else "?"
        self._fail(f"Upload request {request_id} timed out; no retry was sent")
        return True

    def abort(self, reason: str = "Upload canceled by caller") -> None:
        """Stop local progression without guessing whether a PLC write arrived."""
        if self.state in (UploadCoordinatorState.WAITING_FOR_PUBLISH, UploadCoordinatorState.WAITING_FOR_ACK):
            self._fail(reason)

    def _queue(self, request: ControlRequest) -> None:
        self.pending_request = request
        self._pending_kind = "heartbeat" if request.operation == Operation.HEARTBEAT else "upload"
        self._pending_published = False
        self._deadline = self._clock() + self._request_timeout_s
        self.state = UploadCoordinatorState.WAITING_FOR_PUBLISH
        try:
            accepted = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - integration callback boundary
            self._fail(f"Could not queue upload request: {exc}")
            raise UploadRejected(self.error) from exc
        if not accepted:
            self._fail("Worker did not accept the upload request")
            raise UploadRejected(self.error)

    def _validate_status(self, status: LiveStatus, now: float) -> None:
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
            raise UploadRejected("PLC status became stale during upload")
        if (
            control.snapshot_generation is None
            or control.snapshot_generation <= 0
            or control.snapshot_generation & 1
            or runtime.generation <= 0
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC returned an incoherent status snapshot")
        if (
            control.boot_id != self._boot_id
            or runtime.boot_id != self._boot_id
            or control.session_id != self._session_id
            or runtime.session_id != self._session_id
            or control.active_revision != runtime.program_revision
            or control.active_crc32 != runtime.image_crc32
        ):
            raise UploadRejected("PLC boot/session/program identity changed during upload")
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC control session lease expired during upload")
        if (control.capabilities & self._required_capabilities) != self._required_capabilities:
            raise UploadRejected("PLC lost a required upload capability")
        if (
            control.calibration_fingerprint != self._calibration_fingerprint
            or runtime.calibration_fingerprint != self._calibration_fingerprint
            or control.tool_fingerprint != self._tool_fingerprint
            or runtime.tool_fingerprint != self._tool_fingerprint
        ):
            raise UploadRejected("PLC calibration/tool binding changed during upload")
        try:
            program_state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state") from exc
        if program_state not in _QUIESCENT_STATES:
            raise UploadRejected("PLC program became busy during upload")
        if runtime.error or runtime.controller_fault_word:
            raise UploadRejected("PLC reported a controller fault during upload")
        if control.command_owner != 0 or runtime.command_owner != 0:
            raise UploadRejected("PLC command ownership changed during upload")

    def _fail(self, reason: str) -> None:
        self.error = reason
        self.pending_request = None
        self._pending_kind = None
        self._pending_published = False
        self._deadline = None
        self.state = UploadCoordinatorState.FAILED
