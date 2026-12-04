"""Nonblocking interpreter for the safe Direct PSoC sequence subset.

The runner owns no socket or service. Its caller supplies the panel's existing
action queue, telemetry snapshot, session identity, and operator safety gates.
"""

from __future__ import annotations

import copy
import logging
import math
import re
import secrets
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable

from ..hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    PHYSICAL_DO_CHANNEL_COUNT,
    normalize_damaged_do_channels,
)
from ..payload_tag import encode_payload_tag
from ..payload_inference import (
    PAYLOAD_INFERENCE_ERROR,
    PAYLOAD_INFERENCE_VALID,
    PayloadInferenceResult,
)
from ..psoc_direct import (
    CMD_MOVE_J,
    DO_RELAY_SYNC_READY,
    MOTION_DONE,
    MOTION_FAULT,
)

STOP_ACTION_TIMEOUT_S = 5.0
DISARM_ACTION_TIMEOUT_S = 3.0
MOTION_IDLE_SETTLE_TIMEOUT_S = 2.0
PAYLOAD_INFERENCE_TIMEOUT_S = 5.0
RELAY_RECOVERY_TIMEOUT_S = 120.0
_DO_RELAY_UNSYNC_MESSAGE = (
    "LAN relay is not synchronized (IR81.7); DO command is blocked"
)
_UNSET_EVENT_VALUE = object()
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class DirectSequenceStatus:
    """Stable UI status for a Direct PSoC sequence run."""

    state: str
    mode: str
    current_block_id: str | None
    completed_blocks: int
    total_blocks: int
    message: str


@dataclass
class _RepeatFrame:
    blocks: tuple[dict[str, Any], ...]
    repetitions_left: int
    index: int = 0
    is_root: bool = False


class DirectPsocSequenceRunner:
    """Run one validated direct sequence through an injected async queue."""

    # An unresolved STOP/disarm outcome must keep the document and physical
    # command surface locked; only an explicitly known terminal result unlocks.
    _ACTIVE_STATES = frozenset(("running", "stopping", "unresolved"))
    _FAILURE_SERVICE_STATES = frozenset(
        ("fault", "timeout", "timeout_stopping", "uncertain", "disconnected")
    )

    def __init__(
        self,
        *,
        queue_action: Callable[..., bool],
        snapshot_supplier: Callable[[], object | None],
        precondition: Callable[..., str | None],
        stop_allowed: Callable[[], bool],
        disarm_allowed: Callable[[], bool],
        session_supplier: Callable[[], object | None],
        connection_session_supplier: Callable[[], object | None] | None = None,
        motion_identity_supplier: Callable[[], object | None],
        armed_supplier: Callable[[], bool],
        status_changed: Callable[[DirectSequenceStatus], None],
        backend_mode: str = "direct_psoc",
        payload_tag_context: dict[str, int] | None = None,
        payload_estimate_is_good: Callable[[object], bool] | None = None,
        payload_presence_changed: Callable[[str], None] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if backend_mode not in {"direct_psoc", "codesys"}:
            raise ValueError("backend_mode must be 'direct_psoc' or 'codesys'")
        self.set_backend_mode(backend_mode)
        self._queue_action = queue_action
        self._snapshot_supplier = snapshot_supplier
        self._precondition = precondition
        self._stop_allowed = stop_allowed
        self._disarm_allowed = disarm_allowed
        self._session_supplier = session_supplier
        self._connection_session_supplier = connection_session_supplier
        self._motion_identity_supplier = motion_identity_supplier
        self._armed_supplier = armed_supplier
        self._status_changed = status_changed
        self._payload_estimate_is_good = payload_estimate_is_good
        self._payload_presence_changed = payload_presence_changed
        self._clock = monotonic

        self._state = "idle"
        self._run_counter = 0
        self._action_counter = 0
        self._session: object | None = None
        self._connection_session: object | None = None
        self._require_connection_session = False
        self._frames: list[_RepeatFrame] = []
        self._sequence_loop_count = 1
        self._cycle = 1
        self._document: dict[str, Any] | None = None
        self._points: dict[str, dict[str, Any]] = {}
        self._current: dict[str, Any] | None = None
        self._next_block_occurrence = 0
        self._current_block_occurrence: int | None = None
        self._completed = 0
        self._total = 0
        self._current_deadline: float | None = None
        self._action_token: str | None = None
        self._action_deadline: float | None = None
        self._action_confirmed = False
        self._relay_recovery_pending = False
        self._relay_recovery_deadline: float | None = None
        self._relay_recovery_last_remaining_s: int | None = None
        self._relay_recovery_retried_current = False
        self._motion_ticket_before_action: object | None = None
        self._motion_busy_ticket: object | None = None
        self._motion_ticket: object | None = None
        self._motion_ack_received_at: float | None = None
        self._motion_axis_mask: int | None = None
        self._motion_done_confirmed = False
        self._motion_idle_deadline: float | None = None
        self._motion_idle_observation: tuple[int, object, object, object] | None = None
        self._motion_done_detail = ""
        self._payload_inference_deadline: float | None = None
        self._payload_inference_wait_announced = False
        self._payload_inference_boot_id: int | None = None
        self._last_payload_inference_detail = ""
        self._payload_estimate_result: PayloadInferenceResult | None = None
        self._payload_presence = "unknown"
        self._stop_token: str | None = None
        self._disarm_token: str | None = None
        self._stop_attempted = False
        self._stop_deadline: float | None = None
        self._disarm_deadline: float | None = None
        self._terminal_after_stop = "failed"
        self._abort_reason = ""
        self._damaged_do_channels = DEFAULT_DAMAGED_DO_CHANNELS
        self._payload_tag_context: dict[str, int] | None = None
        self._payload_tag_context_external = False
        self._pending_payload_tag_context: dict[str, int] | None = None
        self._initial_payload_tag_clear_for: str | None = None
        self._initial_payload_tag_clear_completed = False
        if payload_tag_context is not None:
            self.payload_tag_context = payload_tag_context

    @property
    def payload_tag_context(self) -> dict[str, int] | None:
        """Shared tag identity for an external chart, or ``None`` standalone."""
        return self._payload_tag_context

    @payload_tag_context.setter
    def payload_tag_context(self, context: dict[str, int] | None) -> None:
        if context is not None and not isinstance(context, dict):
            raise ValueError("payload_tag_context must be a mutable dictionary or None")
        self._payload_tag_context = context
        self._payload_tag_context_external = context is not None

    def set_backend_mode(self, backend_mode: str) -> None:
        """Select which explicitly validated count session owns future runs."""
        if backend_mode not in {"direct_psoc", "codesys"}:
            raise ValueError("backend_mode must be 'direct_psoc' or 'codesys'")
        if getattr(self, "_state", "idle") in self._ACTIVE_STATES:
            raise RuntimeError("Cannot change the sequence backend while a run is active")
        self.backend_mode = backend_mode
        self._backend_name = (
            "CODESYS OPC UA count" if backend_mode == "codesys" else "Direct PSoC"
        )
        self._token_prefix = (
            "codesys-count-sequence:" if backend_mode == "codesys" else "direct-sequence:"
        )

    @property
    def active(self) -> bool:
        return self._state in self._ACTIVE_STATES

    @property
    def state(self) -> str:
        return self._state

    @property
    def payload_presence(self) -> str:
        """Studio's logical payload estimate state; no physical sensor is read."""
        return self._payload_presence

    @property
    def payload_estimate_result(self) -> PayloadInferenceResult | None:
        """Latest valid result correlated to the active run's current lift only."""
        return self._payload_estimate_result

    def _set_payload_presence(self, value: str) -> None:
        if value not in {"unknown", "present", "no_payload"}:
            raise ValueError("payload presence must be unknown, present, or no_payload")
        if value == self._payload_presence:
            return
        self._payload_presence = value
        if self._payload_presence_changed is not None:
            self._payload_presence_changed(value)

    @property
    def stop_attempted(self) -> bool:
        """Whether this runner run has already made its one STOP attempt."""
        return self._stop_attempted

    @property
    def stop_terminal_confirmed(self) -> bool:
        """Whether STOP and required output release reached a known terminal state.

        This deliberately says nothing about physical robot motion. It is only a
        reliable ownership/release boundary for a hosted chart lease.
        """
        return bool(
            self._stop_attempted
            and self._state in {"stopped", "failed"}
            and self._stop_token is None
            and self._disarm_token is None
        )

    @property
    def current_block_id(self) -> str | None:
        if self._current is None:
            return None
        return self._visible_block_id(self._current)

    @property
    def relay_recovery_pending(self) -> bool:
        """Whether an operator may explicitly resume the current undispatched DO."""
        return self._relay_recovery_pending

    @staticmethod
    def _visible_block_id(block: dict[str, Any]) -> str:
        return str(block.get("_payload_capture_source_id", block.get("id", "?")))

    def owns_token(self, token: str) -> bool:
        return isinstance(token, str) and token.startswith(self._token_prefix)

    @property
    def damaged_do_channels(self) -> frozenset[int]:
        return self._damaged_do_channels

    def set_damaged_do_channels(self, channels: Iterable[int]) -> None:
        """Set one-based user-reported DO status while no sequence is active."""
        if self.active:
            raise ValueError("Cannot change damaged DO channels while a sequence is active")
        self._damaged_do_channels = normalize_damaged_do_channels(channels)

    def validate_document(
        self, document: object, *, check_tag_order: bool | None = None
    ) -> dict[str, Any]:
        """Validate and return a detached v1 document without starting it."""
        safe_document = self._validated_document(document)
        self._validate_subset(
            safe_document,
            check_tag_order=(
                not self._payload_tag_context_external
                if check_tag_order is None
                else check_tag_order
            ),
        )
        return copy.deepcopy(safe_document)

    def _prepare_payload_tag_context(self) -> None:
        if not self._payload_tag_context_external:
            self._payload_tag_context = {}
        context = self._payload_tag_context
        if context is None:
            self._payload_tag_context = context = {}
        if not context:
            context.update({
                "session_id": self._new_payload_tag_session_id(),
                "trial_id": 0,
                "revision": 0,
            })
            return
        if set(context) != {"session_id", "trial_id", "revision"}:
            raise ValueError("context must contain exactly session_id, trial_id, and revision")
        session_id = context["session_id"]
        trial_id = context["trial_id"]
        revision = context["revision"]
        if (
            type(session_id) is not int or not 1 <= session_id <= 0xFFFFFFFF
            or type(trial_id) is not int or not 0 <= trial_id <= 0xFFFFFFFF
            or type(revision) is not int or not 0 <= revision <= 0xFFFF
        ):
            raise ValueError("session_id, trial_id, or revision is outside its unsigned protocol range")

    @staticmethod
    def _new_payload_tag_session_id(*, avoid: int | None = None) -> int:
        session_id = secrets.randbelow(0xFFFFFFFF) + 1
        if session_id == avoid:
            session_id = 1 if avoid == 0xFFFFFFFF else avoid + 1
        return session_id

    @staticmethod
    def _prepare_document(document: dict[str, Any]) -> dict[str, Any]:
        """Expand Move Z capture/estimate annotations into private tag actions."""
        prepared = copy.deepcopy(document)
        used_ids = {
            prepared["document_id"],
            *(point["id"] for point in prepared["points"]),
            *(tool["id"] for tool in prepared["tools"]),
        }

        def collect_ids(nodes: list[dict[str, Any]]) -> None:
            for node in nodes:
                used_ids.add(node["id"])
                if node["type"] == "repeat":
                    collect_ids(node["children"])

        collect_ids(prepared["blocks"])

        def new_internal_id() -> str:
            while True:
                candidate = uuid.uuid4().hex
                if candidate not in used_ids:
                    used_ids.add(candidate)
                    return candidate

        def expand(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
            result: list[dict[str, Any]] = []
            for node in nodes:
                if node["type"] == "repeat":
                    copied = copy.deepcopy(node)
                    copied["children"] = expand(node["children"])
                    result.append(copied)
                    continue
                if node["type"] == "move_z_counts" and (
                    "payload_capture" in node or node.get("payload_estimate") is True
                ):
                    capture = node.get("payload_capture") or {
                        "mass_g": 0.0,
                        "mass_known": False,
                    }
                    result.append({
                        "id": new_internal_id(),
                        "type": "payload_tag",
                        "phase": "picking",
                        "mass_g": capture["mass_g"],
                        "mass_known": capture["mass_known"],
                        "timeout_ms": 2000,
                        "capture_move_z": True,
                        "payload_inference": node.get("payload_estimate") is True,
                        "_internal_payload_capture": True,
                        "_payload_capture_source_id": node["id"],
                    })
                    move = copy.deepcopy(node)
                    move.pop("payload_capture", None)
                    result.append(move)
                else:
                    result.append(copy.deepcopy(node))
            return result

        prepared["blocks"] = expand(prepared["blocks"])
        return prepared

    @staticmethod
    def _needs_payload_tag_context(nodes: list[dict[str, Any]]) -> bool:
        for node in nodes:
            if node["type"] == "payload_tag":
                return True
            if node["type"] == "move_z_counts" and (
                "payload_capture" in node or node.get("payload_estimate") is True
            ):
                return True
            if node["type"] == "repeat" and DirectPsocSequenceRunner._needs_payload_tag_context(
                node["children"]
            ):
                return True
        return False

    @staticmethod
    def _first_payload_tag_operation(
        nodes: list[dict[str, Any]],
    ) -> tuple[str, str | None] | None:
        """Return the first authored tag or automatic capture tag in execution order."""
        for node in nodes:
            kind = node["type"]
            if kind == "repeat":
                operation = DirectPsocSequenceRunner._first_payload_tag_operation(
                    node["children"]
                )
                if operation is not None:
                    return operation
            elif kind == "payload_tag":
                return "authored", None
            elif kind == "move_z_counts" and (
                "payload_capture" in node or node.get("payload_estimate") is True
            ):
                return "capture", str(node["id"])
        return None

    def readiness_reason(self, *, for_pending: bool = False) -> str | None:
        """Expose the same live safety gate used by start/tick to a chart host."""
        try:
            reason = self._precondition(for_pending=for_pending)
        except Exception as exc:
            return f"Sequence safety precondition could not be checked: {exc}"
        if reason:
            return str(reason)
        if self.backend_mode != "codesys":
            try:
                armed = self._armed_supplier()
            except Exception as exc:
                return f"Direct service armed state could not be checked: {exc}"
            if armed is not True:
                return "Direct PSoC service is not armed/confirmed"
        return None

    def request_external_stop(
        self,
        reason: str,
        *,
        expected_session: object,
        expected_connection_session: object,
    ) -> bool:
        """Use the normal one-shot STOP/disarm path when no child is running.

        This is for an SFC host that still owns a chart lease during DI waits or
        after a rejected next-child start. A known terminal failure may be
        stopped only if that child run never attempted STOP. An unresolved or
        already-stopped run is never retried.
        """
        if self.active or self._state in {"stopping", "unresolved", "stopped"}:
            return False
        if self._state not in {"idle", "completed", "failed"} or self._stop_attempted:
            return False

        try:
            live_session = self._session_supplier()
            live_connection = (
                self._connection_session_supplier()
                if self._connection_session_supplier is not None
                else live_session
            )
        except Exception:
            return False
        if (
            expected_session is None
            or expected_connection_session is None
            or live_session != expected_session
            or live_connection != expected_connection_session
        ):
            return False

        # Establish a fresh runner correlation generation without passing
        # through start(), which would require an executable child document.
        self._run_counter += 1
        self._action_counter = 0
        self._session = expected_session
        self._connection_session = expected_connection_session
        self._frames = []
        self._sequence_loop_count = 1
        self._cycle = 1
        self._document = None
        self._points = {}
        self._current = None
        self._next_block_occurrence = 0
        self._current_block_occurrence = None
        self._completed = 0
        self._total = 0
        self._current_deadline = None
        self._action_token = None
        self._action_deadline = None
        self._action_confirmed = False
        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._relay_recovery_retried_current = False
        self._motion_ticket_before_action = None
        self._clear_motion_ownership()
        self._stop_token = None
        self._disarm_token = None
        self._stop_deadline = None
        self._disarm_deadline = None
        self._stop_attempted = False
        self._require_connection_session = True
        self._state = "running"
        # This stop run keeps checking the captured connection; a later start
        # explicitly selects hosted identity checking or legacy behavior again.
        self._begin_abort(str(reason) or "Hosted SFC controlled stop", terminal_state="stopped")
        return True

    def start(
        self,
        document: object,
        *,
        confirmed_exclusive_control: bool,
        expected_session: object = _UNSET_EVENT_VALUE,
        expected_connection_session: object = _UNSET_EVENT_VALUE,
    ) -> bool:
        """Validate, copy, and schedule a run after all explicit gates pass."""
        if (expected_session is _UNSET_EVENT_VALUE) != (
            expected_connection_session is _UNSET_EVENT_VALUE
        ):
            self._emit_rejected("Expected control and connection identities must be supplied together.")
            return False
        if self.active:
            self._emit_rejected(f"A {self._backend_name} sequence is already active.")
            return False
        if confirmed_exclusive_control is not True:
            self._emit_rejected(
                "Start requires explicit confirmation that all other command producers are stopped."
            )
            return False
        try:
            safe_document = self.validate_document(document)
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self._emit_rejected(str(exc))
            return False

        requires_payload_inference = self._needs_payload_inference(safe_document["blocks"])
        if requires_payload_inference:
            try:
                capability_snapshot = self._snapshot_supplier()
            except Exception:
                capability_snapshot = None
            if not getattr(capability_snapshot, "payload_inference_supported", False):
                backend_source = (
                    "Direct PSoC firmware"
                    if self.backend_mode == "direct_psoc"
                    else "CODESYS OPC UA count backend"
                )
                self._emit_rejected(
                    f"Start blocked: {backend_source} does not advertise the payload inference capability."
                )
                return False
            baseline_result = getattr(capability_snapshot, "payload_inference", None)
            baseline_boot = getattr(baseline_result, "producer_boot", None)
            self._payload_inference_boot_id = (
                baseline_boot
                if type(baseline_boot) is int and baseline_boot > 0
                else None
            )
        else:
            self._payload_inference_boot_id = None

        session = self._session_supplier()
        if session is None:
            self._emit_rejected(
                f"Start blocked: a live {self._backend_name} session is not established."
            )
            return False
        connection_session = (
            self._connection_session_supplier()
            if self._connection_session_supplier is not None
            else session
        )
        if connection_session is None:
            self._emit_rejected(
                f"Start blocked: the live {self._backend_name} transport identity is unavailable."
            )
            return False
        if expected_session is not _UNSET_EVENT_VALUE and (
            session != expected_session or connection_session != expected_connection_session
        ):
            self._emit_rejected(
                "Start blocked: live control/transport identities no longer match the hosted chart lease."
            )
            return False
        if expected_session is not _UNSET_EVENT_VALUE:
            try:
                current_session = self._session_supplier()
                current_connection_session = (
                    self._connection_session_supplier()
                    if self._connection_session_supplier is not None
                    else current_session
                )
            except Exception:
                current_session = current_connection_session = None
            if (
                current_session != expected_session
                or current_connection_session != expected_connection_session
            ):
                self._emit_rejected(
                    "Start blocked: hosted chart control/transport identity changed during admission."
                )
                return False
        require_connection_session = expected_session is not _UNSET_EVENT_VALUE
        reason = self._precondition(for_pending=False)
        if reason:
            self._emit_rejected(f"Start blocked: {reason}")
            return False
        initial_capture_clear_for: str | None = None
        if self._needs_payload_tag_context(safe_document["blocks"]):
            try:
                self._prepare_payload_tag_context()
            except ValueError as exc:
                self._emit_rejected(f"Start blocked: invalid payload tag context: {exc}")
                return False
            context = self._payload_tag_context
            first_tag_operation = self._first_payload_tag_operation(
                safe_document["blocks"]
            )
            if (
                first_tag_operation is not None
                and first_tag_operation[0] == "capture"
                and context is not None
                and context["trial_id"] == 0
                and context["revision"] == 0
            ):
                initial_capture_clear_for = first_tag_operation[1]
        safe_document = self._prepare_document(safe_document)

        self._run_counter += 1
        self._action_counter = 0
        self._document = safe_document
        self._points = {point["id"]: point for point in safe_document["points"]}
        self._sequence_loop_count = safe_document.get("sequence_loop_count", 1)
        self._cycle = 1
        blocks = tuple(safe_document["blocks"])
        self._frames = [
            _RepeatFrame(blocks, self._sequence_loop_count, is_root=True)
        ]
        self._initial_payload_tag_clear_for = initial_capture_clear_for
        self._initial_payload_tag_clear_completed = False
        self._payload_inference_deadline = None
        self._payload_inference_wait_announced = False
        self._last_payload_inference_detail = ""
        self._payload_estimate_result = None
        self._session = session
        self._connection_session = connection_session
        self._require_connection_session = require_connection_session
        self._current = None
        self._next_block_occurrence = 0
        self._current_block_occurrence = None
        self._completed = 0
        cycle_blocks = self._count_executable_blocks(blocks)
        self._total = (
            0 if self._sequence_loop_count == 0
            else cycle_blocks * self._sequence_loop_count
        )
        self._current_deadline = None
        self._action_token = None
        self._action_deadline = None
        self._action_confirmed = False
        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._pending_payload_tag_context = None
        self._motion_ticket_before_action = None
        self._motion_busy_ticket = None
        self._motion_ticket = None
        self._motion_ack_received_at = None
        self._motion_axis_mask = None
        self._motion_done_confirmed = False
        self._motion_idle_deadline = None
        self._motion_idle_observation = None
        self._motion_done_detail = ""
        self._stop_token = None
        self._disarm_token = None
        # Only a fully admitted run opens a new STOP-attempt scope. A rejected
        # restart leaves the prior confirmed terminal STOP and its identities
        # intact for the hosted adapter to resolve that lease correctly.
        self._stop_attempted = False
        self._stop_deadline = None
        self._disarm_deadline = None
        self._abort_reason = ""
        self._state = "running"
        self._emit(
            "running",
            "Sequence scheduled. DO steps wait for matching Modbus responses; moves wait for correlated controller DONE feedback.",
        )
        self.tick()
        return self._state == "running"

    def request_stop(self, reason: str = "Operator stopped the sequence") -> bool:
        """Preempt a run once, then release the watchdog through the service."""
        if self._state == "stopping":
            return False
        if self._state != "running":
            return False
        self._begin_abort(reason, terminal_state="stopped")
        return True

    def resume_relay_recovery(self) -> bool:
        """Queue the same DO after operator confirmation and fresh relay-ready telemetry."""
        if not self._relay_recovery_pending or self._state != "running":
            return False

        now = self._clock()
        deadline = self._relay_recovery_deadline
        if deadline is None or now >= deadline:
            self._begin_abort(
                "LAN RELAY RECOVERY: the 120-second recovery window expired; the DO was not retried.",
                terminal_state="failed",
            )
            return False
        if not self._same_run_identity():
            self._begin_abort(
                "Direct PSoC control session changed during LAN relay recovery; the DO was not retried.",
                terminal_state="failed",
            )
            return False
        try:
            reason = self._precondition(for_pending=False)
        except Exception as exc:
            reason = f"Sequence safety precondition could not be checked: {exc}"
        if reason:
            self._begin_abort(
                f"LAN RELAY RECOVERY: safety gate closed before resume: {reason}",
                terminal_state="failed",
            )
            return False
        try:
            armed = self._armed_supplier()
        except Exception:
            armed = False
        if armed is not True:
            self._begin_abort(
                "LAN RELAY RECOVERY: Direct PSoC service is no longer armed/confirmed; the DO was not retried.",
                terminal_state="failed",
            )
            return False
        if not self._relay_sync_ready(now):
            return False
        if (
            self.backend_mode != "direct_psoc"
            or self._current is None
            or self._current["type"] not in {"set_do", "set_do_group"}
        ):
            self._begin_abort(
                "LAN RELAY RECOVERY: current block is not the original Direct PSoC DO; no retry was made.",
                terminal_state="failed",
            )
            return False

        try:
            command, args, timeout_ms = self._translate(self._current)
        except (ValueError, KeyError, TypeError) as exc:
            self._begin_abort(
                f"LAN RELAY RECOVERY: block {self.current_block_id} could not be revalidated: {exc}",
                terminal_state="failed",
            )
            return False
        if command not in {"write_do", "write_do_group"}:
            self._begin_abort(
                "LAN RELAY RECOVERY: current block no longer translates to a DO write; no retry was made.",
                terminal_state="failed",
            )
            return False

        self._action_counter += 1
        token = f"{self._token_prefix}{self._run_counter}:action:{self._action_counter}"
        if not self._queue(command, args, token):
            self._begin_abort(
                f"LAN RELAY RECOVERY: action queue rejected block {self.current_block_id}; no further retry was made.",
                terminal_state="failed",
            )
            return False

        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._relay_recovery_retried_current = True
        self._action_token = token
        self._action_deadline = now + timeout_ms / 1000.0
        self._action_confirmed = False
        self._emit(
            "running",
            f"LAN RELAY RECOVERY: operator confirmed fresh relay synchronization; block {self.current_block_id} was queued once. Waiting for its exact Modbus write response; physical output state is unmeasured.",
        )
        return True

    def _relay_sync_ready(self, now: float) -> bool:
        if self.backend_mode != "direct_psoc":
            return False
        try:
            snapshot = self._snapshot_supplier()
            freshness = getattr(snapshot, "input_word_fresh", None)
            gateway_status = getattr(snapshot, "gateway_status", None)
            return bool(
                snapshot is not None
                and callable(freshness)
                and freshness(81, now) is True
                and type(gateway_status) is int
                and gateway_status & DO_RELAY_SYNC_READY
            )
        except Exception:
            return False

    def _tick_relay_recovery(self, now: float) -> None:
        deadline = self._relay_recovery_deadline
        if deadline is None or now >= deadline:
            self._begin_abort(
                "LAN RELAY RECOVERY: the 120-second recovery window expired; the DO was not retried.",
                terminal_state="failed",
            )
            return
        self._emit_relay_recovery_wait(now)

    def _emit_relay_recovery_wait(self, now: float) -> None:
        deadline = self._relay_recovery_deadline
        if deadline is None:
            return
        remaining_s = max(1, math.ceil(deadline - now))
        if remaining_s == self._relay_recovery_last_remaining_s:
            return
        self._relay_recovery_last_remaining_s = remaining_s
        self._emit(
            "running",
            f"LAN RELAY RECOVERY: block {self.current_block_id}'s DO was rejected before a Modbus write because fresh IR81.7 reported unsynchronized. No command was sent. Confirm the physical relay path, then resume this same block; waiting {remaining_s}s, maximum {int(RELAY_RECOVERY_TIMEOUT_S)}s.",
        )

    def on_transport_ending(self, message: str = "Connection is closing") -> None:
        """Stop local advancement while the existing worker owns shutdown."""
        self._set_payload_presence("unknown")
        if not self.active or self._state == "unresolved":
            return
        self._action_token = None
        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._relay_recovery_retried_current = False
        self._clear_motion_ownership()
        self._stop_token = None
        self._disarm_token = None
        self._state = "unresolved"
        self._emit(
            "unresolved",
            f"{message}. Sequence stopped; the physical STOP/output outcome is unknown.",
        )

    def on_service_fault(self, message: str) -> None:
        if self._state == "running":
            self._begin_abort(message, terminal_state="failed")

    def on_service_busy(
        self,
        *,
        motion_identity: object = _UNSET_EVENT_VALUE,
        service_session: object = _UNSET_EVENT_VALUE,
    ) -> bool:
        """Accept busy only when its published identity belongs to this move."""
        if self._state != "running":
            return False

        # No-argument calls are retained for older focused runner fixtures. The
        # panel always supplies publication-time values; explicit missing
        # metadata must fail closed instead of borrowing a newer live identity.
        if motion_identity is _UNSET_EVENT_VALUE and service_session is _UNSET_EVENT_VALUE:
            try:
                identity = self._motion_identity_supplier()
            except Exception:
                identity = None
            event_session = (self._connection_session_supplier() if self.backend_mode == "codesys" and self._connection_session_supplier is not None else self._session_supplier())
        elif motion_identity is _UNSET_EVENT_VALUE or service_session is _UNSET_EVENT_VALUE:
            identity = None
            event_session = None
        else:
            identity = motion_identity
            event_session = service_session

        if not self._same_run_identity():
            self._begin_abort(
                "Direct PSoC TCP session changed or was lost", terminal_state="failed"
            )
            return False
        if event_session is None:
            self.on_service_fault(
                self._motion_boundary_detail(
                    "Direct service busy publication omitted its session identity"
                )
                if self._motion_done_confirmed
                else (
                    "Direct service busy publication omitted its session identity "
                    f"during block {self.current_block_id or '?'}"
                )
            )
            return False
        if event_session != (self._connection_session if self.backend_mode == "codesys" else self._session):
            # Delayed publications from a prior connection cannot own this run.
            return False

        is_move = self._current is not None and self._current["type"] in {
            "move_xy_counts", "move_z_counts", "move_xyz_counts"
        }
        if is_move and self._motion_ticket is not None:
            if identity == self._motion_ticket:
                # Any newer busy state invalidates an earlier idle observation,
                # including one received before fresh DONE feedback.
                self._motion_idle_observation = None
                return True
        elif is_move and self._action_token is not None:
            if self._validate_motion_ticket(identity) is None:
                if self._motion_busy_ticket is None:
                    self._motion_busy_ticket = identity
                if identity == self._motion_busy_ticket:
                    return True

        self.on_service_fault(
            f"Direct service became busy during block {self.current_block_id or '?'} without an owned sequence motion"
        )
        return False

    @staticmethod
    def _needs_payload_inference(nodes: list[dict[str, Any]]) -> bool:
        return any(
            (
                node["type"] == "move_z_counts"
                and node.get("payload_estimate") is True
            )
            or (
                node["type"] == "repeat"
                and DirectPsocSequenceRunner._needs_payload_inference(node["children"])
            )
            for node in nodes
        )

    def on_service_idle(
        self,
        command_status: str,
        *,
        motion_identity: object = _UNSET_EVENT_VALUE,
        service_session: object = _UNSET_EVENT_VALUE,
    ) -> bool:
        """Remember an emission-time idle publication for this exact move ticket."""
        if self._state != "running":
            return False
        if (
            motion_identity is _UNSET_EVENT_VALUE
            or service_session is _UNSET_EVENT_VALUE
            or self._current is None
            or self._current["type"] not in {
                "move_xy_counts", "move_z_counts", "move_xyz_counts"
            }
            or self._motion_ticket is None
            or self._current_block_occurrence is None
            or str(command_status).strip().lower() != "done"
        ):
            return False
        if not self._same_run_identity():
            self._begin_abort(
                "Direct PSoC TCP session changed or was lost", terminal_state="failed"
            )
            return False
        expected_session = self._connection_session if self.backend_mode == "codesys" else self._session
        if service_session != expected_session or motion_identity != self._motion_ticket:
            return False
        self._motion_idle_observation = (
            self._run_counter,
            self._current_block_occurrence,
            self._session,
            self._motion_ticket,
        )
        return True

    def on_action_finished(self, token: str, ok: bool, message: str) -> bool:
        """Accept only a current run/action token; old and late tokens are inert."""
        if token == self._stop_token and self._state == "stopping":
            if not self._same_run_identity():
                self._finish_stop_unknown(
                    f"{self._abort_reason} STOP ALL result arrived after the control session changed; physical outcome is unknown and no retry was made."
                )
                return True
            self._stop_token = None
            self._stop_deadline = None
            if not ok:
                self._finish_stop_unknown(
                    f"{self._abort_reason} STOP ALL outcome is unknown ({message}); it was not retried and disarm was not requested."
                )
                return True
            self._queue_disarm_after_stop()
            return True

        if token == self._disarm_token and self._state == "stopping":
            if self.backend_mode == "codesys":
                session_valid = (
                    self._same_connection_session() and not self._same_session()
                )
            else:
                session_valid = self._same_run_identity()
            if not session_valid:
                self._finish_stop_unknown(
                    f"{self._abort_reason} disarm result arrived after the control session changed or release was not confirmed; output release is unknown and no retry was made."
                )
                return True
            self._disarm_token = None
            self._disarm_deadline = None
            if ok:
                self._finish_abort(
                    f"{self._abort_reason} STOP ALL Modbus exchange was confirmed and the Direct service disarmed. Physical terminal behavior remains unverified."
                    if self.backend_mode != "codesys"
                    else f"{self._abort_reason} STOP ALL command was confirmed and the CODESYS control owner was released. Physical terminal behavior remains unverified."
                )
            else:
                self._finish_stop_unknown(
                    f"{self._abort_reason} STOP ALL was confirmed, but Direct service disarm was not confirmed ({message}); output release is unknown. No retry was made."
                )
            return True

        if token != self._action_token or self._state != "running":
            return False
        if not self._same_run_identity():
            self._begin_abort(
                "The current control session changed before the block result arrived",
                terminal_state="failed",
            )
            return True

        now = self._clock()
        if self._action_deadline is not None and now >= self._action_deadline:
            self._action_token = None
            self._begin_abort(
                (
                    f"Timed out waiting for the initial payload tag clear before Move Z block {self.current_block_id}"
                    if self._current is not None
                    and self._current.get("_automatic_payload_tag_clear", False)
                    else f"Timed out waiting for block {self.current_block_id}'s Modbus write response"
                ),
                terminal_state="failed",
            )
            return True
        self._action_token = None
        if not ok:
            self._action_deadline = None
            if (
                self.backend_mode == "direct_psoc"
                and not self._require_connection_session
                and self._current is not None
                and self._current["type"] in {"set_do", "set_do_group"}
                and message == _DO_RELAY_UNSYNC_MESSAGE
                and not self._stop_attempted
                and not self._relay_recovery_retried_current
            ):
                self._relay_recovery_pending = True
                self._relay_recovery_deadline = now + RELAY_RECOVERY_TIMEOUT_S
                self._relay_recovery_last_remaining_s = None
                self._emit_relay_recovery_wait(now)
                return True
            self._begin_abort(
                (
                    f"Initial payload tag clear before Move Z block {self.current_block_id} failed: {message}"
                    if self._current is not None
                    and self._current.get("_automatic_payload_tag_clear", False)
                    else f"Block {self.current_block_id} Modbus operation failed: {message}"
                ),
                terminal_state="failed",
            )
            return True
        if (
            self._current is not None
            and self._current["type"] == "payload_tag"
            and self._current.get("payload_inference") is True
            and self._payload_tag_context is not None
        ):
            revision_match = re.search(r"\brevision=(\d+)\b", str(message))
            if revision_match is not None:
                revision = int(revision_match.group(1))
                if 1 <= revision <= 0xFFFF:
                    self._payload_tag_context["revision"] = revision
        if self._current is not None and self._current["type"] in {
            "move_xy_counts", "move_z_counts", "move_xyz_counts"
        }:
            try:
                ticket = self._motion_identity_supplier()
            except Exception:
                ticket = None
            reason = self._validate_motion_ticket(ticket)
            if reason:
                self._action_deadline = None
                self._begin_abort(reason, terminal_state="failed")
                return True
            if self._motion_busy_ticket is not None and ticket != self._motion_busy_ticket:
                self._action_deadline = None
                self._begin_abort(
                    f"Block {self.current_block_id} command ACK identity changed after its busy state",
                    terminal_state="failed",
                )
                return True
            self._motion_busy_ticket = None
            self._motion_ticket = ticket
            self._motion_ack_received_at = now
            self._emit(
                "running",
                f"Block {self.current_block_id} command exchange confirmed. Waiting for a fresh matching controller DONE; the Modbus ACK is not motion completion.",
            )
            return True

        self._action_deadline = None
        self._action_confirmed = True
        self._emit(
            "running",
            (
                f"Block {self.current_block_id} payload tag write response confirmed; "
                "the tag records intent and does not confirm physical payload handling."
                if self._current is not None and self._current["type"] == "payload_tag"
                else f"Block {self.current_block_id} Modbus write response confirmed; physical output/actuator terminal behavior is unmeasured."
            ),
        )
        return True

    def tick(self) -> None:
        """Advance at most one executable block per call; never waits or sleeps."""
        now = self._clock()
        if self._state == "stopping":
            self._tick_stopping(now)
            return
        if self._state != "running":
            return

        if not self._same_run_identity():
            self._begin_abort("Direct PSoC TCP session changed or was lost", terminal_state="failed")
            return
        pending = self._action_token is not None or self._motion_ticket is not None
        reason = self._precondition(for_pending=pending)
        if reason:
            self._begin_abort(f"Direct service safety gate closed: {reason}", terminal_state="failed")
            return
        if not self._armed_supplier():
            self._begin_abort("Direct PSoC service is no longer armed/confirmed", terminal_state="failed")
            return

        if self._relay_recovery_pending:
            self._tick_relay_recovery(now)
            return

        if self._current is None:
            self._load_next_block(now)
            return

        kind = self._current["type"]
        if kind in {"set_do", "set_do_group", "payload_tag"}:
            if self._action_deadline is not None and now >= self._action_deadline:
                self._begin_abort(
                    f"Timed out waiting for block {self.current_block_id}'s Modbus write response",
                    terminal_state="failed",
                )
            elif self._action_confirmed:
                detail = (
                    "Payload tag write response confirmed; the phase is intent metadata, not proof of pick or placement."
                    if kind == "payload_tag"
                    else "Modbus write response confirmed; physical terminal behavior is unmeasured."
                )
                self._complete_current(detail)
            return

        if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}:
            if self._motion_done_confirmed:
                self._tick_motion_idle(now)
            elif self._action_deadline is not None and now >= self._action_deadline:
                self._begin_abort(
                    f"Timed out waiting for block {self.current_block_id}'s correlated motion completion",
                    terminal_state="failed",
                )
            elif self._motion_ticket is not None:
                self._tick_motion(now)
            return

        if kind == "wait_time":
            if self._current_deadline is not None and now >= self._current_deadline:
                self._complete_current("Wait completed.")
            return

        # Full-subtree validation should make this unreachable. Fail closed if a
        # caller mutates internal state or a future schema adds a new kind.
        self._begin_abort(
            f"Unsupported Direct PSoC block reached at runtime: {kind!r}",
            terminal_state="failed",
        )

    def _validated_document(self, document: object) -> dict[str, Any]:
        from ..domain import execution_mode, uses_count_backend, validate_execution_mode, validate_project

        if isinstance(document, dict):
            raw = document
        elif isinstance(getattr(document, "data", None), dict):
            raw = document.data
        elif callable(getattr(document, "to_mapping", None)):
            raw = document.to_mapping()
        else:
            raise ValueError(f"{self._backend_name} sequence requires a program document.")

        if raw.get("simulation_only") is True:
            raise ValueError(
                f"{self._backend_name} start is blocked because this document is marked simulation-only."
            )
        try:
            validated = validate_project(raw)
        except Exception as exc:
            raise ValueError(f"Program document validation failed: {exc}") from exc
        mode = execution_mode(validated)
        if self.backend_mode == "codesys" and (
            mode != "codesys" or not uses_count_backend(validated)
        ):
            raise ValueError(
                "CODESYS OPC UA count runner requires an explicit "
                "codesys_execution='encoder_counts' profile; Cartesian CODESYS "
                "documents remain unsupported by the count backend."
            )
        if self.backend_mode == "direct_psoc" and mode != "direct_psoc":
            raise ValueError(
                f"Direct PSoC runner requires execution mode 'direct_psoc'; this document selects {mode!r} (legacy documents default to CodeSys)."
            )
        blockers = validate_execution_mode(
            validated,
            self.backend_mode,
            damaged_do_channels=self._damaged_do_channels,
            allow_hosted_codesys_count_payload_estimate=(
                self.backend_mode == "codesys" and uses_count_backend(validated)
            ),
        )
        if blockers:
            raise ValueError(f"{self._backend_name} execution blocked: " + " ".join(blockers))
        # validate_project returns a detached copy; keep another private copy so
        # editing the source document cannot change an active run.
        return copy.deepcopy(validated.data)

    @staticmethod
    def _validate_subset(
        document: dict[str, Any], *, check_tag_order: bool = True
    ) -> None:
        loop_count = document.get("sequence_loop_count", 1)
        if type(loop_count) is not int or not 0 <= loop_count <= 1000:
            raise ValueError("sequence_loop_count must be an integer from 0 through 1000.")
        has_tag_trial = False

        def visit(nodes: list[dict[str, Any]], depth: int = 0) -> None:
            nonlocal has_tag_trial
            for node in nodes:
                kind = node["type"]
                if kind == "repeat":
                    count = node["count"]
                    if type(count) is not int or not 1 <= count <= 100 or depth >= 4:
                        raise ValueError(f"Block {node['id']}: repeat exceeds Direct schema bounds.")
                    visit(node["children"], depth + 1)
                    continue
                if kind not in {
                    "set_do", "set_do_group", "wait_time",
                    "move_xy_counts", "move_z_counts", "move_xyz_counts",
                    "payload_tag",
                }:
                    raise ValueError(
                        f"Block {node['id']}: Direct PSoC cannot execute {kind!r}."
                    )
                if kind == "set_do_group":
                    channels = node["channels"]
                    if (
                        not isinstance(channels, list)
                        or not channels
                        or any(type(channel) is not int or not 1 <= channel <= 4 for channel in channels)
                        or len(channels) != len(set(channels))
                    ):
                        raise ValueError(
                            f"Block {node['id']}: DO group channels must be unique physical channels from 1 through 4."
                        )
                if check_tag_order and kind == "move_z_counts" and (
                    "payload_capture" in node or node.get("payload_estimate") is True
                ):
                    has_tag_trial = True
                if check_tag_order and kind == "payload_tag":
                    phase = node["phase"]
                    if phase == "picking":
                        has_tag_trial = True
                    elif phase == "clear":
                        has_tag_trial = False
                    elif not has_tag_trial:
                        raise ValueError(
                            f"Block {node['id']}: payload_tag phase {phase!r} requires a preceding picking tag."
                        )

        visit(document["blocks"])

    @staticmethod
    def _count_executable_blocks(blocks: tuple[dict[str, Any], ...]) -> int:
        total = 0
        for node in blocks:
            if node["type"] == "repeat":
                child_count = DirectPsocSequenceRunner._count_executable_blocks(
                    tuple(node["children"])
                )
                total += node["count"] * child_count
            elif not node.get("_internal_payload_capture", False):
                total += 1
        return total

    def _load_next_block(self, now: float) -> None:
        block = self._next_leaf()
        if block is None:
            self._state = "completed"
            self._current_block_occurrence = None
            self._emit(
                "completed",
                "Sequence blocks and waits completed. Modbus write echoes do not prove actuator or robot terminal behavior."
                + (f" {self._last_payload_inference_detail}" if self._last_payload_inference_detail else ""),
            )
            return
        if (
            block.get("_internal_payload_capture", False)
            and self._initial_payload_tag_clear_for is not None
            and not self._initial_payload_tag_clear_completed
        ):
            # Defer the owner reset until execution reaches the first capture,
            # then put the private capture tag back at the front of traversal.
            # The completion flag is set only after the clear response arrives.
            self._frames.append(_RepeatFrame((block,), 1))
            block = {
                "id": f"initial_payload_clear_{self._initial_payload_tag_clear_for}",
                "type": "payload_tag",
                "phase": "clear",
                "mass_g": 0.0,
                "mass_known": False,
                "timeout_ms": 2000,
                "_automatic_payload_tag_clear": True,
                "_payload_capture_source_id": self._initial_payload_tag_clear_for,
            }
        is_internal_capture = block.get("_internal_payload_capture", False)
        is_initial_payload_clear = block.get("_automatic_payload_tag_clear", False)
        if is_internal_capture:
            # Reserve the visible MoveZ occurrence without counting the private
            # metadata write as a second editor step.
            self._current_block_occurrence = self._next_block_occurrence + 1
        elif is_initial_payload_clear:
            # This serialized context reset is runtime setup, not an editor step
            # or a motion occurrence.
            self._current_block_occurrence = None
        else:
            self._next_block_occurrence += 1
            self._current_block_occurrence = self._next_block_occurrence
        self._current = block
        if block.get("payload_estimate") is True:
            # Do not let a previous lift's valid estimate qualify this one.
            self._payload_estimate_result = None
        self._relay_recovery_retried_current = False
        self._current_deadline = None
        kind = block["type"]
        if kind == "wait_time":
            self._current_deadline = now + block["duration_ms"] / 1000.0
            self._emit("running", f"Waiting {block['duration_ms']} ms.")
            return

        try:
            self._pending_payload_tag_context = None
            command, args, timeout_ms = self._translate(block)
        except (ValueError, KeyError, TypeError) as exc:
            self._pending_payload_tag_context = None
            self._begin_abort(f"Block {self.current_block_id or '?'} is invalid: {exc}", terminal_state="failed")
            return
        self._motion_ticket = None
        self._motion_ack_received_at = None
        self._motion_axis_mask = None
        self._motion_ticket_before_action = None
        self._motion_busy_ticket = None
        self._motion_done_confirmed = False
        self._motion_idle_deadline = None
        self._motion_idle_observation = None
        self._motion_done_detail = ""
        if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}:
            try:
                self._motion_ticket_before_action = self._motion_identity_supplier()
            except Exception:
                self._begin_abort(
                    f"Block {block['id']} could not read the current Direct motion identity",
                    terminal_state="failed",
                )
                return
            self._motion_axis_mask = {
                "move_xy_counts": 0x03,
                "move_z_counts": 0x04,
                "move_xyz_counts": 0x07,
            }[kind]
        self._action_counter += 1
        token = f"{self._token_prefix}{self._run_counter}:action:{self._action_counter}"
        if not self._queue(command, args, token):
            self._pending_payload_tag_context = None
            self._begin_abort(
                (
                    f"Action queue rejected the initial payload tag clear before Move Z block {self.current_block_id or '?'}; no later block will run"
                    if is_initial_payload_clear
                    else f"Action queue rejected block {self.current_block_id or '?'}; no later block will run"
                ),
                terminal_state="failed",
            )
            return
        if self._pending_payload_tag_context is not None:
            if self._payload_tag_context is None:
                self._begin_abort(
                    f"Block {block['id']} lost its payload tag context before dispatch",
                    terminal_state="failed",
                )
                return
            self._payload_tag_context.update(self._pending_payload_tag_context)
            self._pending_payload_tag_context = None
        self._action_token = token
        self._action_deadline = now + timeout_ms / 1000.0
        self._action_confirmed = False
        self._emit(
            "running",
            (
                f"Block {self.current_block_id} queued. Waiting for its exact transport response and correlated motion DONE."
                if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}
                else (
                    f"Block {self.current_block_id} queued. Waiting for its exact Modbus write response; "
                    "the payload tag records intent and does not confirm physical handling."
                    if kind == "payload_tag"
                    else f"Block {self.current_block_id} queued. Waiting for its exact Modbus write response; no physical terminal proof is available."
                )
            ),
        )

    @staticmethod
    def _motion_identity_diagnostic(identity: object | None) -> str:
        if identity is None:
            return "none"

        def value(name: str) -> str:
            try:
                item = getattr(identity, name)
            except Exception:
                return "?"
            return str(item) if type(item) is int else "?"

        try:
            mask = getattr(identity, "axis_mask")
        except Exception:
            mask = None
        mask_text = f"0x{mask:02X}" if type(mask) is int and 0 <= mask <= 0xFFFF else "?"
        return (
            f"(seq={value('sequence')},cmd={value('command_code')},"
            f"mask={mask_text},session={value('session_generation')})"
        )

    def _motion_feedback_diagnostic(
        self,
        snapshot: object | None,
        now: float,
        *,
        axes: tuple[int, ...],
        offsets: list[int],
        ticket: object | None,
        current_identity: object | None,
    ) -> str:
        """Describe the existing motion freshness predicates without changing them."""
        def get(name: str, default: object = None) -> object:
            try:
                return getattr(snapshot, name) if snapshot is not None else default
            except Exception:
                return default

        def int_text(value: object) -> str:
            return str(value) if type(value) is int else "?"

        def mask_text(value: object) -> str:
            return f"0x{value:02X}" if type(value) is int and 0 <= value <= 0xFFFF else "?"

        def age_text(value: object) -> str:
            if value is None:
                return "unavailable"
            if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                return f"{value:.1f}ms"
            return "invalid"

        def call_bool(method: object, *args: object, **kwargs: object) -> bool:
            if not callable(method):
                return False
            try:
                return method(*args, **kwargs) is True
            except Exception:
                return False

        source_age = get("effective_source_age_ms")
        def source_age_ms(offset: int) -> object:
            if not callable(source_age):
                return None
            try:
                return source_age(offset, now)
            except Exception:
                return None

        fresh = get("input_word_fresh")
        stale_offsets = [
            str(offset)
            for offset in offsets
            if not call_bool(fresh, offset, now, max_age_ms=700)
        ]
        failed: list[str] = []
        if not callable(fresh):
            failed.append("input_word_fresh_api")
        if get("map_supported", False) is not True:
            failed.append("map_supported")
        if stale_offsets:
            failed.append(f"input_word_fresh[IR{','.join(stale_offsets)}]")

        axis_status_fresh = get("axis_status_fresh")
        motion_fresh = get("motion_fresh")
        if not callable(axis_status_fresh):
            failed.append("axis_status_fresh_api")
        if not callable(motion_fresh):
            failed.append("motion_fresh_api")
        if not callable(source_age):
            failed.append("effective_source_age_ms_api")

        status_source: list[str] = []
        raw_status_ages = get("axis_status_age_ms")
        for axis in axes:
            label = f"J{axis + 1}"
            age_offset = 91 + axis
            age = source_age_ms(age_offset)
            raw_age = (
                raw_status_ages[axis]
                if isinstance(raw_status_ages, (tuple, list)) and len(raw_status_ages) > axis
                else None
            )
            status_fresh = call_bool(axis_status_fresh, axis, now)
            status_source.append(f"{label}:{age_text(age)}/raw={int_text(raw_age)}")
            if type(age) is not int or not 0 <= age < 700:
                failed.append(f"status_source_age[{label}]={age_text(age)}")
            if not status_fresh:
                failed.append(f"axis_status_fresh[{label}]=false")
            motion_ok = call_bool(motion_fresh, axis, now)
            if not motion_ok:
                failed.append(f"motion_fresh[{label}]=false")

        position_source_age = source_age_ms(120)
        if type(position_source_age) is not int or not 0 <= position_source_age < 700:
            failed.append(f"position_source_age[IR120]={age_text(position_source_age)}")

        local_age: object = None
        received_elapsed = get("received_elapsed_ms")
        if callable(received_elapsed):
            try:
                local_age = received_elapsed(now)
            except Exception:
                local_age = None
        else:
            received_at = get("received_monotonic_s")
            try:
                if type(received_at) in (int, float) and math.isfinite(received_at):
                    elapsed = (now - received_at) * 1000.0
                    local_age = elapsed if math.isfinite(elapsed) and elapsed >= 0 else None
            except (TypeError, ValueError, OverflowError):
                local_age = None

        position_age_raw = get("position_feedback_age_ms")
        position_age_raw_text = age_text(position_age_raw)
        per_axis_position_age = get("position_age_ms", get("position_source_age_ms"))
        if isinstance(per_axis_position_age, (tuple, list)) and len(per_axis_position_age) >= 3:
            per_axis_position_age_text = ",".join(age_text(value) for value in per_axis_position_age[:3])
        else:
            per_axis_position_age_text = "unavailable"

        online_mask = get("online_mask")
        accepted_sequence = get("accepted_sequence")
        motion_state = get("motion_state")
        motion_fault = get("motion_fault")
        active_command = get("active_command")
        axis_status = get("axis_status")
        actual_counts = get("actual_counts")
        status_values = ",".join(
            f"J{axis + 1}:{int_text(axis_status[axis])}"
            if isinstance(axis_status, (tuple, list)) and len(axis_status) > axis
            else f"J{axis + 1}:?"
            for axis in axes
        )
        count_values = ",".join(
            f"J{axis + 1}:{int_text(actual_counts[axis])}"
            if isinstance(actual_counts, (tuple, list)) and len(actual_counts) > axis
            else f"J{axis + 1}:?"
            for axis in axes
        )

        receipt_times = get("input_word_received_monotonic_s")
        position_word_receipt_ages: list[str] = []
        for offset in range(100, 106):
            elapsed: object = None
            try:
                if isinstance(receipt_times, (tuple, list)) and len(receipt_times) > offset:
                    received_at = receipt_times[offset]
                    if type(received_at) in (int, float) and math.isfinite(received_at):
                        value = (now - received_at) * 1000.0
                        elapsed = value if math.isfinite(value) and value >= 0 else None
            except (TypeError, ValueError, OverflowError):
                elapsed = None
            position_word_receipt_ages.append(f"{offset}:{age_text(elapsed)}")

        return (
            f"selected_mask=0x{self._motion_axis_mask or 0:02X};"
            f"selected_axes={','.join(f'J{axis + 1}' for axis in axes)};"
            f"failed={','.join(failed) or 'freshness_predicate'};"
            f"snapshot_local_age={age_text(local_age)};"
            f"position_age_global_raw={position_age_raw_text};"
            f"position_age_global_effective={age_text(position_source_age)};"
            f"map_version={int_text(get('map_version'))};"
            f"per_axis_position_age={per_axis_position_age_text};"
            f"position_word_rx_ms={','.join(position_word_receipt_ages)};"
            f"status_source_age_ms={','.join(status_source)};"
            f"axis_status={status_values};counts_signed={count_values};"
            f"online_mask={mask_text(online_mask)};"
            f"accepted={int_text(accepted_sequence)},state={int_text(motion_state)},"
            f"fault={int_text(motion_fault)},active_command={int_text(active_command)};"
            f"ticket={self._motion_identity_diagnostic(ticket)};"
            f"current_identity={self._motion_identity_diagnostic(current_identity)}"
        )[:900]

    def _next_leaf(self) -> dict[str, Any] | None:
        while self._frames:
            frame = self._frames[-1]
            if frame.index >= len(frame.blocks):
                if frame.repetitions_left == 0 or frame.repetitions_left > 1:
                    if frame.repetitions_left > 1:
                        frame.repetitions_left -= 1
                    if frame.is_root:
                        self._cycle += 1
                    frame.index = 0
                else:
                    self._frames.pop()
                continue
            node = frame.blocks[frame.index]
            frame.index += 1
            if node["type"] == "repeat":
                self._frames.append(
                    _RepeatFrame(tuple(node["children"]), node["count"])
                )
            else:
                return node
        return None

    def _translate(self, block: dict[str, Any]) -> tuple[str, tuple[Any, ...], int]:
        kind = block["type"]
        if kind == "set_do":
            channel = int(block["channel"])
            if not 1 <= channel <= PHYSICAL_DO_CHANNEL_COUNT:
                raise ValueError("DO channel must be physical DO1..DO4")
            return "write_do", (channel - 1, block["value"]), block["timeout_ms"]
        if kind == "set_do_group":
            channels = tuple(int(channel) - 1 for channel in block["channels"])
            if not channels or any(not 0 <= channel < PHYSICAL_DO_CHANNEL_COUNT for channel in channels):
                raise ValueError("DO group channels must map to physical DO1..DO4")
            if len(channels) != len(set(channels)):
                raise ValueError("DO group channels must be unique")
            return "write_do_group", (channels, block["value"]), block["timeout_ms"]
        if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}:
            point = self._points[block["point_id"]]
            counts = tuple(point["encoder_counts"])
            if len(counts) != 3 or any(type(value) is not int for value in counts):
                raise ValueError("Taught point must contain three signed encoder counts")
            axis_mask = {
                "move_xy_counts": 0x03,
                "move_z_counts": 0x04,
                "move_xyz_counts": 0x07,
            }[kind]
            return "move_counts", (
                axis_mask,
                counts,
                block["speed_rpm"],
                block["acceleration"],
                block["timeout_ms"],
            ), block["timeout_ms"]
        if kind == "payload_tag":
            words, next_context = self._stage_payload_tag_context(block)
            self._pending_payload_tag_context = next_context
            return "write_payload_tag", (words,), block["timeout_ms"]
        raise ValueError(f"Unsupported Direct PSoC action {kind!r}")

    def _stage_payload_tag_context(self, block: dict[str, Any]) -> tuple[tuple[int, ...], dict[str, int]]:
        context = self._payload_tag_context
        if context is None:
            raise ValueError("payload tag context is unavailable")
        session_id = context["session_id"]
        trial_id = context["trial_id"]
        revision = context["revision"]
        phase = block["phase"]

        next_trial_id = trial_id
        next_session_id = session_id
        wire_session_id = session_id
        wire_trial_id = trial_id
        if phase == "picking":
            next_trial_id = (trial_id + 1) & 0xFFFFFFFF
            if next_trial_id == 0:
                next_trial_id = 1
            wire_trial_id = next_trial_id
        elif phase == "clear":
            wire_session_id = 0
            wire_trial_id = 0
            next_session_id = self._new_payload_tag_session_id(avoid=session_id)
            next_trial_id = 0
        elif trial_id == 0:
            raise ValueError(f"payload_tag phase {phase!r} requires a preceding picking tag")

        next_revision = (revision + 1) & 0xFFFF
        if next_revision == 0:
            next_revision = 1
        words = encode_payload_tag(
            phase,
            revision=next_revision,
            session_id=wire_session_id,
            trial_id=wire_trial_id,
            mass_g=block["mass_g"],
            mass_known=block["mass_known"],
            capture_move_z=block.get("capture_move_z", False),
            payload_inference=block.get("payload_inference", False),
        )
        return words, {
            "session_id": next_session_id,
            "trial_id": next_trial_id,
            "revision": next_revision,
        }

    def _validate_motion_ticket(self, ticket: object | None) -> str | None:
        session = self._connection_session if self.backend_mode == "codesys" else self._session
        generation = session[1] if isinstance(session, tuple) and len(session) > 1 else None
        try:
            sequence = getattr(ticket, "sequence")
            command_code = getattr(ticket, "command_code")
            axis_mask = getattr(ticket, "axis_mask")
            session_generation = getattr(ticket, "session_generation")
        except (AttributeError, TypeError):
            return f"Block {self.current_block_id} command ACK had no correlated motion identity"
        if ticket is None or ticket == self._motion_ticket_before_action:
            return f"Block {self.current_block_id} command ACK did not publish a new motion identity"
        if (
            type(sequence) is not int or not 1 <= sequence <= 0xFFFF
            or type(command_code) is not int or command_code != CMD_MOVE_J
            or type(axis_mask) is not int or axis_mask != self._motion_axis_mask
            or generation is None or session_generation != generation
            or not self._same_run_identity()
        ):
            return f"Block {self.current_block_id} command ACK identity does not match this motion and session"
        return None

    def _tick_motion(self, now: float) -> None:
        ticket = self._motion_ticket
        try:
            current_identity = self._motion_identity_supplier()
        except Exception:
            current_identity = None
        if ticket is None or current_identity != ticket:
            self._begin_abort(
                f"Block {self.current_block_id} motion identity changed before terminal confirmation",
                terminal_state="failed",
            )
            return

        axis_mask = self._motion_axis_mask
        axes = tuple(axis for axis in range(3) if axis_mask is not None and axis_mask & (1 << axis))
        offsets = [80, 96, 97, 98, 99, 113, 120]
        offsets.extend(
            offset
            for axis in axes
            for offset in (100 + axis * 2, 101 + axis * 2, 106 + axis, 91 + axis)
        )
        snapshot = self._snapshot_supplier()
        fresh = getattr(snapshot, "input_word_fresh", None) if snapshot is not None else None
        try:
            telemetry_fresh = (
                callable(fresh)
                and all(fresh(offset, now, max_age_ms=700) for offset in offsets)
                and getattr(snapshot, "map_supported", False) is True
            )
            axis_status_fresh = getattr(snapshot, "axis_status_fresh", None)
            motion_fresh = getattr(snapshot, "motion_fresh", None)
            source_age = getattr(snapshot, "effective_source_age_ms", None)

            def source_age_fresh(age_offset: int) -> bool:
                age_ms = source_age(age_offset, now)
                return type(age_ms) is int and 0 <= age_ms < 700

            telemetry_fresh = bool(
                telemetry_fresh
                and callable(axis_status_fresh)
                and callable(motion_fresh)
                and callable(source_age)
                and all(axis_status_fresh(axis, now) is True for axis in axes)
                and all(motion_fresh(axis, now) is True for axis in axes)
                and all(
                    source_age_fresh(age_offset)
                    for age_offset in (120, *(91 + axis for axis in axes))
                )
            )
            motion_state = getattr(snapshot, "motion_state", None)
            motion_fault = getattr(snapshot, "motion_fault", None)
            accepted_sequence = getattr(snapshot, "accepted_sequence", None)
            active_command = getattr(snapshot, "active_command", None)
            online_mask = getattr(snapshot, "online_mask", None)
            axis_status = getattr(snapshot, "axis_status", None)
            actual_counts = getattr(snapshot, "actual_counts", None)
        except (AttributeError, TypeError, ValueError, OverflowError):
            telemetry_fresh = False
            motion_state = motion_fault = accepted_sequence = active_command = None
            online_mask = axis_status = actual_counts = None

        if not telemetry_fresh:
            detail = self._motion_feedback_diagnostic(
                snapshot,
                now,
                axes=axes,
                offsets=offsets,
                ticket=ticket,
                current_identity=current_identity,
            )
            self._begin_abort(
                f"Block {self.current_block_id} motion feedback became stale or unavailable; {detail}",
                terminal_state="failed",
            )
            return
        if (
            type(online_mask) is not int
            or any(not online_mask & (1 << axis) for axis in axes)
            or not isinstance(axis_status, (tuple, list)) or len(axis_status) < 3
            or not isinstance(actual_counts, (tuple, list)) or len(actual_counts) < 3
            or any(
                type(axis_status[axis]) is not int
                or not 0 <= axis_status[axis] <= 0xFFFF
                or axis_status[axis] == 0xFFFF
                for axis in axes
            )
            or any(
                type(actual_counts[axis]) is not int
                or not -(1 << 31) <= actual_counts[axis] < (1 << 31)
                for axis in axes
            )
        ):
            self._begin_abort(
                f"Block {self.current_block_id} selected axis online/status/position feedback is unsafe",
                terminal_state="failed",
            )
            return
        if (
            type(motion_state) is not int or motion_state not in (0, 1, 2, MOTION_DONE, MOTION_FAULT)
            or type(motion_fault) is not int or motion_fault != 0
        ):
            self._begin_abort(
                f"Block {self.current_block_id} controller motion state/fault is invalid",
                terminal_state="failed",
            )
            return
        if motion_state == MOTION_FAULT:
            self._begin_abort(
                f"Block {self.current_block_id} controller reported a motion fault",
                terminal_state="failed",
            )
            return

        received_times = getattr(snapshot, "input_word_received_monotonic_s", None)
        sample_times: list[float] = []
        for offset in offsets:
            try:
                received = (
                    received_times[offset]
                    if isinstance(received_times, (tuple, list))
                    else snapshot.received_monotonic_s
                )
                received = float(received)
            except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
                self._begin_abort(
                    f"Block {self.current_block_id} motion feedback receipt time is unavailable",
                    terminal_state="failed",
                )
                return
            if not math.isfinite(received) or received < 0 or received > now:
                self._begin_abort(
                    f"Block {self.current_block_id} motion feedback receipt time is invalid",
                    terminal_state="failed",
                )
                return
            sample_times.append(received)

        acknowledged_at = self._motion_ack_received_at
        if acknowledged_at is None or any(received <= acknowledged_at for received in sample_times):
            return
        if (
            type(accepted_sequence) is not int
            or accepted_sequence != getattr(ticket, "sequence", None)
            or type(active_command) is not int
            or active_command != CMD_MOVE_J
            or motion_state != MOTION_DONE
            or motion_fault != 0
        ):
            return
        self._motion_done_confirmed = True
        self._motion_done_detail = (
            f"Fresh controller feedback confirmed sequence {accepted_sequence}, MOVE_J, and DONE; physical arrival is supported by encoder feedback only."
        )
        self._action_deadline = None
        self._motion_idle_deadline = now + MOTION_IDLE_SETTLE_TIMEOUT_S
        self._emit(
            "running",
            f"Block {self.current_block_id} DONE is correlated; waiting up to {MOTION_IDLE_SETTLE_TIMEOUT_S:.1f}s for the Direct service to publish matching idle before dispatching the next block.",
        )
        self._tick_motion_idle(now)

    def _tick_motion_idle(self, now: float) -> None:
        ticket = self._motion_ticket
        occurrence = self._current_block_occurrence
        try:
            current_identity = self._motion_identity_supplier()
        except Exception:
            current_identity = None
        if ticket is None or current_identity != ticket:
            self._begin_abort(
                self._motion_boundary_detail(
                    "motion identity changed before service idle was confirmed"
                ),
                terminal_state="failed",
            )
            return
        if occurrence is None:
            self._begin_abort(
                "Direct motion idle boundary lost its block occurrence identity",
                terminal_state="failed",
            )
            return

        expected_observation = (
            self._run_counter,
            occurrence,
            self._session,
            ticket,
        )
        if self._motion_idle_observation == expected_observation:
            if self._current.get("payload_estimate") is True:
                detail = self._payload_inference_completion_detail(now)
                if detail is None:
                    if not self._payload_inference_wait_announced:
                        self._payload_inference_wait_announced = True
                        self._emit(
                            "running",
                            f"{self._motion_done_detail} Waiting up to {PAYLOAD_INFERENCE_TIMEOUT_S:.1f}s for a terminal result matching producer boot, payload tag, and motion sequence.",
                        )
                    return
                self._last_payload_inference_detail = detail
                self._complete_current(f"{self._motion_done_detail} {detail}")
                return
            self._complete_current(self._motion_done_detail)
            return
        if self._motion_idle_deadline is not None and now >= self._motion_idle_deadline:
            self._begin_abort(
                self._motion_boundary_detail(
                    f"Direct service did not publish matching idle within {MOTION_IDLE_SETTLE_TIMEOUT_S:.1f}s after DONE"
                ),
                terminal_state="failed",
            )

    def _payload_inference_completion_detail(self, now: float) -> str | None:
        """Return terminal estimate detail, or None while its bounded wait remains."""
        if self._payload_inference_deadline is None:
            self._payload_inference_deadline = now + PAYLOAD_INFERENCE_TIMEOUT_S
        self._payload_estimate_result = None
        context = self._payload_tag_context
        ticket = self._motion_ticket
        result = getattr(self._snapshot_supplier(), "payload_inference", None)
        matches = bool(
            context is not None
            and ticket is not None
            and callable(getattr(result, "matches_request", None))
            and result.matches_request(
                tag_revision=context["revision"],
                motion_sequence=getattr(ticket, "sequence", 0),
                session_id=context["session_id"],
                trial_id=context["trial_id"],
                producer_boot=self._payload_inference_boot_id,
            )
        )
        if matches:
            _LOGGER.info(
                "Payload inference terminal backend=%s block=%s state=%d reason=%d (%s) "
                "samples=%d model=%d boot=%d tag_revision=%d tag_session=%d trial=%d "
                "motion_seq=%d generation=%d inference_us=%d",
                self.backend_mode, self.current_block_id, result.state, result.reason,
                result.reason_label, result.sample_count, result.model_version,
                result.producer_boot, result.tag_revision, result.session_id,
                result.trial_id, result.motion_sequence, result.generation, result.duration_us,
            )
            if result.state == PAYLOAD_INFERENCE_VALID and result.valid:
                self._payload_estimate_result = result
                is_good = False
                if self._payload_estimate_is_good is not None:
                    try:
                        is_good = self._payload_estimate_is_good(result) is True
                    except Exception:
                        is_good = False
                if is_good:
                    self._set_payload_presence("present")
                return (
                    f"Payload estimate {result.mass_g:.3f} g is valid "
                    f"(producer boot {result.producer_boot}, generation {result.generation})."
                )
            label = "aborted" if result.state != PAYLOAD_INFERENCE_ERROR else "failed"
            return (
                f"Payload estimate unavailable: inference {label} "
                f"({result.reason_label}; {result.sample_count} samples; "
                f"producer boot {result.producer_boot})."
            )
        if now >= self._payload_inference_deadline:
            _LOGGER.warning(
                "Payload inference result timeout backend=%s block=%s "
                "tag=%s motion_seq=%s producer_boot=%s",
                self.backend_mode, self.current_block_id, context,
                getattr(ticket, "sequence", None), self._payload_inference_boot_id,
            )
            return (
                "Payload estimate unavailable: timed out waiting for a terminal result "
                "matching the current producer boot, tag, and motion sequence."
            )
        return None

    def _motion_boundary_detail(self, reason: str) -> str:
        ticket = self._motion_identity_diagnostic(self._motion_ticket)
        occurrence = self._current_block_occurrence
        next_block = self._peek_next_block_id_for_diagnostic()
        next_text = next_block if next_block is not None else "sequence end"
        return (
            f"{reason} for completed move block {self.current_block_id or '?'} "
            f"occurrence {occurrence if occurrence is not None else '?'} ticket={ticket}; "
            f"next block {next_text} remains held until correlated service idle"
        )

    def _peek_next_block_id_for_diagnostic(self) -> str | None:
        frames = copy.deepcopy(self._frames)
        while frames:
            frame = frames[-1]
            if frame.index >= len(frame.blocks):
                if frame.repetitions_left == 0 or frame.repetitions_left > 1:
                    if frame.repetitions_left > 1:
                        frame.repetitions_left -= 1
                    frame.index = 0
                else:
                    frames.pop()
                continue
            node = frame.blocks[frame.index]
            frame.index += 1
            if node["type"] == "repeat":
                frames.append(_RepeatFrame(tuple(node["children"]), node["count"]))
            else:
                return str(node.get("id", "?"))
        return None

    def _complete_current(self, detail: str) -> None:
        if self._current is None:
            return
        block_id = self.current_block_id or "?"
        is_internal_capture = self._current.get("_internal_payload_capture", False)
        is_initial_payload_clear = self._current.get("_automatic_payload_tag_clear", False)
        is_payload_estimate = self._current.get("payload_estimate") is True
        if (
            self._current.get("type") in {"set_do", "set_do_group"}
            and self._current.get("marks_no_payload") is True
        ):
            self._set_payload_presence("no_payload")
        if is_payload_estimate:
            self._last_payload_inference_detail = detail
        if is_initial_payload_clear:
            self._initial_payload_tag_clear_completed = True
        if not is_internal_capture and not is_initial_payload_clear:
            self._completed += 1
        self._current = None
        self._current_block_occurrence = None
        self._current_deadline = None
        self._action_deadline = None
        self._action_confirmed = False
        self._payload_inference_deadline = None
        self._payload_inference_wait_announced = False
        self._motion_ticket_before_action = None
        self._clear_motion_ownership()
        self._emit(
            "running",
            (
                f"Initial payload tag clear confirmed for Move Z block {block_id}; waiting for its capture tag."
                if is_initial_payload_clear
                else f"Payload capture metadata accepted for Move Z block {block_id}; waiting for the move."
                if is_internal_capture
                else f"Block {block_id} completed. {detail}"
            ),
        )
        # Load only one next step. Timer/snapshot signals drive all later work.
        self._load_next_block(self._clock())

    def _begin_abort(self, reason: str, *, terminal_state: str) -> None:
        if self._state != "running":
            return
        if (
            self._motion_done_confirmed
            and "completed move block" not in reason.lower()
        ):
            reason = self._motion_boundary_detail(reason)
        self._state = "stopping"
        self._terminal_after_stop = terminal_state
        self._abort_reason = reason
        self._action_token = None
        self._action_deadline = None
        self._action_confirmed = False
        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._relay_recovery_retried_current = False
        self._current_deadline = None
        self._payload_inference_deadline = None
        self._payload_inference_wait_announced = False
        self._motion_ticket_before_action = None
        self._clear_motion_ownership()
        self._stop_attempted = True

        armed_stop_allowed = (
            self.backend_mode == "codesys" or self._armed_supplier()
        )
        if not self._same_run_identity() or not self._stop_allowed() or not armed_stop_allowed:
            self._finish_stop_unknown(
                f"{reason}. STOP ALL could not be queued because the current control session is disconnected, no longer owns the controller, or is not armed; physical outcome is unknown."
            )
            return

        self._action_counter += 1
        token = f"{self._token_prefix}{self._run_counter}:stop:{self._action_counter}"
        if not self._queue("stop", (), token):
            self._finish_stop_unknown(
                f"{reason}. STOP ALL queue rejected the request; no retry was made and physical outcome is unknown."
            )
            return
        self._stop_token = token
        self._stop_deadline = self._clock() + STOP_ACTION_TIMEOUT_S
        self._emit(
            "stopping",
            f"{reason}. One highest-priority STOP ALL request is queued; awaiting its Modbus result. No physical terminal proof is implied.",
        )

    def _clear_motion_ownership(self) -> None:
        self._motion_busy_ticket = None
        self._motion_ticket = None
        self._motion_ack_received_at = None
        self._motion_axis_mask = None
        self._motion_done_confirmed = False
        self._motion_idle_deadline = None
        self._motion_idle_observation = None
        self._motion_done_detail = ""

    def _queue_disarm_after_stop(self) -> None:
        if not self._same_run_identity() or not self._disarm_allowed():
            self._finish_stop_unknown(
                f"{self._abort_reason} STOP ALL was confirmed, but the session changed before disarm; output release is unknown. No retry was made."
            )
            return
        if self.backend_mode != "codesys" and not self._armed_supplier():
            self._finish_abort(
                f"{self._abort_reason} STOP ALL Modbus exchange was confirmed; the Direct service already reports disarmed. Physical terminal behavior is unverified."
            )
            return
        self._action_counter += 1
        token = f"{self._token_prefix}{self._run_counter}:disarm:{self._action_counter}"
        if not self._queue("disarm", (), token):
            self._finish_stop_unknown(
                f"{self._abort_reason} STOP ALL was confirmed, but the Direct service disarm queue rejected the request; output release is unknown. No retry was made."
            )
            return
        self._disarm_token = token
        self._disarm_deadline = self._clock() + DISARM_ACTION_TIMEOUT_S
        self._emit(
            "stopping",
            (
                f"{self._abort_reason} STOP ALL Modbus exchange confirmed. Direct service disarm is queued; motion terminal status is not proven."
                if self.backend_mode != "codesys"
                else f"{self._abort_reason} STOP ALL command confirmed. CODESYS control disarm/release is queued; motion terminal status is not proven."
            ),
        )

    def _tick_stopping(self, now: float) -> None:
        expected_codesys_release = (
            self.backend_mode == "codesys"
            and self._disarm_token is not None
            and self._same_connection_session()
        )
        if not self._same_run_identity() and not expected_codesys_release:
            self._finish_stop_unknown(
                f"{self._abort_reason} Direct session was lost during STOP/disarm; physical outcome is unknown. STOP was not retried."
            )
            return
        if self._stop_token is not None and self._stop_deadline is not None and now >= self._stop_deadline:
            self._stop_token = None
            self._finish_stop_unknown(
                f"{self._abort_reason} STOP ALL response timed out; outcome is unknown and STOP was not retried."
            )
            return
        if self._disarm_token is not None and self._disarm_deadline is not None and now >= self._disarm_deadline:
            self._disarm_token = None
            self._finish_stop_unknown(
                f"{self._abort_reason} STOP ALL was confirmed, but the disarm response timed out; output release is unknown. No retry was made."
            )

    def _finish_stop_unknown(self, message: str) -> None:
        self._stop_token = None
        self._disarm_token = None
        self._stop_deadline = None
        self._disarm_deadline = None
        self._state = "unresolved"
        self._emit("unresolved", message)

    def _finish_abort(self, message: str) -> None:
        self._relay_recovery_pending = False
        self._relay_recovery_deadline = None
        self._relay_recovery_last_remaining_s = None
        self._relay_recovery_retried_current = False
        self._stop_token = None
        self._disarm_token = None
        self._stop_deadline = None
        self._disarm_deadline = None
        self._state = self._terminal_after_stop
        self._emit(self._state, message)

    def _same_session(self) -> bool:
        try:
            return self._session is not None and self._session_supplier() == self._session
        except Exception:
            return False

    def _same_connection_session(self) -> bool:
        if self._connection_session is None:
            return False
        supplier = self._connection_session_supplier
        if supplier is None:
            return self._session is not None and self._session == self._connection_session
        try:
            return supplier() == self._connection_session
        except Exception:
            return False

    def _same_run_identity(self) -> bool:
        """Check the connection identity for hosted runs while preserving legacy behavior."""
        return self._same_session() and (
            not self._require_connection_session or self._same_connection_session()
        )

    def _queue(self, kind: str, args: tuple[Any, ...], token: str) -> bool:
        try:
            return bool(self._queue_action(kind, *args, token=token))
        except Exception:
            return False

    def _emit_rejected(self, message: str) -> None:
        message = self._backend_message(message)
        self._status_changed(
            DirectSequenceStatus(
                state="rejected",
                mode=self.backend_mode,
                current_block_id=None,
                completed_blocks=0,
                total_blocks=0,
                message=message,
            )
        )

    def _emit(self, state: str, message: str) -> None:
        self._state = state
        message = self._backend_message(message)
        cycle = (
            f"Sequence cycle {self._cycle} (continuous)."
            if self._sequence_loop_count == 0
            else f"Sequence cycle {self._cycle} of {self._sequence_loop_count}."
        )
        self._status_changed(
            DirectSequenceStatus(
                state=state,
                mode=self.backend_mode,
                current_block_id=self.current_block_id,
                completed_blocks=self._completed,
                total_blocks=self._total,
                message=f"{cycle} {message}",
            )
        )

    def _backend_message(self, message: str) -> str:
        """Keep shared-runner status language accurate for the selected transport."""
        if self.backend_mode != "codesys":
            return message
        return (
            str(message)
            .replace("Direct PSoC TCP session", "CODESYS OPC UA session")
            .replace("Direct session", "CODESYS OPC UA owner session")
            .replace("Direct PSoC", "CODESYS OPC UA control")
            .replace("Direct service", "CODESYS control service")
            .replace("Modbus write echoes", "OPC UA mailbox write echoes")
            .replace("Modbus write response", "OPC UA command response")
            .replace("Modbus operation", "CODESYS command")
            .replace("Modbus ACK", "CODESYS mailbox ACK")
            .replace("Modbus exchange", "CODESYS command exchange")
            .replace("Modbus result", "CODESYS command result")
            .replace("Modbus", "OPC UA")
        )


__all__ = ["DirectPsocSequenceRunner", "DirectSequenceStatus"]
