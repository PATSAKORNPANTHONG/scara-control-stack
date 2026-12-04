"""Correlated, fail-closed owner for one retained-settings transaction.

The coordinator operates only on caller-supplied snapshots and an injected
queue callback. It opens no transport and never retries a published request.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from enum import Enum

from .live_monitor import LiveStatus
from .parameters import SettingsCandidate, SettingsSnapshot
from .protocol import CAP_RETAINED_SETTINGS, ControlRequest, Operation, ProgramState, crc32_words
from .upload import UploadRejected

MAX_SETTINGS_STATUS_AGE_MS = 1500
SETTINGS_REQUEST_TIMEOUT_MS = 5000
SETTINGS_SNAPSHOT_MAX_AGE_MS = 1500
_QUIESCENT_STATES = {
    ProgramState.EMPTY,
    ProgramState.READY,
    ProgramState.DONE,
    ProgramState.ABORTED,
}


class SettingsCommitState(Enum):
    IDLE = "idle"
    WAITING_FOR_HELLO_PUBLISH = "waiting_for_hello_publish"
    WAITING_FOR_HELLO_ACK = "waiting_for_hello_ack"
    WAITING_FOR_PREPARE_PUBLISH = "waiting_for_prepare_publish"
    WAITING_FOR_PREPARE_ACK = "waiting_for_prepare_ack"
    WAITING_FOR_COMMIT_PUBLISH = "waiting_for_commit_publish"
    WAITING_FOR_COMMIT_ACK = "waiting_for_commit_ack"
    WAITING_FOR_READBACK = "waiting_for_readback"
    WAITING_FOR_RELEASE_PUBLISH = "waiting_for_release_publish"
    WAITING_FOR_RELEASE_ACK = "waiting_for_release_ack"
    WAITING_FOR_HEARTBEAT_ACK = "waiting_for_heartbeat_ack"
    COMPLETE = "complete"
    FAILED = "failed"
    UNCERTAIN = "uncertain"


class SettingsCommitCoordinator:
    """Own HELLO → PREPARE → COMMIT → readback → RELEASE for one candidate."""

    def __init__(
        self,
        queue_request: Callable[[ControlRequest], bool],
        *,
        clock: Callable[[], float] = time.monotonic,
        request_timeout_ms: int = SETTINGS_REQUEST_TIMEOUT_MS,
        max_status_age_ms: int = MAX_SETTINGS_STATUS_AGE_MS,
        heartbeat_margin_ms: int = 650,
    ) -> None:
        if not callable(queue_request):
            raise TypeError("queue_request must be callable")
        if not 100 <= request_timeout_ms <= 30000:
            raise ValueError("Request timeout must be 100..30000 ms")
        if not 100 <= max_status_age_ms <= 10000:
            raise ValueError("Maximum status age must be 100..10000 ms")
        if not 100 <= heartbeat_margin_ms < 1000:
            raise ValueError("Heartbeat margin must be 100..999 ms")
        self._queue_request = queue_request
        self._clock = clock
        self._request_timeout_s = request_timeout_ms / 1000.0
        self._max_status_age_ms = max_status_age_ms
        self._heartbeat_margin_ms = heartbeat_margin_ms
        self.state = SettingsCommitState.IDLE
        self.error: str | None = None
        self.request: ControlRequest | None = None
        self._started = False
        self._published = False
        self._deadline: float | None = None
        self._heartbeat_request: ControlRequest | None = None
        self._heartbeat_started = False
        self._heartbeat_published = False
        self._heartbeat_deadline: float | None = None
        self._heartbeat_suppressed_after_preemption = False
        self._deferred_operation: Operation | None = None
        self._expected_boot_id: int | None = None
        self._session_id: int | None = None
        self._transaction_id: int | None = None
        self._baseline_settings_snapshot: SettingsSnapshot | None = None
        self._candidate: SettingsCandidate | None = None
        self._candidate_crc32: int | None = None
        self._base_settings_crc32: int | None = None
        self._base_generation: int | None = None
        self._last_control_generation: int | None = None
        self._last_nonheartbeat_request_id: int | None = None
        self._last_request_id: int | None = None
        self._last_commit_token: int | None = None
        self._commit_result_received_at: float | None = None
        self._readback_deadline: float | None = None
        self._commit_reconciliation_required = False
        self._readback_verified = False
        self._latest_status: LiveStatus | None = None
        self._latest_legacy_idle = False

    def start(
        self,
        status: LiveStatus,
        settings_snapshot: SettingsSnapshot,
        candidate: SettingsCandidate,
        *,
        session_id: int,
        transaction_id: int,
        legacy_idle: bool,
    ) -> ControlRequest:
        """Validate fresh baseline evidence, then queue one HELLO exactly once."""
        if self.state != SettingsCommitState.IDLE:
            raise RuntimeError("Settings transaction can be started only once")
        now = self._clock()
        self._validate_baseline(status, settings_snapshot, candidate, now, legacy_idle=legacy_idle)
        if type(session_id) is not int or not 1 <= session_id <= 0xFFFF_FFFF:
            raise UploadRejected("Session ID must be a nonzero U32")
        if type(transaction_id) is not int or not 1 <= transaction_id <= 0xFFFF_FFFF:
            raise UploadRejected("Settings transaction ID must be a nonzero U32")
        control = status.control
        next_request_id = control.latest_nonheartbeat_request_id + 1
        if next_request_id > 0xFFFF_FFFF:
            raise UploadRejected("Request ID exhausted; restart the PLC before settings transaction")
        self._expected_boot_id = control.boot_id
        self._session_id = session_id
        self._transaction_id = transaction_id
        self._baseline_settings_snapshot = settings_snapshot
        self._candidate = candidate
        self._candidate_crc32 = crc32_words(candidate.to_words())
        self._heartbeat_suppressed_after_preemption = False
        self._base_settings_crc32 = settings_snapshot.settings_crc32
        self._base_generation = settings_snapshot.generation
        self._last_control_generation = control.snapshot_generation
        self._last_nonheartbeat_request_id = control.latest_nonheartbeat_request_id
        self._last_request_id = next_request_id - 1
        # A new HELLO starts a fresh session token sequence. Match the
        # existing SessionAcquisitionCoordinator contract instead of carrying
        # the inactive session's old heartbeat token forward.
        self._last_commit_token = 0
        request = ControlRequest(
            Operation.HELLO,
            next_request_id,
            session_id=session_id,
            boot_id=0,
            commit_token=1,
        )
        self._queue(request, SettingsCommitState.WAITING_FOR_HELLO_PUBLISH)
        return request

    def request_published(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Record a worker FC16 completion; this is not PLC acceptance."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if request == self._heartbeat_request and self._heartbeat_request is not None:
            if self._heartbeat_published:
                return False
            self._heartbeat_started = True
            self._heartbeat_published = True
            self._heartbeat_deadline = now + self._request_timeout_s
            return True
        if request != self.request or not self._is_waiting_for_publish():
            return False
        self._started = True
        self._published = True
        self._deadline = now + self._request_timeout_s
        self.state = self._ack_state(request.operation)
        return True

    def request_started(
        self, request: ControlRequest, *, now_monotonic_s: float | None = None
    ) -> bool:
        """Start the deadline immediately before the worker's first FC16."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if request == self._heartbeat_request and self._heartbeat_request is not None:
            if self._heartbeat_started:
                return False
            self._heartbeat_started = True
            self._heartbeat_deadline = now + self._request_timeout_s
            return True
        if request != self.request or not self._is_waiting_for_publish() or self._started:
            return False
        self._started = True
        self._deadline = now + self._request_timeout_s
        return True

    def request_rejected(self, request: ControlRequest, reason: str) -> bool:
        """Fail a request discarded before publication, or mark uncertain if published."""
        if request == self._heartbeat_request and self._heartbeat_request is not None:
            if self.state == SettingsCommitState.WAITING_FOR_READBACK:
                # The committed parameter image still needs exact FC04
                # reconciliation. A STOP may have preempted this queued lease
                # heartbeat; discard only its bookkeeping and never retry it.
                self.error = (
                    f"HEARTBEAT request {request.request_id} was preempted while "
                    f"reconciling COMMIT readback: {reason}; no retry was sent"
                )
                self._heartbeat_suppressed_after_preemption = True
                self._clear_heartbeat_request()
                return True
            if self._heartbeat_started or self._heartbeat_published:
                self._finish_uncertain(f"HEARTBEAT request {request.request_id} failed: {reason}; no retry was sent")
            else:
                self._finish_failed(f"HEARTBEAT request {request.request_id} rejected before publication: {reason}")
            return True
        if request != self.request or self.state in (
            SettingsCommitState.COMPLETE,
            SettingsCommitState.FAILED,
            SettingsCommitState.UNCERTAIN,
        ):
            return False
        if self._started or self._published:
            message = (
                f"{request.operation.name} request {request.request_id} outcome is uncertain: "
                f"{reason}; no retry was sent"
            )
            if request.operation == Operation.COMMIT_SETTINGS:
                self._begin_commit_reconciliation(message, self._clock())
            else:
                self._finish_uncertain(message)
        else:
            self._finish_failed(f"{request.operation.name} request {request.request_id} rejected before publication: {reason}")
        return True

    def request_uncertain(self, request: ControlRequest, reason: str) -> bool:
        """Record an uncertain final-token transport outcome; never resend it."""
        if request != self.request and request != self._heartbeat_request:
            return False
        message = (
            f"{request.operation.name} request {request.request_id} outcome is uncertain: "
            f"{reason}; no retry was sent"
        )
        if request.operation == Operation.COMMIT_SETTINGS:
            self._begin_commit_reconciliation(message, self._clock())
        else:
            self._finish_uncertain(message)
        return True

    def status_received(
        self,
        status: LiveStatus,
        *,
        legacy_idle: bool,
        now_monotonic_s: float | None = None,
    ) -> bool:
        """Advance only from fresh, coherent, exact boot/session/request results."""
        if self.state in (
            SettingsCommitState.IDLE,
            SettingsCommitState.COMPLETE,
            SettingsCommitState.FAILED,
            SettingsCommitState.UNCERTAIN,
        ):
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        control = status.control
        pending_commit_overwritten = (
            self.state == SettingsCommitState.WAITING_FOR_COMMIT_ACK
            and self.request is not None
            and self.request.operation == Operation.COMMIT_SETTINGS
            and self._published
            and control.latest_nonheartbeat_request_id > self.request.request_id
        )
        try:
            if pending_commit_overwritten or self.state == SettingsCommitState.WAITING_FOR_READBACK:
                self._validate_reconciliation_status(status, now)
            else:
                self._validate_active_status(status, now, legacy_idle=legacy_idle)
        except UploadRejected as exc:
            if self._published or self._heartbeat_published or self._commit_result_received_at is not None:
                self._finish_uncertain(str(exc))
            else:
                self._finish_failed(str(exc))
            return False
        self._latest_status = status
        self._latest_legacy_idle = legacy_idle
        generation = control.snapshot_generation
        if generation == self._last_control_generation:
            if self.state == SettingsCommitState.WAITING_FOR_READBACK and self._readback_verified:
                self._try_queue_release(status, legacy_idle)
            self.tick(now_monotonic_s=now)
            return False
        self._last_control_generation = generation
        advanced = False

        if pending_commit_overwritten:
            # STOP or another higher-priority request owns the public latest
            # result now. The PLC-private COMMIT result remains keyed to its
            # request/transaction, so resolve only by readback, never replay.
            assert self.request is not None
            assert self._last_request_id is not None
            self._commit_reconciliation_required = True
            self._commit_result_received_at = now
            self._readback_deadline = now + self._request_timeout_s
            self._last_nonheartbeat_request_id = control.latest_nonheartbeat_request_id
            self._last_request_id = max(self._last_request_id, control.latest_nonheartbeat_request_id)
            if control.heartbeat_token < (self._last_commit_token or 0):
                self._finish_uncertain("PLC token moved backwards while reconciling the overwritten COMMIT result")
                return False
            self._last_commit_token = control.heartbeat_token
            self._complete_current_request()
            self.state = SettingsCommitState.WAITING_FOR_READBACK
            advanced = True
        elif (
            self.state == SettingsCommitState.WAITING_FOR_READBACK
            and self._last_nonheartbeat_request_id is not None
            and control.latest_nonheartbeat_request_id > self._last_nonheartbeat_request_id
        ):
            self._commit_reconciliation_required = True
            self._last_nonheartbeat_request_id = control.latest_nonheartbeat_request_id
            assert self._last_request_id is not None
            self._last_request_id = max(self._last_request_id, control.latest_nonheartbeat_request_id)
            if control.heartbeat_token < (self._last_commit_token or 0):
                self._finish_uncertain("PLC token moved backwards while reconciling a newer request")
                return False
            self._last_commit_token = control.heartbeat_token

        heartbeat = self._heartbeat_request
        if heartbeat is not None and self._heartbeat_published:
            allowed_nonheartbeat_ids = {self._last_nonheartbeat_request_id}
            if self.request is not None:
                allowed_nonheartbeat_ids.add(self.request.request_id)
            if (
                control.latest_nonheartbeat_request_id not in allowed_nonheartbeat_ids
                and self.state != SettingsCommitState.WAITING_FOR_READBACK
            ):
                self._finish_uncertain("PLC request identity advanced during settings HEARTBEAT")
                return False
            if control.heartbeat_token == heartbeat.commit_token:
                if control.session_id != self._session_id or status.runtime.session_id != self._session_id:
                    self._finish_uncertain("PLC session changed while confirming settings HEARTBEAT")
                    return False
                self._heartbeat_request = None
                self._heartbeat_started = False
                self._heartbeat_published = False
                self._heartbeat_deadline = None
                self._last_request_id = heartbeat.request_id
                self._last_commit_token = heartbeat.commit_token
                advanced = True
                if self._deferred_operation is not None and self.request is None:
                    operation = self._deferred_operation
                    self._deferred_operation = None
                    self._queue_following_operation(operation)

        if self.state == SettingsCommitState.WAITING_FOR_READBACK:
            if self._readback_verified:
                self._try_queue_release(status, legacy_idle)
            elif self._safe_to_release(status, legacy_idle):
                self._queue_heartbeat_if_due(status, now)
            self.tick(now_monotonic_s=now)
            return advanced

        request = self.request
        if request is not None and self._published and self._is_waiting_for_ack():
            if control.latest_nonheartbeat_request_id > request.request_id:
                self._finish_uncertain("PLC request identity advanced past the settings transaction request")
                return False
            if control.latest_nonheartbeat_request_id == request.request_id:
                if control.result in (0, 3):
                    self._queue_heartbeat_if_due(status, now)
                    self.tick(now_monotonic_s=now)
                    return advanced
                if control.result != 1:
                    self._finish_failed(
                        f"PLC rejected {request.operation.name} with reason {control.reason}"
                    )
                    return False
                if not self._valid_transaction_echo(request, control.staging_upload_id):
                    self._finish_uncertain("PLC settings result has the wrong transaction identity")
                    return False
                # Each correlated result consumes its request ID and token.
                # Advance before queueing the next lifecycle operation so no
                # two operations can share an identity pair.
                self._last_request_id = request.request_id
                self._last_commit_token = request.commit_token
                if request.operation == Operation.HELLO:
                    if (
                        control.session_id != self._session_id
                        or status.runtime.session_id != self._session_id
                        or control.lease_remaining_ms <= 0
                    ):
                        self._finish_uncertain("PLC HELLO result did not establish the requested session")
                        return False
                    self._last_nonheartbeat_request_id = request.request_id
                    self._complete_current_request()
                    self._queue_or_defer(Operation.PREPARE_SETTINGS)
                    advanced = True
                elif request.operation == Operation.PREPARE_SETTINGS:
                    self._last_nonheartbeat_request_id = request.request_id
                    self._complete_current_request()
                    self._queue_or_defer(Operation.COMMIT_SETTINGS)
                    advanced = True
                elif request.operation == Operation.COMMIT_SETTINGS:
                    self._last_nonheartbeat_request_id = request.request_id
                    self._complete_current_request()
                    self._commit_result_received_at = now
                    self._readback_deadline = now + self._request_timeout_s
                    self.state = SettingsCommitState.WAITING_FOR_READBACK
                    advanced = True
                elif request.operation == Operation.RELEASE_SESSION:
                    if (
                        control.session_id != 0
                        or status.runtime.session_id != 0
                        or control.lease_remaining_ms != 0
                    ):
                        self._finish_uncertain("PLC RELEASE result did not clear the session lease")
                        return False
                    self._last_nonheartbeat_request_id = request.request_id
                    self._complete_current_request()
                    self.state = SettingsCommitState.COMPLETE
                    advanced = True

        if self.state == SettingsCommitState.WAITING_FOR_READBACK:
            if self._readback_verified:
                self._try_queue_release(status, legacy_idle)
            elif self._safe_to_release(status, legacy_idle):
                self._queue_heartbeat_if_due(status, now)
        elif self.state not in (
            SettingsCommitState.COMPLETE,
            SettingsCommitState.FAILED,
            SettingsCommitState.UNCERTAIN,
        ):
            self._queue_heartbeat_if_due(status, now)
        self.tick(now_monotonic_s=now)
        return advanced

    def settings_snapshot_received(
        self,
        snapshot: SettingsSnapshot,
        *,
        now_monotonic_s: float | None = None,
    ) -> bool:
        """Accept post-COMMIT readback only when fresh and byte-exact."""
        if self.state != SettingsCommitState.WAITING_FOR_READBACK:
            return False
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        received = snapshot.received_monotonic_s if isinstance(snapshot, SettingsSnapshot) else None
        if received is None or not math.isfinite(received):
            self._finish_uncertain("Settings readback has no trustworthy receipt timestamp")
            return False
        age_ms = (now - received) * 1000.0
        if not math.isfinite(age_ms) or age_ms < 0 or age_ms > SETTINGS_SNAPSHOT_MAX_AGE_MS:
            self._finish_uncertain("Settings readback is stale")
            return False
        if self._commit_result_received_at is None or received < self._commit_result_received_at:
            self._finish_uncertain("Settings readback predates the correlated COMMIT result")
            return False
        assert self._candidate is not None
        assert self._expected_boot_id is not None
        assert self._base_generation is not None
        assert self._candidate_crc32 is not None
        baseline_identity = (
            self._baseline_settings_snapshot.read_identity
            if self._baseline_settings_snapshot is not None
            else None
        )
        read_identity = snapshot.read_identity if isinstance(snapshot, SettingsSnapshot) else None
        readback_identity_matches = bool(
            baseline_identity is not None
            and read_identity is not None
            and self._session_id is not None
            and read_identity.session_id == self._session_id
            and read_identity.program_revision == baseline_identity.program_revision
            and read_identity.program_crc32 == baseline_identity.program_crc32
            and read_identity.tool_fingerprint == baseline_identity.tool_fingerprint
            and read_identity.calibration_fingerprint
            == crc32_words(self._candidate.calibration_words)
        )
        if (
            not snapshot.is_control_runtime_coherent
            or
            snapshot.boot_id != self._expected_boot_id
            or snapshot.generation == self._base_generation
            or snapshot.settings_crc32 != self._candidate_crc32
            or snapshot.parameters.to_words() != self._candidate.to_words()
            or not readback_identity_matches
        ):
            self._finish_uncertain(
                "Post-COMMIT settings readback does not match the exact candidate and transaction identity"
            )
            return False
        self._readback_verified = True
        if self._commit_reconciliation_required:
            self._commit_reconciliation_required = False
            self.error = None
        if self._latest_status is not None:
            self._try_queue_release(self._latest_status, self._latest_legacy_idle)
        return True

    def settings_snapshot_failed(self, reason: str) -> None:
        """Mark failed post-COMMIT FC04 readback uncertain; do not release or retry."""
        if self.state == SettingsCommitState.WAITING_FOR_READBACK:
            self._finish_uncertain(f"Post-COMMIT settings readback failed: {reason}; no RELEASE was sent")

    def tick(self, *, now_monotonic_s: float | None = None) -> bool:
        """Expire waits without retry; published request outcomes stay uncertain."""
        now = self._clock() if now_monotonic_s is None else now_monotonic_s
        if self._readback_deadline is not None and now >= self._readback_deadline:
            self._finish_uncertain("Post-COMMIT settings readback timed out; no RELEASE was sent")
            return True
        if self._deadline is not None and now >= self._deadline:
            request = self.request
            if request is not None and (self._started or self._published):
                reason = f"{request.operation.name} request {request.request_id} timed out; no retry was sent"
                if request.operation == Operation.COMMIT_SETTINGS:
                    self._begin_commit_reconciliation(reason, now)
                else:
                    self._finish_uncertain(reason)
            else:
                self._finish_failed("Settings request timed out before publication")
            return True
        if self._heartbeat_deadline is not None and now >= self._heartbeat_deadline:
            request = self._heartbeat_request
            request_id = request.request_id if request is not None else "?"
            self._finish_uncertain(f"HEARTBEAT request {request_id} timed out; no retry was sent")
            return True
        return False

    def abort(self, reason: str = "Retained-settings transaction canceled locally") -> None:
        """Stop local progression without guessing whether a published request ran."""
        if self.state in (SettingsCommitState.COMPLETE, SettingsCommitState.FAILED, SettingsCommitState.UNCERTAIN):
            return
        if (
            self._started
            or self._published
            or self._heartbeat_started
            or self._heartbeat_published
            # The worker's start signal is queued across threads. If an abort
            # races its delivery while the request is still in a publish
            # phase, publication may already be in flight; never call it safe
            # FAILED based only on the not-yet-delivered signal.
            or (self.request is not None and self._is_waiting_for_publish())
            or self._heartbeat_request is not None
        ):
            message = f"{reason}; PLC outcome requires read-only reconciliation"
            if self.request is not None and self.request.operation == Operation.COMMIT_SETTINGS:
                self._begin_commit_reconciliation(message, self._clock())
            else:
                self._finish_uncertain(message)
        elif self._commit_result_received_at is not None:
            self._finish_uncertain(f"{reason}; PLC outcome requires read-only reconciliation")
        else:
            self._finish_failed(reason)

    def _validate_baseline(
        self,
        status: LiveStatus,
        snapshot: SettingsSnapshot,
        candidate: SettingsCandidate,
        now: float,
        *,
        legacy_idle: bool,
    ) -> None:
        self._validate_fresh_status(status, now)
        if not isinstance(snapshot, SettingsSnapshot) or not isinstance(candidate, SettingsCandidate):
            raise UploadRejected("Settings baseline and candidate must use the canonical settings types")
        if not snapshot.is_control_runtime_coherent:
            raise UploadRejected("Settings snapshot lacks bracketed coherent control/runtime evidence")
        received = snapshot.received_monotonic_s
        if received is None:
            raise UploadRejected("Settings snapshot has no trustworthy receipt timestamp")
        snapshot_age_ms = (now - received) * 1000.0
        if not math.isfinite(snapshot_age_ms) or not 0 <= snapshot_age_ms <= SETTINGS_SNAPSHOT_MAX_AGE_MS:
            raise UploadRejected("Settings snapshot is stale")
        control, runtime = status.control, status.runtime
        if not control.capabilities & CAP_RETAINED_SETTINGS:
            raise UploadRejected("PLC has not advertised retained-settings capability")
        if (
            control.snapshot_generation is None
            or control.boot_id != runtime.boot_id
            or runtime.boot_id != snapshot.boot_id
            or control.calibration_fingerprint != runtime.calibration_fingerprint
            or control.tool_fingerprint != runtime.tool_fingerprint
        ):
            raise UploadRejected("Control, runtime, and settings snapshots have incoherent PLC identity")
        if not snapshot.matches_live_identity(control, runtime):
            raise UploadRejected("Control/runtime identity changed since the settings snapshot was read")
        if crc32_words(snapshot.parameters.calibration_words) != control.calibration_fingerprint:
            raise UploadRejected("Settings calibration identity disagrees with the live control fingerprint")
        if snapshot.parameters.base_settings_crc32 != snapshot.settings_crc32:
            raise UploadRejected("Settings snapshot is not bound to its scoped base CRC")
        if candidate.base_settings_crc32 is None or candidate.base_settings_crc32 != snapshot.settings_crc32:
            raise UploadRejected("Candidate base settings CRC is missing or stale")
        if candidate.calibration_words[50:52] != snapshot.parameters.calibration_words[50:52]:
            raise UploadRejected("Candidate changed preserved SynchronizedArrival/planner identity fields")
        if not legacy_idle:
            raise UploadRejected("A STOP, home, or legacy command may be pending")
        self._validate_quiescent_control(status)
        if (
            control.session_id != 0
            or runtime.session_id != 0
            or control.lease_remaining_ms != 0
            or control.result == 3
            or control.upload_state != 0
            or control.staging_upload_id != 0
            or control.next_chunk_index != 0
            or control.received_words != 0
        ):
            raise UploadRejected("PLC session or staged operation is already active")

    def _validate_active_status(self, status: LiveStatus, now: float, *, legacy_idle: bool) -> None:
        self._validate_fresh_status(status, now)
        control, runtime = status.control, status.runtime
        if self._expected_boot_id is None or control.boot_id != self._expected_boot_id or runtime.boot_id != self._expected_boot_id:
            raise UploadRejected("PLC rebooted during retained-settings transaction")
        if not control.capabilities & CAP_RETAINED_SETTINGS:
            raise UploadRejected("PLC retained-settings capability disappeared during transaction")
        if control.active_revision != runtime.program_revision or control.active_crc32 != runtime.image_crc32:
            raise UploadRejected("Control/runtime program identity changed during settings transaction")
        if not legacy_idle:
            raise UploadRejected("A STOP, home, or legacy command became pending during settings transaction")
        self._validate_quiescent_control(status)
        if self.state == SettingsCommitState.WAITING_FOR_HELLO_ACK:
            if control.session_id not in (0, self._session_id) or runtime.session_id not in (0, self._session_id):
                raise UploadRejected("Another PLC session became active during HELLO")
        elif self.state == SettingsCommitState.WAITING_FOR_RELEASE_ACK:
            if control.session_id not in (0, self._session_id) or runtime.session_id not in (0, self._session_id):
                raise UploadRejected("PLC session identity changed during RELEASE")
        elif control.session_id != self._session_id or runtime.session_id != self._session_id:
            raise UploadRejected("Control/runtime session identity changed during settings transaction")
        if self.state not in (SettingsCommitState.WAITING_FOR_HELLO_ACK, SettingsCommitState.WAITING_FOR_RELEASE_ACK) and control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC settings session lease expired")
        if control.command_owner != 0 or runtime.command_owner != 0:
            raise UploadRejected("PLC command owner is not NONE during settings transaction")

    def _validate_reconciliation_status(self, status: LiveStatus, now: float) -> None:
        """Validate identity/freshness while allowing STOP to finish before RELEASE."""
        self._validate_fresh_status(status, now)
        control, runtime = status.control, status.runtime
        if self._expected_boot_id is None or control.boot_id != self._expected_boot_id or runtime.boot_id != self._expected_boot_id:
            raise UploadRejected("PLC rebooted during COMMIT reconciliation")
        if not control.capabilities & CAP_RETAINED_SETTINGS:
            raise UploadRejected("PLC retained-settings capability disappeared during COMMIT reconciliation")
        if control.active_revision != runtime.program_revision or control.active_crc32 != runtime.image_crc32:
            raise UploadRejected("Control/runtime program identity changed during COMMIT reconciliation")
        if control.session_id != self._session_id or runtime.session_id != self._session_id:
            raise UploadRejected("Settings session identity changed during COMMIT reconciliation")
        if control.lease_remaining_ms <= 0:
            raise UploadRejected("PLC settings session lease expired during COMMIT reconciliation")

    def _safe_to_release(self, status: LiveStatus, legacy_idle: bool) -> bool:
        control, runtime = status.control, status.runtime
        try:
            state = ProgramState(runtime.program_state)
        except ValueError:
            return False
        return bool(
            legacy_idle
            and state in _QUIESCENT_STATES
            and control.command_owner == 0
            and runtime.command_owner == 0
            and not runtime.error
            and not runtime.controller_fault_word
            and control.result != 3
            and control.session_id == self._session_id
            and runtime.session_id == self._session_id
            and control.lease_remaining_ms > 0
            and control.capabilities & CAP_RETAINED_SETTINGS
        )

    def _try_queue_release(self, status: LiveStatus, legacy_idle: bool) -> bool:
        if (
            self.state != SettingsCommitState.WAITING_FOR_READBACK
            or not self._readback_verified
            or not self._safe_to_release(status, legacy_idle)
        ):
            return False
        try:
            self._validate_reconciliation_status(status, self._clock())
        except UploadRejected:
            return False
        if (
            self._last_nonheartbeat_request_id is None
            or status.control.latest_nonheartbeat_request_id < self._last_nonheartbeat_request_id
        ):
            return False
        if self._heartbeat_request is not None:
            self._deferred_operation = Operation.RELEASE_SESSION
            return False
        self._readback_deadline = None
        self._queue_following_operation(Operation.RELEASE_SESSION)
        return self.state == SettingsCommitState.WAITING_FOR_RELEASE_PUBLISH

    def _validate_fresh_status(self, status: LiveStatus, now: float) -> None:
        control, runtime = status.control, status.runtime
        transport_age_ms = (now - status.received_monotonic_s) * 1000.0
        generation_age_ms = status.snapshot_age_ms(now)
        if (
            not math.isfinite(transport_age_ms)
            or not 0 <= transport_age_ms <= self._max_status_age_ms
            or not math.isfinite(generation_age_ms)
            or not 0 <= generation_age_ms <= self._max_status_age_ms
        ):
            raise UploadRejected("PLC control/runtime status is stale")
        if (
            type(control.snapshot_generation) is not int
            or not 2 <= control.snapshot_generation <= 0xFFFF_FFFE
            or control.snapshot_generation & 1
            or type(runtime.generation) is not int
            or not 2 <= runtime.generation <= 0xFFFF_FFFE
            or runtime.generation & 1
        ):
            raise UploadRejected("PLC returned an incoherent settings status snapshot")
        if control.boot_id == 0 or control.boot_id != runtime.boot_id:
            raise UploadRejected("Control/runtime boot identity mismatch")
        if (
            control.calibration_fingerprint != runtime.calibration_fingerprint
            or control.tool_fingerprint != runtime.tool_fingerprint
        ):
            raise UploadRejected("Control/runtime calibration or tool fingerprint mismatch")

    @staticmethod
    def _validate_quiescent_control(status: LiveStatus) -> None:
        control, runtime = status.control, status.runtime
        try:
            state = ProgramState(runtime.program_state)
        except ValueError as exc:
            raise UploadRejected("PLC reported an unknown program state") from exc
        if state not in _QUIESCENT_STATES:
            raise UploadRejected("PLC program is not quiescent for retained settings")
        if runtime.error or runtime.controller_fault_word:
            raise UploadRejected("PLC reports a controller fault during retained-settings transaction")
        if control.command_owner != 0 or runtime.command_owner != 0:
            raise UploadRejected("PLC command owner is not NONE")

    def _queue_heartbeat_if_due(self, status: LiveStatus, now: float) -> None:
        if (
            self._heartbeat_suppressed_after_preemption
            or self._heartbeat_request is not None
            or self.request is not None
            or self._session_id is None
            or self._expected_boot_id is None
            or status.control.lease_remaining_ms > self._heartbeat_margin_ms
        ):
            return
        sequence = self._next_sequence()
        if sequence is None:
            return
        request_id, token = sequence
        heartbeat = ControlRequest(
            Operation.HEARTBEAT,
            request_id,
            session_id=self._session_id,
            boot_id=self._expected_boot_id,
            commit_token=token,
        )
        self._heartbeat_request = heartbeat
        self._heartbeat_started = False
        self._heartbeat_published = False
        self._heartbeat_deadline = None
        try:
            accepted = self._queue_request(heartbeat)
        except Exception as exc:  # noqa: BLE001 - injected queue boundary
            self._finish_failed(f"Could not queue settings HEARTBEAT: {exc}")
            return
        if not accepted:
            if self._published:
                self._finish_uncertain("Worker did not accept settings HEARTBEAT; a published settings request may still be pending")
            else:
                self._finish_failed("Worker did not accept settings HEARTBEAT")

    def _queue_or_defer(self, operation: Operation) -> None:
        if self._heartbeat_request is not None:
            self._deferred_operation = operation
            return
        self._queue_following_operation(operation)

    def _queue_following_operation(self, operation: Operation) -> None:
        if operation in (Operation.PREPARE_SETTINGS, Operation.COMMIT_SETTINGS):
            snapshot = self._baseline_settings_snapshot
            status = self._latest_status
            if (
                snapshot is None
                or status is None
                or self._session_id is None
                or not snapshot.matches_live_identity(
                    status.control,
                    status.runtime,
                    expected_session_ids=(self._session_id,),
                )
            ):
                self._finish_failed(
                    f"Control/runtime identity changed before retained-settings {operation.name}"
                )
                return
        sequence = self._next_sequence()
        if sequence is None:
            return
        request_id, token = sequence
        assert self._session_id is not None and self._expected_boot_id is not None
        if operation == Operation.PREPARE_SETTINGS:
            assert self._candidate is not None
            assert self._transaction_id is not None
            assert self._base_settings_crc32 is not None
            assert self._candidate_crc32 is not None
            request = ControlRequest(
                Operation.PREPARE_SETTINGS,
                request_id,
                session_id=self._session_id,
                boot_id=self._expected_boot_id,
                upload_id=self._transaction_id,
                program_revision=self._base_settings_crc32,
                total_image_words=58,
                image_crc32=self._candidate_crc32,
                parameter=1,
                commit_token=token,
                settings_words=self._candidate.to_words(),
            )
            self._queue(request, SettingsCommitState.WAITING_FOR_PREPARE_PUBLISH)
        elif operation == Operation.COMMIT_SETTINGS:
            assert self._transaction_id is not None
            assert self._base_settings_crc32 is not None
            assert self._candidate_crc32 is not None
            request = ControlRequest(
                Operation.COMMIT_SETTINGS,
                request_id,
                session_id=self._session_id,
                boot_id=self._expected_boot_id,
                upload_id=self._transaction_id,
                program_revision=self._base_settings_crc32,
                image_crc32=self._candidate_crc32,
                parameter=1,
                commit_token=token,
            )
            self._queue(request, SettingsCommitState.WAITING_FOR_COMMIT_PUBLISH)
        elif operation == Operation.RELEASE_SESSION:
            self._readback_deadline = None
            request = ControlRequest(
                Operation.RELEASE_SESSION,
                request_id,
                session_id=self._session_id,
                boot_id=self._expected_boot_id,
                commit_token=token,
            )
            self._queue(request, SettingsCommitState.WAITING_FOR_RELEASE_PUBLISH)
        else:
            self._finish_failed(f"Unsupported settings lifecycle operation: {operation.name}")

    def _next_sequence(self) -> tuple[int, int] | None:
        if self._last_request_id is None or self._last_commit_token is None:
            self._finish_failed("Settings transaction request sequence is unavailable")
            return None
        if self._last_request_id >= 0xFFFF_FFFF or self._last_commit_token >= 0xFFFF:
            self._finish_failed("Settings request/token sequence exhausted; reacquire a new session")
            return None
        self._last_request_id += 1
        self._last_commit_token += 1
        return self._last_request_id, self._last_commit_token

    def _queue(self, request: ControlRequest, state: SettingsCommitState) -> None:
        self.request = request
        self._started = False
        self._published = False
        # The worker owns the queued-item TTL. Start the request deadline only
        # once it confirms that publication is about to enter FC16.
        self._deadline = None
        self.state = state
        try:
            accepted = self._queue_request(request)
        except Exception as exc:  # noqa: BLE001 - injected queue boundary
            self._finish_failed(f"Could not queue {request.operation.name}: {exc}")
            raise UploadRejected(self.error) from exc
        if not accepted:
            self._finish_failed(f"Worker did not accept {request.operation.name}")
            raise UploadRejected(self.error)

    def _complete_current_request(self) -> None:
        self.request = None
        self._started = False
        self._published = False
        self._deadline = None

    def _clear_heartbeat_request(self) -> None:
        self._heartbeat_request = None
        self._heartbeat_started = False
        self._heartbeat_published = False
        self._heartbeat_deadline = None

    def _begin_commit_reconciliation(self, reason: str, now: float) -> None:
        """Stop writes and permit exact FC04 reconciliation after uncertain COMMIT."""
        request = self.request
        if request is None or request.operation != Operation.COMMIT_SETTINGS:
            self._finish_uncertain(reason)
            return
        self.error = reason
        self._commit_reconciliation_required = True
        self._commit_result_received_at = now
        self._readback_deadline = now + self._request_timeout_s
        if self._last_request_id is not None:
            self._last_request_id = max(self._last_request_id, request.request_id)
        else:
            self._last_request_id = request.request_id
        self._last_commit_token = request.commit_token
        if self._last_nonheartbeat_request_id is not None:
            self._last_nonheartbeat_request_id = max(
                self._last_nonheartbeat_request_id, request.request_id
            )
        else:
            self._last_nonheartbeat_request_id = request.request_id
        self._complete_current_request()
        self.state = SettingsCommitState.WAITING_FOR_READBACK

    def _valid_transaction_echo(self, request: ControlRequest, echoed: int) -> bool:
        if request.operation in (Operation.PREPARE_SETTINGS, Operation.COMMIT_SETTINGS):
            return echoed == self._transaction_id
        if request.operation == Operation.HELLO:
            return echoed == 0
        if request.operation == Operation.RELEASE_SESSION:
            return echoed == self._transaction_id
        return False

    @staticmethod
    def _ack_state(operation: Operation) -> SettingsCommitState:
        return {
            Operation.HELLO: SettingsCommitState.WAITING_FOR_HELLO_ACK,
            Operation.PREPARE_SETTINGS: SettingsCommitState.WAITING_FOR_PREPARE_ACK,
            Operation.COMMIT_SETTINGS: SettingsCommitState.WAITING_FOR_COMMIT_ACK,
            Operation.RELEASE_SESSION: SettingsCommitState.WAITING_FOR_RELEASE_ACK,
        }.get(operation, SettingsCommitState.FAILED)

    def _is_waiting_for_publish(self) -> bool:
        return self.state in {
            SettingsCommitState.WAITING_FOR_HELLO_PUBLISH,
            SettingsCommitState.WAITING_FOR_PREPARE_PUBLISH,
            SettingsCommitState.WAITING_FOR_COMMIT_PUBLISH,
            SettingsCommitState.WAITING_FOR_RELEASE_PUBLISH,
        }

    def _is_waiting_for_ack(self) -> bool:
        return self.request is not None and self._published

    def _finish_failed(self, reason: str) -> None:
        self.error = reason
        self.request = None
        self._started = False
        self._heartbeat_request = None
        self._heartbeat_started = False
        self._published = False
        self._heartbeat_published = False
        self._deadline = None
        self._heartbeat_deadline = None
        self._readback_deadline = None
        self.state = SettingsCommitState.FAILED

    def _finish_uncertain(self, reason: str) -> None:
        self.error = reason
        self.request = None
        self._started = False
        self._heartbeat_request = None
        self._heartbeat_started = False
        self._published = False
        self._heartbeat_published = False
        self._deadline = None
        self._heartbeat_deadline = None
        self._readback_deadline = None
        self.state = SettingsCommitState.UNCERTAIN

