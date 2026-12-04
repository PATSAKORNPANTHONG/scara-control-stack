"""Studio-hosted SFC adapter over the existing one-runner command path.

The chart runtime owns input predicates and step transitions. This adapter
lowers each physical entry action into a validated one-action v1 document and
lets the existing Direct PSoC sequence runner own queueing, correlation,
motion DONE/idle confirmation, priority STOP, and disarm.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable

from ..execution.direct_psoc_runner import DirectPsocSequenceRunner, DirectSequenceStatus
from ..models import ProgramNode, RepeatNode, VacuumNode, node_to_mapping
from ..payload_range import PayloadRange, classify_payload
from .contract import SFCChart, validate_chart
from .di_adapter import DIRECT_DI_MAP_VERSION
from .events import (
    ActionPhase,
    ActionResult,
    ActionTicket,
    RuntimeEvent,
    RuntimeEventKind,
    RuntimeSnapshot,
    RuntimeState,
)
from .inputs import DIObservation
from .runtime import SfcRuntime


class HostedSfcState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    UNRESOLVED = "unresolved"
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class HostedSfcStatus:
    """Immutable status delivered to the host UI."""

    state: HostedSfcState
    runtime_snapshot: RuntimeSnapshot | None
    child_status: DirectSequenceStatus | None
    message: str


def _normalize_payload_limits(
    value: tuple[float, ...] | None,
) -> tuple[float, float, float] | None:
    if value is None:
        return None
    if type(value) is not tuple or len(value) not in (2, 3):
        raise ValueError("payload_limits must be (target_g, tolerance_g, overload_g) or None")
    target_g, tolerance_g = value[:2]
    overload_g = value[2] if len(value) == 3 else 400.0
    if any(type(item) not in (int, float) for item in value):
        raise ValueError("payload_limits values must be finite numbers")
    try:
        normalized = (float(target_g), float(tolerance_g), float(overload_g))
    except (OverflowError, ValueError):
        raise ValueError("payload_limits values must be finite numbers") from None
    if not all(math.isfinite(item) for item in normalized):
        raise ValueError("payload_limits values must be finite numbers")
    if min(normalized) < 0:
        raise ValueError("payload_limits values must be nonnegative")
    return normalized


class StudioHostedSfcAdapter:
    """Host one SFC lease while delegating physical actions to the panel runner.

    `physical_dispatch_authorized` is an explicit commissioning gate and stays
    closed by default. `runtime_session_id_supplier` supplies the stable string
    identity used by DI observations; the other two session suppliers provide
    the runner's opaque control and transport identities.
    """

    _SUPPORTED = frozenset(
        {
            "set_do", "set_do_group", "wait_time", "move_xy_counts",
            "move_z_counts", "move_xyz_counts", "repeat", "payload_tag",
        }
    )

    def __init__(
        self,
        chart: SFCChart,
        *,
        runner: DirectPsocSequenceRunner,
        session_supplier: Callable[[], object | None],
        connection_session_supplier: Callable[[], object | None],
        runtime_session_id_supplier: Callable[[], str | None],
        observation_supplier: Callable[[], DIObservation | None],
        status_changed: Callable[[HostedSfcStatus], None],
        backend_mode: str,
        clock_ms: Callable[[], int] | None = None,
        physical_dispatch_authorized: bool = False,
        authorized_backend: str | None = None,
        payload_limits: tuple[float, ...] | None = None,
        payload_mass_supplier: Callable[[object], float | None] | None = None,
    ) -> None:
        validate_chart(chart)
        if chart.execution_owner != "studio_hosted":
            raise ValueError("StudioHostedSfcAdapter requires execution_owner='studio_hosted'")
        if not isinstance(runner, DirectPsocSequenceRunner):
            raise TypeError("runner must be the panel's existing DirectPsocSequenceRunner")
        if backend_mode not in {"direct_psoc", "codesys"} or runner.backend_mode != backend_mode:
            raise ValueError("backend_mode must match the existing runner backend")
        if type(physical_dispatch_authorized) is not bool:
            raise TypeError("physical_dispatch_authorized must be a boolean commissioning gate")
        if authorized_backend is not None and (
            type(authorized_backend) is not str
            or authorized_backend not in {"direct_psoc", "codesys"}
        ):
            raise ValueError("authorized_backend must be None, 'direct_psoc', or 'codesys'")
        if clock_ms is not None and not callable(clock_ms):
            raise TypeError("clock_ms must be callable")
        if payload_mass_supplier is not None and not callable(payload_mass_supplier):
            raise TypeError("payload_mass_supplier must be callable")
        for name, supplier in (
            ("session_supplier", session_supplier),
            ("connection_session_supplier", connection_session_supplier),
            ("runtime_session_id_supplier", runtime_session_id_supplier),
            ("observation_supplier", observation_supplier),
            ("status_changed", status_changed),
        ):
            if not callable(supplier):
                raise TypeError(f"{name} must be callable")

        self.chart = chart
        self.runner = runner
        self._session_supplier = session_supplier
        self._connection_session_supplier = connection_session_supplier
        self._runtime_session_id_supplier = runtime_session_id_supplier
        self._observation_supplier = observation_supplier
        self._status_changed = status_changed
        self.backend_mode = backend_mode
        self._authorized_backend = authorized_backend
        self._clock_ms = clock_ms or (lambda: int(time.monotonic() * 1000))
        self.physical_dispatch_authorized = physical_dispatch_authorized
        self.payload_limits = _normalize_payload_limits(payload_limits)
        self._payload_mass_supplier = payload_mass_supplier

        self._actions = {
            action.id: action
            for step in chart.steps
            for action in self._iter_actions(step.entry_actions)
        }
        self._has_payload_tag = any(action.type == "payload_tag" for action in self._actions.values())
        self._has_payload_capture = any(
            action.type == "move_z_counts" and action.payload_capture is not None
            for action in self._actions.values()
        )
        self._has_payload_estimate = any(
            action.type == "move_z_counts" and action.payload_estimate is True
            for action in self._actions.values()
        )
        self._needs_payload_tag_context = (
            self._has_payload_tag or self._has_payload_capture or self._has_payload_estimate
        )
        self._payload_tag_context: dict[str, int] | None = None
        self._steps_by_id = {step.id: step for step in chart.steps}
        self._points_by_id = {point.id: point for point in chart.points}
        self._child_documents: dict[str, dict[str, object]] = {}
        self._runtime: SfcRuntime | None = None
        self._runtime_snapshot: RuntimeSnapshot | None = None
        self._child_status: DirectSequenceStatus | None = None
        self._captured_session: object | None = None
        self._captured_connection_session: object | None = None
        self._runtime_session_id: str | None = None
        self._pending_ticket: ActionTicket | None = None
        self._payload_result: str | None = None
        self._payload_result_visit_id: int | None = None
        self._child_waiting = False
        self._child_started = False
        self._child_stop_reason: str | None = None
        self._stop_requested = False
        self._may_have_dispatched_or_stopped = False
        self._last_trace_event_sequence = 0
        self._state = HostedSfcState.IDLE
        self._message = "SFC is idle; physical dispatch remains gated until commissioned."

        # SFCChart and nested nodes are immutable. Cache child documents against
        # the runner settings that affect their validation; admission and child
        # dispatch recheck that small settings signature.
        self._preflight_children()

    @property
    def active(self) -> bool:
        """Whether this chart still owns the host command lease."""
        return self._state in {
            HostedSfcState.RUNNING,
            HostedSfcState.STOPPING,
            HostedSfcState.UNRESOLVED,
        }

    @property
    def state(self) -> HostedSfcState:
        return self._state

    @property
    def runtime_snapshot(self) -> RuntimeSnapshot | None:
        return self._runtime_snapshot

    @property
    def child_status(self) -> DirectSequenceStatus | None:
        return self._child_status

    @property
    def status(self) -> HostedSfcStatus:
        return HostedSfcStatus(
            self._state,
            self._runtime_snapshot,
            self._child_status,
            self._message,
        )

    def start(
        self, now_ms: int, *, expected_session: object | None = None,
        expected_connection_session: object | None = None,
        expected_runtime_session_id: str | None = None,
    ) -> bool:
        """Start after the host's independent commissioning/operator gate passes."""
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a nonnegative monotonic integer")
        if self.active:
            self._publish(self._state, "An SFC chart already owns the host command lease")
            return False
        if self.physical_dispatch_authorized is not True:
            self._publish(
                HostedSfcState.IDLE,
                "Start blocked: hosted physical dispatch is not commissioned.",
            )
            return False
        if self._authorized_backend is not None and (
            self.backend_mode != self._authorized_backend
            or self.runner.backend_mode != self._authorized_backend
        ):
            self._publish(
                HostedSfcState.IDLE,
                f"Start blocked: this build authorizes {self._authorized_backend} only.",
            )
            return False
        payload_reason = self._payload_result_admission_reason()
        if payload_reason is not None:
            self._publish(HostedSfcState.IDLE, payload_reason)
            return False
        if (
            self._has_payload_estimate
            and self.payload_limits is not None
            and self.payload_limits[2] <= self.payload_limits[0] + self.payload_limits[1]
        ):
            self._publish(
                HostedSfcState.IDLE,
                "Start blocked: overload threshold must be greater than target plus tolerance.",
            )
            return False
        boundary_available, boundary_reason = self._runner_child_action_boundary()
        if not boundary_available:
            self._publish(HostedSfcState.IDLE, f"Start blocked: {boundary_reason}")
            return False

        try:
            self._ensure_preflight_current()
            session = self._session_supplier()
            connection_session = self._connection_session_supplier()
            runtime_session_id = self._runtime_session_id_supplier()
        except Exception as exc:
            self._publish(HostedSfcState.IDLE, f"Start preflight failed: {exc}")
            return False
        if (
            (expected_session is not None and session != expected_session)
            or (expected_connection_session is not None
                and connection_session != expected_connection_session)
            or (expected_runtime_session_id is not None
                and runtime_session_id != expected_runtime_session_id)
        ):
            self._publish(
                HostedSfcState.IDLE,
                "Start blocked: captured control/transport identity changed during admission",
            )
            return False
        if session is None or connection_session is None:
            self._publish(HostedSfcState.IDLE, "Start blocked: control/transport identity is unavailable")
            return False
        if not isinstance(runtime_session_id, str) or not runtime_session_id:
            self._publish(HostedSfcState.IDLE, "Start blocked: runtime session identity is unavailable")
            return False
        reason = self.runner.readiness_reason(for_pending=False)
        if reason:
            self._publish(HostedSfcState.IDLE, f"Start blocked: {reason}")
            return False

        if self.backend_mode == "codesys":
            start_now_ms = self._now_ms()
            previous_evaluation_ms = (
                self._runtime_snapshot.evaluated_at_ms
                if self._runtime_snapshot is not None
                else None
            )
            if (
                type(start_now_ms) is not int
                or start_now_ms < now_ms
                or (
                    type(previous_evaluation_ms) is int
                    and start_now_ms < previous_evaluation_ms
                )
            ):
                self._publish(
                    HostedSfcState.IDLE,
                    "Start blocked: CODESYS host monotonic clock is unavailable or moved backward",
                )
                return False
            now_ms = start_now_ms

        self._captured_session = session
        self._captured_connection_session = connection_session
        self._runtime_session_id = runtime_session_id
        self._pending_ticket = None
        self._payload_result = None
        self._payload_result_visit_id = None
        self._child_waiting = False
        self._child_started = False
        self._child_stop_reason = None
        self._stop_requested = False
        self._may_have_dispatched_or_stopped = False
        self._runtime = SfcRuntime(
            self.chart,
            session_id=runtime_session_id,
            expected_map_version=DIRECT_DI_MAP_VERSION,
        )
        self._last_trace_event_sequence = 0
        try:
            self._runtime_snapshot = self._runtime.start(now_ms, runtime_session_id)
        except Exception as exc:
            self._runtime = None
            self._runtime_snapshot = None
            self._publish(HostedSfcState.IDLE, f"SFC runtime could not start: {exc}")
            return False

        if self._needs_payload_tag_context:
            # A parent SFC run owns one context across its explicit Tag and
            # annotated MoveZ child documents.
            # Replacing it here prevents a restart from inheriting the prior
            # run's session, trial, or revision identity.
            self._payload_tag_context = {}
            self.runner.payload_tag_context = self._payload_tag_context

        self._publish(HostedSfcState.RUNNING, "SFC run started; action admission is owned by the host adapter")
        self.tick(now_ms)
        return self._state is not HostedSfcState.IDLE

    def _runner_at_safe_child_action_boundary(self) -> bool:
        """Whether a new child can start without clearing unresolved ownership."""
        return self._runner_child_action_boundary()[0]

    def _runner_child_action_boundary(self) -> tuple[bool, str]:
        """Return the existing boundary decision and its diagnostic snapshot."""
        state = self.runner.state
        active = self.runner.active
        stop_attempted = self.runner.stop_attempted
        stop_terminal_confirmed = self.runner.stop_terminal_confirmed
        available = not active and (
            stop_terminal_confirmed
            or (state in {"idle", "completed"} and not stop_attempted)
        )
        if available:
            return True, ""
        return False, (
            "existing sequence runner is not at a safe child-action boundary "
            f"(state={state!r}, active={active}, stop_attempted={stop_attempted}, "
            f"stop_terminal_confirmed={stop_terminal_confirmed})"
        )

    def _payload_result_branch_steps(self) -> frozenset[str]:
        return frozenset(
            transition.from_step_id
            for transition in self.chart.transitions
            if getattr(transition.guard, "kind", None) == "payload_result"
        )

    def _payload_result_admission_reason(self) -> str | None:
        branch_steps = self._payload_result_branch_steps()
        if not branch_steps:
            return None
        if self.payload_limits is None:
            return (
                "Start blocked: enable payload classification and set a target and tolerance "
                "before using payload_result branches."
            )
        if self.payload_limits[2] <= self.payload_limits[0] + self.payload_limits[1]:
            return (
                "Start blocked: overload threshold must be greater than target plus tolerance."
            )

        step_by_id = {step.id: step for step in self.chart.steps}
        legacy_results = {"underload", "good", "oversize"}
        complete_results = legacy_results | {"overload"}
        for step_id in branch_steps:
            outgoing = tuple(
                transition
                for transition in self.chart.transitions
                if transition.from_step_id == step_id
            )
            results = tuple(
                getattr(transition.guard, "result", None)
                for transition in outgoing
                if getattr(transition.guard, "kind", None) == "payload_result"
            )
            if (
                len(outgoing) != len(results)
                or len(set(results)) != len(results)
                or set(results) not in (legacy_results, complete_results)
            ):
                return (
                    "Start blocked: payload_result branching requires exactly one outgoing "
                    "branch for underload, good, and oversize; add an overload branch to handle overload estimates."
                )
            step = step_by_id[step_id]
            estimates = tuple(
                action
                for action in step.entry_actions
                if action.type == "move_z_counts" and action.payload_estimate is True
            )
            if len(estimates) != 1 or not step.entry_actions or step.entry_actions[-1] is not estimates[0]:
                return (
                    "Start blocked: payload_result branches require one estimated Move Z as the "
                    "final action in the same Step."
                )
        return None

    def _payload_result_for_visit(self, step_visit_id: int | None) -> str | None:
        if step_visit_id is None or step_visit_id != self._payload_result_visit_id:
            return None
        return self._payload_result

    def _capture_payload_result(self, ticket: ActionTicket, action: ProgramNode) -> bool:
        """Capture one estimate and report an overload result with no explicit route."""
        if action.type != "move_z_counts" or getattr(action, "payload_estimate", False) is not True:
            return False
        self._payload_result_visit_id = ticket.step_visit_id
        self._payload_result = None
        result = self.runner.payload_estimate_result
        if self.payload_limits is None or result is None or getattr(result, "valid", False) is not True:
            return False
        mass_g = (
            getattr(result, "mass_g", None) if self._payload_mass_supplier is None
            else self._payload_mass_supplier(result)
        )
        if type(mass_g) not in (int, float) or not math.isfinite(float(mass_g)):
            return False
        classification = classify_payload(
            float(mass_g),
            self.payload_limits[0],
            self.payload_limits[1],
            self.payload_limits[2],
        )
        if classification is not PayloadRange.UNAVAILABLE:
            self._payload_result = classification.name.lower()
        if self._payload_result != "overload" or self._runtime is None:
            return False
        snapshot = self._runtime.snapshot()
        step_id = snapshot.active_step_id
        if step_id is None or snapshot.step_visit_id != ticket.step_visit_id:
            return False
        outgoing = tuple(
            transition
            for transition in self.chart.transitions
            if transition.from_step_id == step_id
            and getattr(transition.guard, "kind", None) == "payload_result"
        )
        return bool(outgoing) and not any(
            getattr(transition.guard, "result", None) == "overload"
            for transition in outgoing
        )

    def tick(self, now_ms: int) -> RuntimeSnapshot | None:
        """Advance input predicates and timers; child runner ticks remain panel-owned."""
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a nonnegative monotonic integer")
        runtime = self._runtime
        if runtime is None or not self.active or self._state is HostedSfcState.UNRESOLVED:
            return self._runtime_snapshot
        if self._stop_requested and self.runner.stop_terminal_confirmed:
            self._finish_known_stop(self.runner.state)
            return self._runtime_snapshot
        if self._state is HostedSfcState.STOPPING:
            # STOP owns this lease until its correlated terminal callback; a
            # later clock recovery must not resume DI evaluation or actions.
            return self._runtime_snapshot
        if not self._captured_identities_match():
            if self._codesys_control_release_pending():
                self._publish(
                    HostedSfcState.STOPPING,
                    "CODESYS control owner was released; awaiting the correlated STOP/disarm result",
                )
                return self._runtime_snapshot
            self._handle_transport_loss(
                now_ms, "Captured control/transport identity changed"
            )
            return self._runtime_snapshot

        if not self._child_waiting:
            reason = self.runner.readiness_reason(for_pending=False)
            if reason:
                self._latch_runtime_fault(now_ms, f"Runner safety gate closed during SFC ownership: {reason}")
                return self._runtime_snapshot

        try:
            observation = self._observation_supplier()
        except Exception:
            observation = None
        if observation is not None and not isinstance(observation, DIObservation):
            observation = None

        # CODESYS panel callers may capture `now_ms` before policy and identity
        # checks, then obtain an observation whose receipt time is later. Use
        # the same injected host clock after acquisition so DI freshness and
        # runtime deadlines are evaluated at the actual observation boundary.
        evaluation_now_ms = (
            self._now_ms() if self.backend_mode == "codesys" else now_ms
        )
        if not self._captured_identities_match():
            if self._codesys_control_release_pending():
                self._publish(
                    HostedSfcState.STOPPING,
                    "CODESYS control owner was released; awaiting the correlated STOP/disarm result",
                )
            else:
                if type(evaluation_now_ms) is not int or evaluation_now_ms < 0:
                    evaluation_now_ms = -1
                self._handle_transport_loss(
                    evaluation_now_ms,
                    "Captured control/transport identity changed during DI acquisition",
                )
            return self._runtime_snapshot

        if self.backend_mode == "codesys":
            previous_evaluation_ms = (
                self._runtime_snapshot.evaluated_at_ms
                if self._runtime_snapshot is not None
                else None
            )
            if (
                type(evaluation_now_ms) is not int
                or evaluation_now_ms < now_ms
                or (
                    type(previous_evaluation_ms) is int
                    and evaluation_now_ms < previous_evaluation_ms
                )
            ):
                # Do not consume the observation or fabricate/clamp a clock.
                # Use caller time only when it is monotonic relative to the
                # last evaluated snapshot; otherwise retain unresolved lease.
                reason = "CODESYS evaluation clock is invalid or moved backward"
                if (
                    type(now_ms) is int
                    and now_ms >= 0
                    and type(previous_evaluation_ms) is int
                    and now_ms >= previous_evaluation_ms
                ):
                    self._latch_runtime_fault(now_ms, reason)
                else:
                    self._latch_unresolved(now_ms, reason)
                return self._runtime_snapshot
            now_ms = evaluation_now_ms

        self._runtime_snapshot = runtime.tick(
            now_ms,
            observation,
            payload_result=self._payload_result_for_visit(runtime.snapshot().step_visit_id),
        )
        self._drive_runtime(now_ms)
        return self._runtime_snapshot

    def on_child_status(self, status: DirectSequenceStatus) -> None:
        """Consume stable machine-state status from the shared runner instance."""
        if not isinstance(status, DirectSequenceStatus):
            return
        if self._state in {
            HostedSfcState.UNRESOLVED,
            HostedSfcState.COMPLETED,
            HostedSfcState.STOPPED,
            HostedSfcState.FAILED,
        }:
            # Late worker callbacks cannot restart or change a terminal chart.
            return
        state = status.state
        if self._state is HostedSfcState.STOPPING and state not in {
            "stopping", "unresolved", "failed", "stopped",
        }:
            # A queued pre-STOP busy/running callback cannot reopen DI/action
            # evaluation after the runner has begun its one-shot STOP path.
            return
        self._child_status = status

        if state == "running":
            if self._child_waiting:
                action_just_started = not self._child_started
                self._child_started = True
                if action_just_started and self._pending_ticket is not None:
                    self._publish_runtime_trace()
                    context = self._format_action_context(
                        self._pending_ticket.action_id,
                        (
                            self._runtime_snapshot.active_step_id
                            if self._runtime_snapshot is not None
                            else None
                        ),
                        self._event_action_index_for_ticket(self._pending_ticket),
                        self._pending_ticket.step_visit_id,
                    )
                    self._emit_trace_message(
                        f"action admitted {context} runner_state='running' "
                        "physical_queueing='unconfirmed'"
                    )
                self._publish(HostedSfcState.RUNNING, "Entry action is running in the shared sequence runner")
            return
        if state == "stopping":
            reason, first = self._retain_child_stop_reason(status, state)
            if first:
                self._emit_trace_message(
                    f"child runner stopping reason={status.message.strip()!r}"
                )
            self._publish(
                HostedSfcState.STOPPING,
                f"Existing runner is processing its correlated STOP/disarm path; primary reason: {reason}",
            )
            return
        if state == "unresolved":
            reason, first = self._retain_child_stop_reason(status, state)
            if first:
                self._emit_trace_message(
                    f"child runner unresolved reason={status.message.strip()!r}"
                )
            self._publish(
                HostedSfcState.UNRESOLVED,
                f"Existing runner reports STOP/disarm outcome unresolved; lease retained; primary reason: {reason}",
            )
            return

        if state == "completed" and self._child_waiting and self._child_started:
            if self.runner.state != "completed":
                return
            self._complete_child_action()
            return

        if state in {"failed", "stopped"}:
            if not (self._child_waiting or self._stop_requested):
                return
            if self.runner.stop_terminal_confirmed:
                self._record_child_failure(state)
                self._finish_known_stop(state)
                return
            if self.runner.stop_attempted:
                self._publish(HostedSfcState.UNRESOLVED, "STOP/disarm was attempted but no known terminal result is available")
                return
            self._child_waiting = False
            self._child_started = False
            self._fail_runtime_and_request_stop(
                self._now_ms(),
                f"Child runner entered {state} without a correlated STOP/disarm terminal result",
            )
            return

        if state == "rejected" and self._child_waiting and not self._child_started:
            self._child_waiting = False
            self._fail_runtime_and_request_stop(self._now_ms(), "Child runner rejected a prevalidated entry action")

    def stop(self, now_ms: int, reason: str = "operator_stop") -> bool:
        """Latch chart STOP and drive STOP/disarm through the existing runner."""
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a nonnegative monotonic integer")
        if not self.active or self._runtime is None or self._state is HostedSfcState.UNRESOLVED:
            return False
        self._runtime_snapshot = self._runtime.stop(now_ms, reason)
        self._request_controlled_stop(now_ms, reason)
        return True

    def on_transport_ending(self) -> None:
        """Latch uncertainty before the worker handles a requested disconnect."""
        if self.active:
            # The panel calls this before request_disconnect; worker shutdown
            # may issue STOP/disarm independently of the shared sequence runner.
            self._may_have_dispatched_or_stopped = True
            self._handle_transport_loss(
                self._now_ms(), "Transport is ending"
            )

    def on_disconnected(self) -> None:
        """End locally only after the socket is closed and no host effect was attempted."""
        if self.active:
            self._handle_transport_loss(self._now_ms(), "Transport disconnected")

    def _preflight_children(self) -> None:
        if self.backend_mode == "codesys" and self._has_payload_capture:
            raise ValueError("CODESYS hosted SFC does not support payload_capture until a PLC contract exists")
        if self.backend_mode == "codesys" and self._has_payload_tag:
            raise ValueError("CODESYS hosted SFC does not support payload_tag until a PLC contract exists")
        if self.backend_mode != "codesys":
            validate_chart(self.chart)
        if self.chart.execution_owner != "studio_hosted":
            raise ValueError("PLC-owned charts cannot be executed by the Studio hosted adapter")
        self._validate_payload_tag_phase_order()
        docs: dict[str, dict[str, object]] = {}
        for action_id, action in self._actions.items():
            if action.type == "wait_time":
                continue
            lowered = self._lower_action(action)
            document = self._child_document(lowered)
            if self._needs_payload_tag_context:
                # Whole-chart path analysis above provides the phase-order
                # proof; each isolated child document cannot see prior steps.
                docs[action_id] = self.runner.validate_document(
                    document, check_tag_order=False
                )
            else:
                docs[action_id] = self.runner.validate_document(document)
        self._child_documents = docs
        self._preflight_runner_signature = self._runner_validation_signature()

    def _validate_payload_tag_phase_order(self) -> None:
        """Require every dependent Tag phase to follow picking on every path."""
        if not self._needs_payload_tag_context:
            return

        steps_by_id = {step.id: step for step in self.chart.steps}
        outgoing: dict[str, list[str]] = {step.id: [] for step in self.chart.steps}
        for transition in self.chart.transitions:
            outgoing[transition.from_step_id].append(transition.to_step_id)

        pending = [(self.chart.initial_step_id, False)]
        visited: set[tuple[str, bool]] = set()
        phases_requiring_trial = {"lifting", "finished", "aborted"}
        while pending:
            step_id, picked = pending.pop()
            state = (step_id, picked)
            if state in visited:
                continue
            visited.add(state)
            step = steps_by_id[step_id]
            has_picked = picked
            for action in self._iter_actions(step.entry_actions):
                if action.type == "move_z_counts" and (
                    action.payload_capture is not None or action.payload_estimate is True
                ):
                    # Every annotated MoveZ injects its own Picking write before
                    # motion, so later explicit lifecycle tags have a trial.
                    has_picked = True
                    continue
                if action.type != "payload_tag":
                    continue
                if action.phase in phases_requiring_trial and not has_picked:
                    raise ValueError(
                        f"payload_tag phase {action.phase!r} requires a reachable 'picking' action earlier on every SFC path"
                    )
                if action.phase == "picking":
                    has_picked = True
                elif action.phase == "clear":
                    has_picked = False
            pending.extend((target, has_picked) for target in outgoing[step_id])

    def _runner_validation_signature(self) -> tuple[object, ...] | None:
        """Capture the runner settings that affect child-document validation."""
        try:
            return (
                self.runner.backend_mode,
                tuple(sorted(self.runner.damaged_do_channels)),
            )
        except (AttributeError, TypeError, ValueError):
            return None

    def _ensure_preflight_current(self) -> None:
        # The chart was fully validated at construction and is recursively
        # immutable. CODESYS callbacks reuse that accepted snapshot so UI-thread
        # admission does not block the freshness stream. Direct mode retains its
        # original full child preflight. Runner policy can make lowered child
        # documents stale for either backend.
        if self.backend_mode != "codesys":
            self._preflight_children()
            return
        current_signature = self._runner_validation_signature()
        if current_signature is None or current_signature != self._preflight_runner_signature:
            self._preflight_children()

    @staticmethod
    def _iter_actions(actions: tuple[ProgramNode, ...]):
        for action in actions:
            yield action
            if isinstance(action, RepeatNode):
                yield from StudioHostedSfcAdapter._iter_actions(action.children)

    @classmethod
    def _iter_referenced_point_ids(cls, block: dict[str, object]):
        point_id = block.get("point_id")
        if isinstance(point_id, str):
            yield point_id
        children = block.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    yield from cls._iter_referenced_point_ids(child)

    def _lower_action(self, action: ProgramNode) -> dict[str, object]:
        if isinstance(action, VacuumNode):
            tool = next((item for item in self.chart.tools if item.id == action.tool_id), None)
            if tool is None or not 1 <= tool.do_channel <= 4:
                raise ValueError(f"Vacuum action {action.id!r} has no supported physical DO tool")
            return {
                "id": action.id,
                "type": "set_do",
                "channel": tool.do_channel,
                "value": tool.on_level if action.enabled else not tool.on_level,
                "timeout_ms": action.timeout_ms,
            }

        mapped = node_to_mapping(action)
        if action.type == "repeat":
            if not isinstance(action, RepeatNode):
                raise ValueError("Repeat action model did not match its type tag")
            mapped["children"] = [self._lower_action(child) for child in action.children]
        kind = action.type
        if kind == "move_z_counts" and action.payload_capture is not None and self.backend_mode == "codesys":
            raise ValueError("CODESYS hosted SFC does not support payload_capture until a PLC contract exists")
        if kind == "payload_tag" and self.backend_mode == "codesys":
            raise ValueError("CODESYS hosted SFC does not support payload_tag until a PLC contract exists")
        if kind not in self._SUPPORTED:
            raise ValueError(f"Studio hosted runner does not support SFC action type {kind!r}")
        if kind in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}:
            point = next((item for item in self.chart.points if item.id == action.point_id), None)
            if point is None or point.encoder_counts is None:
                raise ValueError(f"Count move {action.id!r} has no encoder-count point")
        return mapped

    def _child_document(self, block: dict[str, object]) -> dict[str, object]:
        referenced_point_ids = set(self._iter_referenced_point_ids(block))
        reserved = {
            self.chart.chart_id,
            *(point.id for point in self.chart.points),
            *(tool.id for tool in self.chart.tools),
            *(step.id for step in self.chart.steps),
            *(transition.id for transition in self.chart.transitions),
            *self._actions.keys(),
        }
        suffix = 0
        while True:
            document_id = f"hostedSfc{suffix}"
            if document_id not in reserved:
                break
            suffix += 1
        document: dict[str, object] = {
            "schema_version": 1,
            "document_id": document_id,
            "name": f"Hosted SFC {self.chart.name}"[:100],
            "revision": self.chart.revision,
            "simulation_only": False,
            "machine_binding": None,
            "execution_mode": self.backend_mode,
            "sequence_loop_count": 1,
            "points": [
                point.to_mapping()
                for point in self.chart.points
                if point.id in referenced_point_ids
            ],
            # Vacuum nodes have already been lowered to exact physical DO writes.
            "tools": [],
            "blocks": [block],
        }
        if self.backend_mode == "codesys":
            document["codesys_execution"] = "encoder_counts"
        return document

    def _drive_runtime(self, now_ms: int) -> None:
        snapshot = self._runtime_snapshot
        runtime = self._runtime
        if snapshot is None or runtime is None:
            return
        if snapshot.state is RuntimeState.FAULTED:
            self._request_controlled_stop(now_ms, snapshot.reason or "SFC runtime fault")
            return
        if snapshot.state is RuntimeState.STOPPED:
            self._request_controlled_stop(now_ms, snapshot.reason or "SFC stopped")
            return
        if snapshot.state is RuntimeState.COMPLETED:
            self._clear_child_pending()
            self._publish(HostedSfcState.COMPLETED, "All chart steps completed")
            return

        ticket = snapshot.active_action_ticket
        if ticket is None or snapshot.action_phase is not ActionPhase.DISPATCHED:
            self._publish(self._state, "SFC is evaluating fresh DI evidence, timers, or internal waits")
            return
        if ticket == self._pending_ticket:
            return
        action = self._actions.get(ticket.action_id)
        child_document = self._child_documents.get(ticket.action_id)
        if action is None or child_document is None:
            self._latch_runtime_fault(now_ms, f"No prevalidated child document for action {ticket.action_id!r}")
            return
        if not self._captured_identities_match():
            self._handle_transport_loss(
                now_ms, "Captured identity changed before child dispatch"
            )
            return
        try:
            self._ensure_preflight_current()
        except Exception as exc:
            self._latch_runtime_fault(
                now_ms,
                f"Hosted child preflight no longer passes before dispatch: {exc}",
            )
            return
        if self._authorized_backend is not None and self.runner.backend_mode != self._authorized_backend:
            self._latch_unresolved(
                now_ms,
                f"Authorized backend changed from {self._authorized_backend} before child dispatch; no command was sent",
            )
            return
        reason = self.runner.readiness_reason(for_pending=False)
        if reason:
            self._latch_runtime_fault(now_ms, f"Runner safety gate closed before child dispatch: {reason}")
            return
        boundary_available, boundary_reason = self._runner_child_action_boundary()
        if not boundary_available:
            self._latch_runtime_fault(now_ms, boundary_reason)
            return
        if not runtime.accept(ticket, now_ms=now_ms):
            self._runtime_snapshot = runtime.snapshot()
            self._drive_runtime(now_ms)
            return

        # Set correlation state before start(); runner status callbacks may be
        # synchronous and must already belong to this chart action.
        self._pending_ticket = ticket
        self._child_waiting = True
        self._child_started = False
        self._child_status = None
        self._runtime_snapshot = runtime.snapshot()
        # A start attempt may have reached the shared runner even if it rejects
        # synchronously or raises after publishing an intermediate status.
        self._may_have_dispatched_or_stopped = True
        try:
            accepted = self.runner.start(
                child_document,
                confirmed_exclusive_control=True,
                expected_session=self._captured_session,
                expected_connection_session=self._captured_connection_session,
            )
        except Exception:
            # The runner may have published an intermediate status before an
            # observer failed. Inspect its machine state below; never infer
            # admission or completion from the exception text.
            accepted = False
        if not accepted and self._child_waiting:
            runner_state = self.runner.state
            if runner_state in {"stopping", "unresolved"}:
                self._publish(
                    HostedSfcState.STOPPING if runner_state == "stopping" else HostedSfcState.UNRESOLVED,
                    "Child start did not remain running; existing runner owns the stop outcome",
                )
            elif self.runner.stop_terminal_confirmed:
                self._finish_known_stop(runner_state)
            elif self._child_started:
                # A synchronous terminal callback may have already handled it.
                return
            else:
                self._fail_runtime_and_request_stop(now_ms, "Existing runner rejected the child start")

    def _complete_child_action(self) -> None:
        runtime = self._runtime
        ticket = self._pending_ticket
        action = self._actions.get(ticket.action_id) if ticket is not None else None
        if runtime is None or ticket is None or action is None:
            self._latch_runtime_fault(self._now_ms(), "Completed child action lost its chart ticket")
            return
        now_ms = self._now_ms()
        if type(now_ms) is not int or now_ms < 0:
            self._latch_unresolved(0, "Host monotonic clock is invalid")
            return
        self._child_waiting = False
        self._child_started = False
        self._pending_ticket = None
        missing_overload_branch = self._capture_payload_result(ticket, action)

        if self._contains_motion(action):
            result = ActionResult.MOTION_DONE
            settled_idle = True
        elif isinstance(action, RepeatNode):
            result = ActionResult.ACTION_DONE
            settled_idle = False
        else:
            result = ActionResult.WRITE_ACK
            settled_idle = False
        runtime.complete(
            ticket,
            now_ms=now_ms,
            result=result,
            settled_idle=settled_idle,
            detail=(
                "Existing sequence runner reached its completed state; motion completion includes correlated DONE and settled idle."
                if result is ActionResult.MOTION_DONE
                else "Existing sequence runner confirmed the Tag metadata commit; this does not imply motion completion or physical output proof."
                if action.type == "payload_tag"
                else "Existing sequence runner reached its completed state; write echo is not physical output proof."
            ),
        )
        self._runtime_snapshot = runtime.snapshot()
        if missing_overload_branch:
            self._latch_runtime_fault(
                now_ms,
                "Payload estimate classified as overload with no explicit SFC overload branch; controlled STOP requested.",
            )
            return
        self._drive_runtime(now_ms)

    def _record_child_failure(self, child_state: str) -> None:
        snapshot = self._runtime_snapshot
        ticket = self._pending_ticket
        if snapshot is None:
            return
        if snapshot.state in {
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        }:
            return
        reason = (
            self._child_stop_reason
            or snapshot.reason
            or (
                self._child_status.message.strip()
                if isinstance(self._child_status, DirectSequenceStatus)
                and isinstance(self._child_status.message, str)
                and self._child_status.message.strip()
                else f"Existing runner ended the action in {child_state} after its controlled STOP path"
            )
        )

        # The runner has already completed its STOP/disarm sequence. Finalize
        # the local chart from the latched child result without asking the
        # runtime to refresh DI after STOP; that old sample cannot replace the
        # primary child failure with a secondary freshness error.
        now_ms = self._now_ms()
        evaluated_at_ms = snapshot.evaluated_at_ms
        event_at_ms = (
            now_ms
            if type(now_ms) is int
            and now_ms >= 0
            and (evaluated_at_ms is None or now_ms >= evaluated_at_ms)
            else None
        )
        events = list(snapshot.events)
        if event_at_ms is not None:
            if ticket is not None:
                events.append(RuntimeEvent(
                    sequence=(events[-1].sequence + 1) if events else 1,
                    kind=RuntimeEventKind.ACTION_FAILED,
                    at_ms=event_at_ms,
                    message=reason,
                    run_id=snapshot.run_id,
                    step_id=snapshot.active_step_id,
                    step_visit_id=snapshot.step_visit_id,
                    action_ticket=ticket,
                    action_result=ActionResult.FAILED,
                ))
            fault_sequence = (events[-1].sequence + 1) if events else 1
            events.append(RuntimeEvent(
                sequence=fault_sequence,
                kind=RuntimeEventKind.FAULT,
                at_ms=event_at_ms,
                message=reason,
                run_id=snapshot.run_id,
                step_id=snapshot.active_step_id,
                step_visit_id=snapshot.step_visit_id,
                details={"code": "child_runner_failed"},
            ))
            events.append(RuntimeEvent(
                sequence=fault_sequence + 1,
                kind=RuntimeEventKind.CONTROLLED_STOP_REQUIRED,
                at_ms=event_at_ms,
                message="Runtime fault requires the adapter's existing controlled-stop path",
                run_id=snapshot.run_id,
                step_id=snapshot.active_step_id,
                step_visit_id=snapshot.step_visit_id,
                details={"reason": reason, "code": "child_runner_failed"},
            ))

        changes = {
            "state": RuntimeState.FAULTED if child_state == "failed" else RuntimeState.STOPPED,
            "reason": reason,
            "events": tuple(events),
        }
        if event_at_ms is not None:
            changes["evaluated_at_ms"] = event_at_ms
            if snapshot.input_age_ms is not None and evaluated_at_ms is not None:
                changes["input_age_ms"] = snapshot.input_age_ms + event_at_ms - evaluated_at_ms
        self._runtime_snapshot = replace(snapshot, **changes)

    def _retain_child_stop_reason(
        self, status: DirectSequenceStatus, child_state: str,
    ) -> tuple[str, bool]:
        """Latch the first child abort reason without acquiring another DI sample."""
        if self._child_stop_reason is not None:
            return self._child_stop_reason, False

        snapshot = self._runtime_snapshot
        existing_reason = snapshot.reason if snapshot is not None else None
        status_reason = status.message.strip() if isinstance(status.message, str) else ""
        reason = existing_reason or status_reason or f"Child runner entered {child_state}"
        self._child_stop_reason = reason

        if snapshot is None:
            return reason, True
        if snapshot.state in {
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        }:
            if snapshot.reason != reason:
                self._runtime_snapshot = replace(snapshot, reason=reason)
            return reason, True

        self._runtime_snapshot = replace(snapshot, reason=reason)
        return reason, True

    @staticmethod
    def _contains_motion(action: ProgramNode) -> bool:
        if action.type in {
            "move_xy_counts", "move_z_counts", "move_xyz_counts", "move_point", "move_z"
        }:
            return True
        if isinstance(action, RepeatNode):
            return any(StudioHostedSfcAdapter._contains_motion(child) for child in action.children)
        return False

    def _latch_runtime_fault(self, now_ms: int, reason: str) -> None:
        if self._runtime is not None and self._runtime_snapshot is not None:
            if self._runtime_snapshot.state not in {
                RuntimeState.COMPLETED,
                RuntimeState.STOPPED,
                RuntimeState.FAULTED,
            }:
                self._runtime_snapshot = self._runtime.stop(now_ms, reason)
        self._request_controlled_stop(now_ms, reason)

    def _fail_runtime_and_request_stop(self, now_ms: int, reason: str) -> None:
        runtime = self._runtime
        ticket = self._pending_ticket
        if runtime is not None and ticket is not None:
            runtime.complete(ticket, now_ms=now_ms, result=ActionResult.FAILED, detail=reason)
            self._runtime_snapshot = runtime.snapshot()
        elif runtime is not None and self._runtime_snapshot is not None and self._runtime_snapshot.state not in {
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        }:
            self._runtime_snapshot = runtime.stop(now_ms, reason)
        self._request_controlled_stop(now_ms, reason)

    def _request_controlled_stop(self, now_ms: int, reason: str) -> None:
        if self._state is HostedSfcState.UNRESOLVED:
            return
        if self.runner.stop_terminal_confirmed:
            self._finish_known_stop(self.runner.state)
            return
        if self.runner.state in {"stopping", "unresolved"}:
            self._publish(
                HostedSfcState.STOPPING if self.runner.state == "stopping" else HostedSfcState.UNRESOLVED,
                "Existing runner is resolving its one-shot STOP/disarm path",
            )
            return
        if self._child_waiting and self.runner.state == "running":
            self._stop_requested = True
            self._may_have_dispatched_or_stopped = True
            if self.runner.request_stop(reason):
                self._publish(HostedSfcState.STOPPING, "Priority STOP requested through the active child runner")
                return
            if self.runner.state in {"stopping", "unresolved"}:
                self._publish(
                    HostedSfcState.STOPPING if self.runner.state == "stopping" else HostedSfcState.UNRESOLVED,
                    "Active child runner owns STOP/disarm resolution",
                )
                return

        if not self._captured_identities_match():
            self._handle_transport_loss(
                now_ms,
                f"{reason}; captured session no longer owns the connection",
            )
            return
        self._stop_requested = True
        self._clear_child_pending()
        self._may_have_dispatched_or_stopped = True
        try:
            accepted = self.runner.request_external_stop(
                reason,
                expected_session=self._captured_session,
                expected_connection_session=self._captured_connection_session,
            )
        except Exception:
            accepted = False
        if accepted:
            if self.runner.stop_terminal_confirmed:
                self._finish_known_stop(self.runner.state)
            elif self.runner.state == "stopping":
                self._publish(HostedSfcState.STOPPING, "Priority STOP queued through the existing runner")
            else:
                self._publish(HostedSfcState.UNRESOLVED, "STOP was attempted but its outcome is unresolved; lease retained")
            return
        if self.runner.stop_terminal_confirmed:
            self._finish_known_stop(self.runner.state)
        else:
            self._publish(HostedSfcState.UNRESOLVED, "Existing runner could not safely start STOP; lease retained")

    def _finish_known_stop(self, runner_state: str) -> None:
        self._clear_child_pending()
        self._stop_requested = False
        detail = (
            f"Primary child runner reason: {self._child_stop_reason}. "
            if self._child_stop_reason else ""
        )
        self._publish(
            HostedSfcState.STOPPED if runner_state == "stopped" else HostedSfcState.FAILED,
            f"{detail}Existing runner confirmed STOP and required output release; physical terminal behavior remains unverified",
        )

    def _handle_transport_loss(self, now_ms: int, reason: str) -> None:
        if self._state is HostedSfcState.UNRESOLVED:
            return
        if self._may_have_dispatched_or_stopped:
            self._latch_unresolved(
                now_ms,
                f"{reason}; physical STOP/output result is unknown",
            )
            return
        self._clear_child_pending()
        snapshot = self._runtime_snapshot
        if snapshot is not None:
            local_reason = f"Locally interrupted: {reason}"
            changes: dict[str, object] = {
                "state": RuntimeState.FAULTED,
                "reason": local_reason,
            }
            if (
                type(now_ms) is int
                and now_ms >= 0
                and type(snapshot.evaluated_at_ms) is int
                and now_ms >= snapshot.evaluated_at_ms
            ):
                elapsed_ms = now_ms - snapshot.evaluated_at_ms
                changes["evaluated_at_ms"] = now_ms
                if snapshot.input_age_ms is not None:
                    changes["input_age_ms"] = snapshot.input_age_ms + elapsed_ms
            self._runtime_snapshot = replace(snapshot, **changes)
        self._runtime = None
        self._publish(
            HostedSfcState.FAILED,
            f"{reason}; no SFC physical child/STOP was dispatched; controller/output state not read back",
        )

    def _latch_unresolved(self, now_ms: int, reason: str) -> None:
        if self._runtime is not None and self._runtime_snapshot is not None and self._runtime_snapshot.state not in {
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        }:
            try:
                self._runtime_snapshot = self._runtime.stop(now_ms, reason)
            except (TypeError, ValueError):
                pass
        self._clear_child_pending()
        self._publish(HostedSfcState.UNRESOLVED, reason)
        # Freeze an active compound child as well as the chart. This hook only
        # cancels local advancement; the worker remains the shutdown owner.
        # Publish first so synchronous runner callbacks see the latched state.
        self.runner.on_transport_ending(reason)

    def _captured_identities_match(self) -> bool:
        if (
            self._captured_session is None
            or self._captured_connection_session is None
            or self._runtime_session_id is None
            or self.runner.backend_mode != self.backend_mode
        ):
            return False
        try:
            return (
                self._session_supplier() == self._captured_session
                and self._connection_session_supplier() == self._captured_connection_session
                and self._runtime_session_id_supplier() == self._runtime_session_id
            )
        except Exception:
            return False

    def _codesys_control_release_pending(self) -> bool:
        """Allow only an expected owner release while correlated STOP is pending."""
        if (
            self.backend_mode != "codesys"
            or self.runner.backend_mode != "codesys"
            or self._stop_requested is not True
            or self.runner.stop_attempted is not True
            or self.runner.state != "stopping"
            or self.runner.stop_terminal_confirmed
            or self._captured_connection_session is None
        ):
            return False
        try:
            live_session = self._session_supplier()
            live_connection = self._connection_session_supplier()
        except Exception:
            return False
        return (
            live_session is None
            and live_connection == self._captured_connection_session
        )

    def _clear_child_pending(self) -> None:
        self._pending_ticket = None
        self._child_waiting = False
        self._child_started = False

    def _now_ms(self) -> int:
        try:
            return self._clock_ms()
        except Exception:
            return -1

    def _publish(self, state: HostedSfcState, message: str) -> None:
        if state in {HostedSfcState.COMPLETED, HostedSfcState.STOPPED, HostedSfcState.FAILED}:
            if self._payload_tag_context is not None:
                # The parent run no longer owns a Tag transaction context.
                # Restore the Direct runner's standalone context behavior.
                self.runner.payload_tag_context = None
                self._payload_tag_context = None
        self._state = state
        self._message = message
        self._publish_runtime_trace()
        event = HostedSfcStatus(
            state,
            self._runtime_snapshot,
            self._child_status,
            message,
        )
        try:
            self._status_changed(event)
        except Exception:
            # UI/status observers cannot change command ownership or safety.
            pass

    def _publish_runtime_trace(self) -> None:
        """Publish newly journaled runtime events once, independent of polling."""
        snapshot = self._runtime_snapshot
        if snapshot is None:
            return
        for runtime_event in snapshot.events:
            if runtime_event.sequence <= self._last_trace_event_sequence:
                continue
            self._last_trace_event_sequence = runtime_event.sequence
            message = self._format_runtime_trace(runtime_event, snapshot)
            if message is not None:
                self._emit_trace_message(message)

    def _emit_trace_message(self, message: str) -> None:
        event = HostedSfcStatus(
            self._state,
            self._runtime_snapshot,
            self._child_status,
            f"SFC TRACE {message}",
        )
        try:
            self._status_changed(event)
        except Exception:
            # Diagnostics observers cannot change command ownership or safety.
            pass

    def _format_runtime_trace(
        self,
        event: RuntimeEvent,
        snapshot: RuntimeSnapshot,
    ) -> str | None:
        details = event.details
        if event.kind is RuntimeEventKind.RUN_STARTED:
            return f"run started id={event.run_id!r}"
        if event.kind is RuntimeEventKind.STEP_ENTERED:
            step = self._steps_by_id.get(event.step_id or "")
            name = str(details.get("step_name") or (step.name if step is not None else "?"))
            return (
                f"step entered name={name!r} id={event.step_id!r} "
                f"visit={event.step_visit_id!r}"
            )
        if event.kind is RuntimeEventKind.ACTION_DELAY_STARTED:
            action_id = str(details.get("action_id") or "?")
            context = self._format_action_context(
                action_id,
                event.step_id,
                details.get("action_index"),
                event.step_visit_id,
            )
            duration_ms = details.get("duration_ms")
            return f"action started {context} internal_wait_ms={duration_ms!r}"
        if event.kind in {
            RuntimeEventKind.ACTION_DISPATCHED,
            RuntimeEventKind.ACTION_ACCEPTED,
        }:
            action_id = (
                event.action_ticket.action_id
                if event.action_ticket is not None
                else str(details.get("action_id") or "?")
            )
            context = self._format_action_context(
                action_id,
                event.step_id,
                self._event_action_index(event, snapshot),
                event.step_visit_id,
            )
            if event.kind is RuntimeEventKind.ACTION_DISPATCHED:
                return f"action dispatch requested by SFC runtime {context}"
            return (
                f"action accepted by SFC adapter {context} "
                "physical_runner_admission='pending'"
            )
        if event.kind is RuntimeEventKind.ACTION_ACKNOWLEDGED:
            action_id = (
                event.action_ticket.action_id
                if event.action_ticket is not None
                else "?"
            )
            context = self._format_action_context(
                action_id,
                event.step_id,
                self._event_action_index(event, snapshot),
                event.step_visit_id,
            )
            result = event.action_result.value if event.action_result is not None else None
            return (
                f"action write acknowledged {context} result={result!r} "
                "physical_output='unverified'"
            )
        if event.kind is RuntimeEventKind.ACTION_DONE_AWAITING_IDLE:
            action_id = (
                event.action_ticket.action_id
                if event.action_ticket is not None
                else "?"
            )
            context = self._format_action_context(
                action_id,
                event.step_id,
                self._event_action_index(event, snapshot),
                event.step_visit_id,
            )
            return f"motion DONE received; awaiting settled idle {context}"
        if event.kind is RuntimeEventKind.ACTION_COMPLETED:
            action_id = (
                event.action_ticket.action_id
                if event.action_ticket is not None
                else str(details.get("action_id") or "?")
            )
            context = self._format_action_context(
                action_id,
                event.step_id,
                self._event_action_index(event, snapshot),
                event.step_visit_id,
            )
            result = event.action_result.value if event.action_result is not None else None
            completion = details.get("completion")
            verification = (
                "write_ack_only_output_not_verified"
                if event.action_result is ActionResult.WRITE_ACK
                else "correlated_done_and_settled_idle"
                if event.action_result is ActionResult.MOTION_DONE
                else "runner_terminal"
            )
            return (
                f"action completed {context} result={result!r} "
                f"completion={completion!r} verification={verification}"
            )
        if event.kind is RuntimeEventKind.ACTION_FAILED:
            action_id = (
                event.action_ticket.action_id
                if event.action_ticket is not None
                else str(details.get("action_id") or "?")
            )
            context = self._format_action_context(
                action_id,
                event.step_id,
                self._event_action_index(event, snapshot),
                event.step_visit_id,
            )
            result = event.action_result.value if event.action_result is not None else None
            return f"action failed {context} result={result!r} reason={event.message!r}"
        if event.kind is RuntimeEventKind.TRANSITION_TAKEN:
            from_step = self._steps_by_id.get(str(details.get("from_step_id") or ""))
            to_step = self._steps_by_id.get(str(details.get("to_step_id") or ""))
            predicate = details.get("predicate")
            guard_reason = getattr(predicate, "message", None)
            reason = event.message
            if guard_reason:
                reason = f"{reason}; guard={guard_reason}"
            from_name = from_step.name if from_step is not None else "?"
            to_name = to_step.name if to_step is not None else "?"
            return (
                f"transition taken id={event.transition_id!r} "
                f"from={from_name!r} "
                f"id={details.get('from_step_id')!r} "
                f"to={to_name!r} "
                f"id={details.get('to_step_id')!r} reason={reason!r}"
            )
        if event.kind is RuntimeEventKind.RUN_COMPLETED:
            step = self._steps_by_id.get(snapshot.active_step_id or "")
            current = (
                f"step={step.name!r} id={step.id!r} "
                if step is not None
                else ""
            )
            return f"run completed {current}reason={snapshot.reason!r}"
        if event.kind is RuntimeEventKind.STOP:
            return f"stop requested reason={details.get('reason', event.message)!r}"
        if event.kind is RuntimeEventKind.FAULT:
            code = details.get("code")
            return f"run failed reason={event.message!r} code={code!r}"
        if event.kind is RuntimeEventKind.CONTROLLED_STOP_REQUIRED:
            reason = details.get("reason", event.message)
            return f"controlled stop required reason={reason!r}"
        return None

    def _event_action_index(
        self,
        event: RuntimeEvent,
        snapshot: RuntimeSnapshot,
    ) -> int | None:
        index = event.details.get("action_index")
        if type(index) is int:
            return index
        action_id = (
            event.action_ticket.action_id
            if event.action_ticket is not None
            else event.details.get("action_id")
        )
        for prior in reversed(snapshot.events):
            if prior.sequence >= event.sequence or prior.step_visit_id != event.step_visit_id:
                continue
            if prior.kind not in {
                RuntimeEventKind.ACTION_DISPATCHED,
                RuntimeEventKind.ACTION_DELAY_STARTED,
            }:
                continue
            prior_action_id = (
                prior.action_ticket.action_id
                if prior.action_ticket is not None
                else prior.details.get("action_id")
            )
            prior_index = prior.details.get("action_index")
            if prior_action_id == action_id and type(prior_index) is int:
                return prior_index
        return None

    def _event_action_index_for_ticket(self, ticket: ActionTicket | None) -> int | None:
        if ticket is None or self._runtime_snapshot is None:
            return None
        for event in reversed(self._runtime_snapshot.events):
            if (
                event.kind is RuntimeEventKind.ACTION_DISPATCHED
                and event.action_ticket == ticket
            ):
                index = event.details.get("action_index")
                return index if type(index) is int else None
        return None

    def _format_action_context(
        self,
        action_id: str,
        step_id: str | None,
        action_index: object,
        step_visit_id: int | None = None,
    ) -> str:
        step = self._steps_by_id.get(step_id or "")
        action = self._actions.get(action_id)
        index = action_index if type(action_index) is int else None
        if index is None and step is not None:
            index = next(
                (
                    candidate_index
                    for candidate_index, candidate in enumerate(step.entry_actions)
                    if candidate.id == action_id
                ),
                None,
            )
        ordinal = str(index + 1) if index is not None else "?"
        count = str(len(step.entry_actions)) if step is not None else "?"
        type_name = action.type if action is not None else "unknown"
        step_name = step.name if step is not None else "?"
        context = (
            f"step={step_name!r} id={step_id!r} action={ordinal}/{count} "
            f"type={type_name!r} id={action_id!r}"
        )
        if step_visit_id is not None:
            context += f" visit={step_visit_id}"
        point_id = getattr(action, "point_id", None)
        if isinstance(point_id, str):
            point = self._points_by_id.get(point_id)
            point_name = point.name if point is not None else "?"
            context += f" point={point_name!r} id={point_id!r}"
        elif isinstance(action, RepeatNode):
            context += " scope='aggregate'"
            move_points = tuple(
                dict.fromkeys(
                    child.point_id
                    for child in self._iter_actions(action.children)
                    if child.type in {"move_xy_counts", "move_z_counts", "move_xyz_counts"}
                    and isinstance(getattr(child, "point_id", None), str)
                )
            )
            if move_points:
                rendered_points = ", ".join(
                    f"{self._points_by_id[point_id].name!r} id={point_id!r}"
                    if point_id in self._points_by_id
                    else f"name='?' id={point_id!r}"
                    for point_id in move_points
                )
                context += f" move_points=[{rendered_points}]"
        return context


__all__ = ["HostedSfcState", "HostedSfcStatus", "StudioHostedSfcAdapter"]
