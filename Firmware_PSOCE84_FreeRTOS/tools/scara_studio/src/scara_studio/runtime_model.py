"""Offline reference semantics for PLC ownership and correlated actions.

This module is deliberately not a robot backend and has no transport or I/O.
It captures the fail-closed rules that the CODESYS FBs must implement before
the extension can advertise any live capability.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from .protocol import (
    ControlRequest,
    ControlResult,
    MOTION_FEEDBACK_MAX_AGE_MS,
    Operation,
    ProgramImageStore,
    decode_control_request,
)


class CommandOwner(IntEnum):
    NONE = 0
    MANUAL = 1
    AUTO = 2


class ActionPhase(IntEnum):
    IDLE = 0
    WAIT_ACCEPT = 1
    WAIT_TERMINAL = 2
    SUCCESS = 3
    FAILURE = 4


class ActionResult(IntEnum):
    NONE = 0
    SUCCESS = 1
    REJECTED = 2
    TIMEOUT = 3
    ABORTED = 4
    FAULT = 5


@dataclass(frozen=True)
class PureZActionRequest:
    """Offline input contract for a guarded absolute-Z adapter intent.

    The result is descriptive only; this module never sends a command or
    writes physical I/O.
    """

    action_id: int
    axis_mask: int
    target_z_um: int
    speed_rpm: int
    acceleration: int
    enabled: bool = False
    auto_permitted: bool = False
    machine_binding_valid: bool = False
    target_validated: bool = False
    z_axis_ready: bool = False

    def __post_init__(self) -> None:
        limits = (
            ("action_id", self.action_id, 0, 0xFFFF_FFFF),
            ("axis_mask", self.axis_mask, 0, 0xFFFF),
            ("target_z_um", self.target_z_um, -(1 << 31), (1 << 31) - 1),
            ("speed_rpm", self.speed_rpm, 0, 0xFFFF),
            ("acceleration", self.acceleration, 0, 0xFFFF),
        )
        for name, value, lower, upper in limits:
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} is outside its PLC integer width")
        for name in (
            "enabled", "auto_permitted", "machine_binding_valid",
            "target_validated", "z_axis_ready",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")


@dataclass(frozen=True)
class PureZActionDecision:
    """Fail-closed decision for an adapter-only Z request; not a motion API."""

    dispatch_valid: bool
    reject_reason: int
    action_id: int = 0
    target_z_mm: float | None = None
    speed_rpm: int = 0
    acceleration: int = 0


def validate_pure_z_action(request: PureZActionRequest) -> PureZActionDecision:
    """Mirror FB_RobotActionAdapter's guarded MOVE_Z validation offline."""

    if not request.enabled:
        return PureZActionDecision(False, 14)
    if not request.auto_permitted:
        return PureZActionDecision(False, 5)
    if request.action_id == 0:
        return PureZActionDecision(False, 2)
    if not request.machine_binding_valid or not request.target_validated:
        return PureZActionDecision(False, 10)
    if request.axis_mask != 0x0004:
        return PureZActionDecision(False, 2)
    if not request.z_axis_ready:
        return PureZActionDecision(False, 11)
    if not 1 <= request.speed_rpm <= 255 or not 1 <= request.acceleration <= 255:
        return PureZActionDecision(False, 2)
    return PureZActionDecision(
        True,
        0,
        request.action_id,
        request.target_z_um / 1000.0,
        request.speed_rpm,
        request.acceleration,
    )


class StopHandshakeState(IntEnum):
    IDLE = 0
    WAIT_DISPATCH = 1
    WAIT_GATEWAY = 2
    CONFIRMED = 3
    UNCONFIRMED = 4


@dataclass(frozen=True)
class StopHandshakeSnapshot:
    state: StopHandshakeState
    request_id: int
    dispatched_sequence: int
    gateway_fault: int
    failure_reason: int
    done_pulse: bool = False
    failed_pulse: bool = False


class StopHandshakeModel:
    """Offline oracle for the v41 PLC/Gateway sequence-correlated STOP gate."""

    def __init__(self, timeout_ms: int = 7000) -> None:
        if not 1 <= timeout_ms < 0x8000_0000:
            raise ValueError("timeout_ms must fit the safe modulo-clock interval")
        self.timeout_ms = timeout_ms
        self.state = StopHandshakeState.IDLE
        self.request_id = 0
        self.baseline_sequence = 0
        self.dispatched_sequence = 0
        self.started_ms = 0
        self.gateway_fault = 0
        self.failure_reason = 0
        self.saw_stopping = False

    @property
    def active(self) -> bool:
        return self.state in (
            StopHandshakeState.WAIT_DISPATCH,
            StopHandshakeState.WAIT_GATEWAY,
        )

    @property
    def stop_confirmed(self) -> bool:
        return self.state == StopHandshakeState.CONFIRMED

    def begin(self, *, request_id: int, baseline_sequence: int, now_ms: int) -> bool:
        if not 1 <= request_id <= 0xFFFF_FFFF:
            raise ValueError("request_id must be a nonzero U32")
        if not 0 <= baseline_sequence <= 0xFFFF or not 0 <= now_ms <= 0xFFFF_FFFF:
            raise ValueError("sequence and clock must fit their unsigned widths")
        if self.active:
            return False
        self.state = StopHandshakeState.WAIT_DISPATCH
        self.request_id = request_id
        self.baseline_sequence = baseline_sequence
        self.dispatched_sequence = 0
        self.started_ms = now_ms
        self.gateway_fault = 0
        self.failure_reason = 0
        self.saw_stopping = False
        return True

    def tick(
        self,
        *,
        now_ms: int,
        legacy_sequence: int,
        legacy_command: int,
        legacy_commit: bool,
        gateway_sequence: int,
        gateway_state: int,
        gateway_fault: int,
        axis_status: tuple[int, int, int],
        status_age_ms: tuple[int, int, int],
        stop_success_mask: int,
        stop_failure_mask: int,
    ) -> StopHandshakeSnapshot:
        if not 0 <= now_ms <= 0xFFFF_FFFF:
            raise ValueError("clock must be a modulo-U32 millisecond tick")
        if self.active:
            done_pulse = False
            failed_pulse = False
            if (self.state == StopHandshakeState.WAIT_DISPATCH and
                    legacy_commit and legacy_command == 4 and
                    1 <= legacy_sequence <= 0xFFFF and
                    legacy_sequence != self.baseline_sequence):
                self.dispatched_sequence = legacy_sequence
                self.state = StopHandshakeState.WAIT_GATEWAY

            if (self.state == StopHandshakeState.WAIT_GATEWAY and
                    gateway_sequence == self.dispatched_sequence):
                self.gateway_fault = gateway_fault
                if gateway_state == 4 or gateway_fault != 0 or stop_failure_mask != 0:
                    self.state = StopHandshakeState.UNCONFIRMED
                    self.failure_reason = 14
                    failed_pulse = True
                elif gateway_state == 5:
                    self.saw_stopping = True
                elif gateway_state == 3 and self.saw_stopping:
                    fresh_stopped = all(
                        status == 1 and 0 <= age < MOTION_FEEDBACK_MAX_AGE_MS
                        for status, age in zip(axis_status, status_age_ms, strict=True)
                    )
                    if stop_success_mask == 7 and stop_failure_mask == 0 and fresh_stopped:
                        self.state = StopHandshakeState.CONFIRMED
                        self.failure_reason = 0
                        done_pulse = True
                    else:
                        self.state = StopHandshakeState.UNCONFIRMED
                        self.failure_reason = 14
                        failed_pulse = True

            elapsed = (now_ms - self.started_ms) & 0xFFFF_FFFF
            if self.active and elapsed >= self.timeout_ms:
                self.state = StopHandshakeState.UNCONFIRMED
                self.failure_reason = 13
                failed_pulse = True
            return self.snapshot(done_pulse=done_pulse, failed_pulse=failed_pulse)
        return self.snapshot()

    def snapshot(self, *, done_pulse: bool = False,
                 failed_pulse: bool = False) -> StopHandshakeSnapshot:
        return StopHandshakeSnapshot(
            state=self.state,
            request_id=self.request_id,
            dispatched_sequence=self.dispatched_sequence,
            gateway_fault=self.gateway_fault,
            failure_reason=self.failure_reason,
            done_pulse=done_pulse,
            failed_pulse=failed_pulse,
        )


class SequencerStopGateModel:
    """Offline oracle for rejecting a latched confirmation from an older STOP."""

    def __init__(self) -> None:
        self.waiting = False
        self.armed = False
        self.fault_after_stop = False

    def begin(self, *, fault_after_stop: bool = False) -> None:
        self.waiting = True
        self.armed = False
        self.fault_after_stop = fault_after_stop

    def tick(self, *, stop_confirmed: bool) -> str | None:
        if not self.waiting:
            return None
        if not stop_confirmed:
            self.armed = True
            return None
        if not self.armed:
            return None
        self.waiting = False
        return "FAULT" if self.fault_after_stop else "DONE"


@dataclass(frozen=True)
class RuntimePrerequisites:
    control_enabled: bool
    link_ready: bool
    drives_ready: bool
    required_axes_held: bool
    required_axes_homed: bool
    binding_valid: bool
    feedback_fresh: bool

    def failures(self) -> tuple[str, ...]:
        checks = (
            (self.control_enabled, "control disabled"),
            (self.link_ready, "controller link unavailable"),
            (self.drives_ready, "drives not ready"),
            (self.required_axes_held, "required axes are not held"),
            (self.required_axes_homed, "required axes are not homed"),
            (self.binding_valid, "machine binding mismatch"),
            (self.feedback_fresh, "feedback is stale or unknown"),
        )
        return tuple(reason for passed, reason in checks if not passed)


class CommandArbiter:
    """Small executable model of one-owner policy; STOP bypasses ownership."""

    def __init__(self) -> None:
        self.owner = CommandOwner.NONE
        self.active_action = False
        self.stop_latched = False
        self.stop_confirmation_armed = False

    @property
    def stop_permitted(self) -> bool:
        return True

    def acquire_manual(self, *, program_active: bool) -> bool:
        if (program_active or self.active_action or self.stop_latched or
                self.owner == CommandOwner.AUTO):
            return False
        self.owner = CommandOwner.MANUAL
        return True

    def acquire_auto(self, prerequisites: RuntimePrerequisites) -> tuple[bool, tuple[str, ...]]:
        failures = prerequisites.failures()
        if self.stop_latched:
            failures += ("stop is latched",)
        if self.owner != CommandOwner.NONE or self.active_action:
            failures += ("command owner is busy",)
        if failures:
            return False, failures
        self.owner = CommandOwner.AUTO
        return True, ()

    def permit_manual_action(self) -> bool:
        # Manual commands require an explicit lease too. Allowing owner NONE
        # would let an unregistered producer bypass the same ownership gate
        # that the PLC FB enforces with ManualPermitted.
        return (self.owner == CommandOwner.MANUAL and not self.active_action and
                not self.stop_latched)

    def start_auto_action(self) -> None:
        if self.owner != CommandOwner.AUTO or self.active_action or self.stop_latched:
            raise RuntimeError("AUTO must own the idle arbiter before dispatch")
        self.active_action = True

    def request_stop(self) -> None:
        """Latch priority STOP and invalidate any older confirmation level."""
        self.stop_latched = True
        self.stop_confirmation_armed = False

    def observe_stop_feedback(
        self, *, stop_confirmed: bool, stop_request: bool = False,
        clear_request: bool = False,
    ) -> bool:
        """Clear STOP ownership only after a fresh monitor low→high cycle."""
        if not self.stop_latched:
            return False
        if not stop_confirmed:
            self.stop_confirmation_armed = True
            return False
        if not self.stop_confirmation_armed or (stop_request and not clear_request):
            return False
        self.stop_latched = False
        self.stop_confirmation_armed = False
        self.owner = CommandOwner.NONE
        self.active_action = False
        return True

    def finish_action(self) -> None:
        if not self.active_action:
            raise RuntimeError("No action is active")
        self.active_action = False

    def release(self, owner: CommandOwner) -> bool:
        if self.owner != owner or self.active_action:
            return False
        self.owner = CommandOwner.NONE
        return True


@dataclass(frozen=True)
class ActionIdentity:
    boot_id: int
    session_id: int
    run_id: int
    program_revision: int
    image_crc32: int
    pc: int
    action_id: int

    def __post_init__(self) -> None:
        if not 1 <= self.boot_id <= 0xFFFF_FFFF:
            raise ValueError("boot_id must be a nonzero U32")
        if not 1 <= self.session_id <= 0xFFFF_FFFF:
            raise ValueError("session_id must be a nonzero U32")
        if not 1 <= self.run_id <= 0xFFFF_FFFF:
            raise ValueError("run_id must be a nonzero U32")
        if not 1 <= self.action_id <= 0xFFFF_FFFF:
            raise ValueError("action_id must be a nonzero U32")
        if not 0 <= self.program_revision <= 0xFFFF_FFFF:
            raise ValueError("program_revision must be a U32")
        if not 0 <= self.image_crc32 <= 0xFFFF_FFFF:
            raise ValueError("image_crc32 must be a U32")
        if not 0 <= self.pc <= 0xFFFF:
            raise ValueError("pc must be a WORD")


@dataclass(frozen=True)
class ActionReport:
    identity: ActionIdentity
    accepted: bool | None = None
    terminal: ActionResult = ActionResult.NONE

    def __post_init__(self) -> None:
        if self.accepted is None and self.terminal == ActionResult.NONE:
            raise ValueError("An action report must carry acceptance or terminal evidence")
        if self.accepted is False and self.terminal == ActionResult.SUCCESS:
            raise ValueError("A rejected action cannot report terminal success")


class CorrelatedActionLatch:
    """Keeps ACK separate from terminal success and rejects stale identities."""

    def __init__(self) -> None:
        self.identity: ActionIdentity | None = None
        self.phase = ActionPhase.IDLE
        self.result = ActionResult.NONE

    def begin(self, identity: ActionIdentity) -> None:
        if self.phase in (ActionPhase.WAIT_ACCEPT, ActionPhase.WAIT_TERMINAL):
            raise RuntimeError("Cannot replace an action while it is pending")
        self.identity = identity
        self.phase = ActionPhase.WAIT_ACCEPT
        self.result = ActionResult.NONE

    def consume(self, report: ActionReport) -> bool:
        """Return true only when this exact action reaches a terminal result."""
        if self.identity is None or report.identity != self.identity:
            return False
        if self.phase == ActionPhase.WAIT_ACCEPT:
            if report.accepted is False:
                self.phase = ActionPhase.FAILURE
                self.result = ActionResult.REJECTED
                return True
            if report.accepted is True or report.terminal != ActionResult.NONE:
                self.phase = ActionPhase.WAIT_TERMINAL
            else:
                return False
        if self.phase != ActionPhase.WAIT_TERMINAL or report.terminal == ActionResult.NONE:
            return False
        self.result = report.terminal
        self.phase = ActionPhase.SUCCESS if report.terminal == ActionResult.SUCCESS else ActionPhase.FAILURE
        return True


class RequestReplayGuard:
    """Detects duplicate requests without ever re-executing a physical action."""

    def __init__(self, boot_id: int, session_id: int) -> None:
        if not 1 <= boot_id <= 0xFFFF_FFFF or not 1 <= session_id <= 0xFFFF_FFFF:
            raise ValueError("Replay guard needs nonzero boot/session IDs")
        self.boot_id = boot_id
        self.session_id = session_id
        self.last_request_id = 0
        self._last_content: tuple[int, ...] | None = None

    def check(self, request: ControlRequest) -> str:
        """Return NEW or DUPLICATE; raise for stale, changed or foreign input."""
        if request.boot_id != self.boot_id or request.session_id != self.session_id:
            raise ValueError("Request boot/session does not match the active lease")
        content = request.header_words()[:-1]  # transport commit token is not logical payload
        if request.request_id == self.last_request_id:
            if self._last_content != content:
                raise ValueError("Duplicate request ID has altered content")
            return "DUPLICATE"
        if request.request_id < self.last_request_id:
            raise ValueError("Stale request ID cannot be replayed")
        if request.request_id == 0:
            raise ValueError("Request ID zero is reserved")
        self.last_request_id = request.request_id
        self._last_content = content
        return "NEW"


@dataclass(frozen=True)
class ProtocolDecision:
    """Observable result of the offline session/lease reference model."""

    result: int
    reason: int
    new_command: bool
    duplicate: bool
    lease_remaining_ms: int
    session_active: bool
    session_id: int
    stop_request: bool
    lease_expired: bool


class ProtocolSessionModel:
    """Offline reference for the PLC session guard; has no transport or I/O."""

    def __init__(self, lease_ms: int = 1000) -> None:
        if not 1 <= lease_ms < 0x8000_0000:
            raise ValueError("lease_ms must fit the safe modulo-clock interval")
        self.lease_ms = lease_ms
        self.session_id = 0
        self.boot_id = 0
        self.session_active = False
        self.last_heartbeat_ms = 0
        self.last_request_id = 0
        self.last_heartbeat_request_id = 0
        self.last_heartbeat_content: tuple[int, ...] | None = None
        self.last_nonheartbeat_request_id = 0
        self.last_nonheartbeat_content: tuple[int, ...] | None = None
        self.last_nonheartbeat_result = 0
        self.last_nonheartbeat_reason = 0
        self.last_heartbeat_token = 0
        self.stop_latched = False
    def _elapsed(self, now_ms: int) -> int:
        return (now_ms - self.last_heartbeat_ms) & 0xFFFF_FFFF

    def _decision(self, *, result: int = 0, reason: int = 0,
                  new_command: bool = False, duplicate: bool = False,
                  lease_expired: bool = False, now_ms: int) -> ProtocolDecision:
        remaining = 0
        if self.session_active:
            remaining = max(0, self.lease_ms - self._elapsed(now_ms))
        return ProtocolDecision(
            result=result,
            reason=reason,
            new_command=new_command,
            duplicate=duplicate,
            lease_remaining_ms=remaining,
            session_active=self.session_active,
            session_id=self.session_id,
            stop_request=self.stop_latched,
            lease_expired=lease_expired,
        )

    def _advance_lease(self, *, now_ms: int, stop_on_lease_expiry: bool,
                       stop_confirmed: bool) -> bool:
        lease_expired = False
        if self.session_active and self._elapsed(now_ms) >= self.lease_ms:
            self.session_active = False
            self.session_id = 0
            lease_expired = True
            if self.last_nonheartbeat_result == 3:
                self.last_nonheartbeat_result = 2
                self.last_nonheartbeat_reason = 13
            if stop_on_lease_expiry:
                self.stop_latched = True
        if self.stop_latched and stop_confirmed:
            self.stop_latched = False
        return lease_expired

    def tick(self, *, now_ms: int, stop_on_lease_expiry: bool = False,
             stop_confirmed: bool = False) -> ProtocolDecision:
        """Advance PLC session time on a cyclic scan with no request event."""
        if not 0 <= now_ms <= 0xFFFF_FFFF:
            raise ValueError("clock must be a modulo-U32 millisecond tick")
        lease_expired = self._advance_lease(
            now_ms=now_ms, stop_on_lease_expiry=stop_on_lease_expiry,
            stop_confirmed=stop_confirmed,
        )
        return self._decision(
            result=self.last_nonheartbeat_result,
            reason=self.last_nonheartbeat_reason,
            lease_expired=lease_expired,
            now_ms=now_ms,
        )

    def process(self, request: ControlRequest, *, now_ms: int, boot_id: int,
                boot_identity_valid: bool, execution_busy: bool,
                stop_on_lease_expiry: bool = False,
                stop_confirmed: bool = False, envelope_valid: bool = True,
                validation_reason: int = 0) -> ProtocolDecision:
        """Process one staged request event, mirroring the uncalled ST guard."""
        if not 0 <= now_ms <= 0xFFFF_FFFF or not 0 <= boot_id <= 0xFFFF_FFFF:
            raise ValueError("clock and boot ID must be U32 values")

        lease_expired = self._advance_lease(
            now_ms=now_ms, stop_on_lease_expiry=stop_on_lease_expiry,
            stop_confirmed=stop_confirmed,
        )

        if not envelope_valid:
            return self._decision(result=2, reason=validation_reason,
                                  lease_expired=lease_expired, now_ms=now_ms)
        header = request.header_words()
        decode_control_request(header, request.chunk_payload())
        content = header[:-1]

        if request.request_id == self.last_nonheartbeat_request_id and self.last_nonheartbeat_content is not None:
            if content != self.last_nonheartbeat_content:
                return self._decision(result=2, reason=15,
                                      lease_expired=lease_expired, now_ms=now_ms)
            return self._decision(result=self.last_nonheartbeat_result,
                                  reason=self.last_nonheartbeat_reason,
                                  duplicate=True, lease_expired=lease_expired, now_ms=now_ms)
        if (request.operation == Operation.HEARTBEAT and
                request.request_id == self.last_heartbeat_request_id and
                self.last_heartbeat_content is not None):
            if content != self.last_heartbeat_content:
                return self._decision(result=2, reason=15,
                                      lease_expired=lease_expired, now_ms=now_ms)
            return self._decision(result=1, duplicate=True,
                                  lease_expired=lease_expired, now_ms=now_ms)

        if request.operation == Operation.HELLO:
            if not boot_identity_valid or boot_id == 0:
                return self._decision(result=2, reason=4,
                                      lease_expired=lease_expired, now_ms=now_ms)
            if self.session_active or execution_busy or self.stop_latched:
                return self._decision(result=2, reason=5,
                                      lease_expired=lease_expired, now_ms=now_ms)
            self.session_active = True
            self.session_id = request.session_id
            self.boot_id = boot_id
            self.last_heartbeat_ms = now_ms
            self.last_request_id = request.request_id
            self.last_heartbeat_request_id = 0
            self.last_heartbeat_content = None
            self.last_nonheartbeat_request_id = request.request_id
            self.last_nonheartbeat_content = content
            self.last_nonheartbeat_result = 1
            self.last_nonheartbeat_reason = 0
            self.last_heartbeat_token = 0
            return self._decision(result=1, lease_expired=lease_expired, now_ms=now_ms)

        if (not self.session_active or not boot_identity_valid or boot_id == 0 or
                request.boot_id != boot_id or request.session_id != self.session_id):
            return self._decision(result=2, reason=4,
                                  lease_expired=lease_expired, now_ms=now_ms)
        if request.request_id <= self.last_request_id:
            return self._decision(result=2, reason=12,
                                  lease_expired=lease_expired, now_ms=now_ms)

        if request.operation == Operation.HEARTBEAT:
            self.last_request_id = request.request_id
            self.last_heartbeat_request_id = request.request_id
            self.last_heartbeat_content = content
            self.last_heartbeat_ms = now_ms
            self.last_heartbeat_token = request.commit_token
            return self._decision(result=1, lease_expired=lease_expired, now_ms=now_ms)

        if self.last_nonheartbeat_result == 3 and request.operation != Operation.STOP:
            return self._decision(result=2, reason=5,
                                  lease_expired=lease_expired, now_ms=now_ms)
        if request.operation == Operation.RELEASE_SESSION and execution_busy:
            return self._decision(result=2, reason=5,
                                  lease_expired=lease_expired, now_ms=now_ms)

        self.last_request_id = request.request_id
        self.last_nonheartbeat_request_id = request.request_id
        self.last_nonheartbeat_content = content
        self.last_nonheartbeat_reason = 0
        if request.operation == Operation.RELEASE_SESSION:
            self.last_nonheartbeat_result = 1
            self.session_active = False
            self.session_id = 0
            return self._decision(result=1, now_ms=now_ms)

        self.last_nonheartbeat_result = 3
        if request.operation == Operation.STOP:
            self.stop_latched = True
        return self._decision(result=3, new_command=True,
                              lease_expired=lease_expired, now_ms=now_ms)

    def complete(self, request_id: int, result: int, reason: int = 0) -> bool:
        """Latch terminal protocol completion for the current non-heartbeat ID."""
        if (request_id != self.last_nonheartbeat_request_id or
                self.last_nonheartbeat_result != 3 or result not in (1, 2)):
            return False
        self.last_nonheartbeat_result = result
        self.last_nonheartbeat_reason = reason
        return True


@dataclass(frozen=True)
class BridgeStatus:
    """Small offline view of the v39 bridge's response/heartbeat status fields."""

    response_request_id: int
    result: int
    reason: int
    heartbeat_token: int


class VisualRuntimeBridgeModel:
    """Offline model of the fail-closed bridge gate and result publication.

    Run-control requests pass through the session/replay guard, then complete
    as unavailable until the PLC prerequisites and action path are commissioned.
    This records their identity so retries cannot become new commands later. The
    model does not perform uploads, PLC I/O, or robot actions.
    """

    _RUN_CONTROLS_UNAVAILABLE = frozenset((
        Operation.RUN, Operation.STEP, Operation.PAUSE, Operation.RESUME,
        Operation.RESET_RUN,
    ))

    def __init__(self, session: ProtocolSessionModel | None = None) -> None:
        self.session = session or ProtocolSessionModel()
        self.response_request_id = 0
        self.result = 0
        self.reason = 0
        self.heartbeat_token = 0
        self.lease_remaining_ms = 0
        self.stop_active = False
        self.active_stop_request_id = 0

    @property
    def status(self) -> BridgeStatus:
        return BridgeStatus(
            response_request_id=self.response_request_id,
            result=self.result,
            reason=self.reason,
            heartbeat_token=self.heartbeat_token,
        )

    def _sync_pending_result(self) -> None:
        if (self.response_request_id == self.session.last_nonheartbeat_request_id and
                self.result == 3):
            self.result = self.session.last_nonheartbeat_result
            self.reason = self.session.last_nonheartbeat_reason

    def tick(self, *, now_ms: int, stop_on_lease_expiry: bool = False,
             stop_confirmed: bool = False) -> ProtocolDecision:
        """Model a bridge scan with no mailbox event, including lease expiry."""
        decision = self.session.tick(
            now_ms=now_ms, stop_on_lease_expiry=stop_on_lease_expiry,
            stop_confirmed=stop_confirmed,
        )
        self.lease_remaining_ms = decision.lease_remaining_ms
        self._sync_pending_result()
        return decision

    def process(self, request: ControlRequest, *, now_ms: int, boot_id: int,
                boot_identity_valid: bool, execution_busy: bool,
                stop_on_lease_expiry: bool = False,
                stop_confirmed: bool = False, envelope_valid: bool = True,
                validation_reason: int = 0) -> ProtocolDecision:
        """Process one event while preserving the ST bridge's separate status map."""
        if not envelope_valid:
            decision = self.session.process(
                request, now_ms=now_ms, boot_id=boot_id,
                boot_identity_valid=boot_identity_valid,
                execution_busy=execution_busy,
                stop_on_lease_expiry=stop_on_lease_expiry,
                stop_confirmed=stop_confirmed,
                envelope_valid=False, validation_reason=validation_reason,
            )
        elif (request.operation == Operation.STOP and self.stop_active and
              request.request_id != self.session.last_nonheartbeat_request_id):
            decision = self.session.tick(
                now_ms=now_ms, stop_on_lease_expiry=stop_on_lease_expiry,
                stop_confirmed=stop_confirmed,
            )
            self.lease_remaining_ms = decision.lease_remaining_ms
            self.response_request_id = request.request_id
            self.result = 2
            self.reason = 5
            self._sync_pending_result()
            return decision
        else:
            decision = self.session.process(
                request, now_ms=now_ms, boot_id=boot_id,
                boot_identity_valid=boot_identity_valid,
                execution_busy=execution_busy,
                stop_on_lease_expiry=stop_on_lease_expiry,
                stop_confirmed=stop_confirmed,
            )
            if (decision.new_command and
                    request.operation in self._RUN_CONTROLS_UNAVAILABLE):
                # Preserve request/session/replay identity before applying the
                # bridge capability gate. No Sequencer or adapter action runs.
                self.session.complete(request.request_id, 2, 14)
                decision = self.session.tick(
                    now_ms=now_ms, stop_on_lease_expiry=stop_on_lease_expiry,
                    stop_confirmed=stop_confirmed,
                )

        self.lease_remaining_ms = decision.lease_remaining_ms
        if request.operation != Operation.HEARTBEAT:
            self.response_request_id = request.request_id
            if not envelope_valid:
                self.result = 2
                self.reason = validation_reason
            elif decision.reason != 0:
                self.result = 2
                self.reason = decision.reason
            elif self.session.last_nonheartbeat_request_id == request.request_id:
                self.result = self.session.last_nonheartbeat_result
                self.reason = self.session.last_nonheartbeat_reason
            else:
                self.result = 2
                self.reason = 4

        if request.operation == Operation.STOP and decision.new_command:
            self.stop_active = True
            self.active_stop_request_id = request.request_id

        if self.session.last_heartbeat_token != 0:
            self.heartbeat_token = self.session.last_heartbeat_token
        self._sync_pending_result()
        return decision

    def complete(self, request_id: int, result: int, reason: int = 0) -> bool:
        """Apply the delayed completion latch and update the matching map entry."""
        completed = self.session.complete(request_id, result, reason)
        if completed and request_id == self.active_stop_request_id:
            self.stop_active = False
        self._sync_pending_result()
        return completed

    def to_control_result(self, *, boot_id: int,
                          store: ProgramImageStore | None = None) -> ControlResult:
        """Build the exact v39 control-result shape from modeled bridge state."""
        image_store = store or ProgramImageStore()
        session_id = self.session.session_id if self.session.session_active else 0
        lease_remaining = min(0xFFFF, self.lease_remaining_ms) if session_id else 0
        return ControlResult(
            capabilities=0,
            max_instructions=256,
            instruction_words=24,
            max_chunk_words=120,
            boot_id=boot_id,
            session_id=session_id,
            completed_request_id=self.response_request_id,
            result=self.result,
            reason=self.reason,
            staging_upload_id=image_store.upload_id,
            next_chunk_index=image_store.next_chunk_index,
            received_words=image_store.staging_upload_words,
            active_revision=image_store.active_revision,
            active_crc32=image_store.active_crc32,
            calibration_fingerprint=0,
            tool_fingerprint=0,
            command_owner=0,
            lease_remaining_ms=lease_remaining,
            heartbeat_token=self.heartbeat_token,
            upload_state=image_store.upload_state,
        )


@dataclass(frozen=True)
class BootClockSnapshot:
    """Offline mirror of the PLC persistent boot-generation/tick contract."""

    boot_id: int
    now_ms: int
    identity_valid: bool
    generation_exhausted: bool


class PersistentBootClockModel:
    """Application-start counter model; persistence itself is target-owned."""

    def __init__(self, persisted_generation: int) -> None:
        if not 0 <= persisted_generation <= 0xFFFF_FFFF:
            raise ValueError("persisted generation must be a U32")
        self.generation = persisted_generation
        self.started = False
        self.commissioned_at_start = False
        self.exhausted = False

    def sample(self, *, now_ms: int, persistence_commissioned: bool) -> BootClockSnapshot:
        if not 0 <= now_ms <= 0xFFFF_FFFF:
            raise ValueError("now_ms must be a modulo-U32 millisecond tick")
        if not self.started:
            self.started = True
            self.commissioned_at_start = persistence_commissioned
            if self.commissioned_at_start:
                if self.generation == 0xFFFF_FFFF:
                    self.exhausted = True
                else:
                    self.generation += 1
        return BootClockSnapshot(
            boot_id=self.generation,
            now_ms=now_ms,
            identity_valid=(
                self.commissioned_at_start and self.generation != 0 and not self.exhausted
            ),
            generation_exhausted=self.exhausted,
        )


class RuntimeSnapshotPublishModel:
    """Offline reference for the PLC odd/even 64-WORD runtime publisher."""

    _MAX_EVEN_GENERATION = 0xFFFF_FFFE

    def __init__(self, generation: int = 0) -> None:
        if generation < 0 or generation > self._MAX_EVEN_GENERATION or generation & 1:
            raise ValueError("published generation must be an even U32")
        self.generation = generation

    def publish(self, runtime_source: tuple[int, ...], input_image: list[int]) -> tuple[tuple[int, ...], ...]:
        """Return each observable intermediate snapshot, then publish the final even image."""
        from .protocol import RUNTIME_MAGIC, RUNTIME_VERSION

        if len(runtime_source) != 64 or len(input_image) != 320:
            raise ValueError("publisher requires a 64-WORD payload and 320-WORD input image")
        if any(not 0 <= word <= 0xFFFF for word in runtime_source):
            raise ValueError("runtime payload values must be WORDs")
        if runtime_source[0:2] != (RUNTIME_MAGIC, RUNTIME_VERSION):
            raise ValueError("runtime magic/version mismatch")
        if self.generation >= self._MAX_EVEN_GENERATION:
            raise OverflowError("snapshot generation exhausted; a new boot identity is required")

        next_generation = self.generation + 2
        in_progress = next_generation - 1
        states: list[tuple[int, ...]] = []

        def marker(value: int) -> tuple[int, int]:
            return ((value >> 16) & 0xFFFF, value & 0xFFFF)

        def capture() -> None:
            states.append(tuple(input_image[256:320]))

        input_image[318:320] = marker(in_progress)
        capture()
        input_image[258:260] = marker(in_progress)
        capture()
        input_image[256:258] = runtime_source[0:2]
        input_image[260:318] = runtime_source[4:62]
        capture()
        input_image[318:320] = marker(next_generation)
        capture()
        input_image[258:260] = marker(next_generation)
        capture()
        self.generation = next_generation
        return tuple(states)
