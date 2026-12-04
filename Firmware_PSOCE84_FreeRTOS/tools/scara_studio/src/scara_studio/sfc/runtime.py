"""Backend-independent, single-active-Step SFC chart runtime.

This module only emits action requests. A backend must correlate acceptance and
terminal results with the exact ActionTicket; this runtime never talks to hardware.
"""

from __future__ import annotations

from collections import deque
from uuid import uuid4

from .contract import (
    SFCChart,
    Step,
    Transition,
    validate_chart,
)
from .events import (
    ActionPhase,
    ActionResult,
    ActionTicket,
    RuntimeEvent,
    RuntimeEventKind,
    RuntimeSnapshot,
    RuntimeState,
    TransitionStatus,
)
from .inputs import DIObservation, InputTracker, ObservationResult, ObservationStatus
from .predicates import (
    GuardEvaluator,
    PredicateEvaluation,
    PredicateExplanation,
    PredicateState,
    chart_requires_di,
)

class SfcRuntime:
    """Pure evaluator for one immutable SFCChart and one backend session.

    `tick` consumes at most one new acquisition and fires at most one transition.
    It returns a structured snapshot; adapter work is requested only through
    ACTION_DISPATCHED events, never executed here.
    """

    def __init__(
        self,
        chart: SFCChart,
        *,
        session_id: str,
        expected_map_version: int,
        max_age_ms: int = 700,
        max_gap_ms: int = 250,
        journal_capacity: int = 256,
    ) -> None:
        validate_chart(chart)
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session_id must be a nonempty identity")
        if type(journal_capacity) is not int or journal_capacity < 1:
            raise ValueError("journal_capacity must be a positive integer")
        self.chart = chart
        self.expected_session_id = session_id
        self._input_tracker = InputTracker(
            expected_map_version=expected_map_version,
            max_age_ms=max_age_ms,
            max_gap_ms=max_gap_ms,
        )
        self._steps = {step.id: step for step in chart.steps}
        self._outgoing: dict[str, tuple[Transition, ...]] = {
            step.id: tuple(sorted(
                (transition for transition in chart.transitions if transition.from_step_id == step.id),
                key=lambda transition: transition.priority,
            ))
            for step in chart.steps
        }
        self._requires_di = chart_requires_di(tuple(t.guard for t in chart.transitions))
        self._journal: deque[RuntimeEvent] = deque(maxlen=journal_capacity)
        self._event_sequence = 0
        self._last_now_ms: int | None = None
        self._reset_run_state()

    def _reset_run_state(self) -> None:
        self._state = RuntimeState.IDLE
        self._run_id: str | None = None
        self._run_session_id: str | None = None
        self._boot_epoch: str | None = None
        self._active_step: Step | None = None
        self._step_visit_id: int | None = None
        self._visit_counter = 0
        self._step_deadline_ms: int | None = None
        self._action_index = 0
        self._actions_done = False
        self._active_ticket: ActionTicket | None = None
        self._action_phase: ActionPhase | None = None
        self._action_deadline_ms: int | None = None
        self._delay_deadline_ms: int | None = None
        self._delay_action_id: str | None = None
        self._eligible_at_ms: int | None = None
        self._guard_evaluators: dict[str, GuardEvaluator] = {}
        self._transition_statuses: tuple[TransitionStatus, ...] = ()
        self._latest_observation: DIObservation | None = None
        self._input_status: ObservationStatus | None = None
        self._input_reason: str | None = None
        self._input_seen = False
        self._payload_result: str | None = None
        self._reason: str | None = None
        self._stop_required_emitted = False

    @property
    def events(self) -> tuple[RuntimeEvent, ...]:
        return tuple(self._journal)

    def snapshot(self) -> RuntimeSnapshot:
        """Return an immutable current snapshot, including before start()."""
        transition_statuses = self._transition_statuses
        if self._active_step is not None and self._eligible_at_ms is not None and not transition_statuses:
            transition_statuses = self._build_transition_statuses(
                now_ms=self._last_now_ms if self._last_now_ms is not None else self._eligible_at_ms,
                observation=self._latest_observation,
                observation_is_new=False,
                payload_result=self._payload_result,
            )
        transition_deadlines = [status.deadline_ms for status in transition_statuses]
        deadlines = [
            deadline for deadline in (
                self._step_deadline_ms,
                self._action_deadline_ms,
                self._delay_deadline_ms,
                *transition_deadlines,
            )
            if deadline is not None
        ]
        action_id = self._active_ticket.action_id if self._active_ticket is not None else self._delay_action_id
        eligible_ids = (
            tuple(transition.id for transition in self._outgoing[self._active_step.id])
            if self._active_step is not None and self._eligible_at_ms is not None
            else ()
        )
        latest_observation = self._latest_observation
        input_age_ms = (
            max(0, latest_observation.source_age_ms + self._last_now_ms - latest_observation.received_at_ms)
            if latest_observation is not None and self._last_now_ms is not None
            else None
        )
        input_valid = (
            bool(
                self._input_status in (ObservationStatus.NEW, ObservationStatus.DUPLICATE)
                and latest_observation is not None
                and latest_observation.valid
            )
            if self._input_status is not None
            else None
        )
        return RuntimeSnapshot(
            state=self._snapshot_state(),
            run_id=self._run_id,
            session_id=self._run_session_id,
            boot_epoch=self._boot_epoch,
            active_step_id=self._active_step.id if self._active_step is not None else None,
            step_visit_id=self._step_visit_id,
            active_action_id=action_id,
            active_action_ticket=self._active_ticket,
            action_phase=self._action_phase,
            actions_done=self._actions_done,
            eligible_transition_ids=eligible_ids,
            transitions=transition_statuses,
            step_deadline_ms=self._step_deadline_ms,
            limiting_deadline_ms=min(deadlines) if deadlines else None,
            input_status=self._input_status,
            input_reason=self._input_reason,
            reason=self._reason,
            events=tuple(self._journal),
            evaluated_at_ms=self._last_now_ms,
            input_age_ms=input_age_ms,
            input_valid=input_valid,
            input_sample_sequence=(
                latest_observation.sample_sequence if latest_observation is not None else None
            ),
        )

    def _snapshot_state(self) -> RuntimeState:
        if self._state in (RuntimeState.IDLE, RuntimeState.COMPLETED, RuntimeState.STOPPED, RuntimeState.FAULTED):
            return self._state
        if self._requires_di and not self._input_seen:
            return RuntimeState.WAITING_INPUT
        if self._active_ticket is not None or self._delay_deadline_ms is not None:
            return RuntimeState.ACTION_ACCEPTED if self._action_phase is ActionPhase.ACCEPTED else RuntimeState.ACTION_PENDING
        if self._actions_done:
            return RuntimeState.WAITING_TRANSITION
        return RuntimeState.READY

    def start(self, now_ms: int, session_id: str) -> RuntimeSnapshot:
        """Start a new run after construction or explicit reset."""
        self._advance_clock(now_ms)
        if self._state is not RuntimeState.IDLE:
            raise RuntimeError("Runtime must be idle; call reset() after a terminal run")
        if not isinstance(session_id, str) or not session_id:
            raise ValueError("session_id must be a nonempty identity")
        if session_id != self.expected_session_id:
            raise ValueError("start session_id does not match the runtime's constructed backend session")
        self._input_tracker.reset()
        self._payload_result = None
        self._run_id = uuid4().hex
        self._run_session_id = session_id
        self._state = RuntimeState.READY
        self._reason = None
        self._emit(RuntimeEventKind.RUN_STARTED, now_ms, "SFC run started", details={
            "chart_id": self.chart.chart_id,
            "revision": self.chart.revision,
            "execution_owner": self.chart.execution_owner,
        })
        self._enter_step(self._steps[self.chart.initial_step_id], now_ms)
        return self.snapshot()

    def reset(self) -> RuntimeSnapshot:
        """Discard volatile run state; an adapter must independently gate restart safety."""
        if self._state not in (
            RuntimeState.IDLE,
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        ):
            raise RuntimeError("Runtime can only be reset while idle or terminal")
        self._input_tracker.reset()
        self._payload_result = None
        self._reset_run_state()
        return self.snapshot()

    def stop(self, now_ms: int, reason: str = "operator_stop") -> RuntimeSnapshot:
        """Latch priority STOP and suppress all future dispatch until reset/start."""
        if self._state in (RuntimeState.COMPLETED, RuntimeState.STOPPED, RuntimeState.FAULTED):
            return self.snapshot()
        self._advance_clock(now_ms)
        if self._state is RuntimeState.IDLE:
            self._state = RuntimeState.STOPPED
            self._run_id = uuid4().hex
            self._run_session_id = self.expected_session_id
        self._state = RuntimeState.STOPPED
        self._reason = str(reason) or "operator_stop"
        self._emit(
            RuntimeEventKind.STOP,
            now_ms,
            "Priority STOP latched; no further action dispatch is permitted",
            details={"reason": self._reason, "controlled_stop_required": True},
        )
        return self.snapshot()

    def tick(
        self,
        now_ms: int,
        observation: DIObservation | None = None,
        *,
        payload_result: str | None = None,
    ) -> RuntimeSnapshot:
        """Advance timers and predicates without replaying duplicate observations."""
        if payload_result is not None and (
            type(payload_result) is not str
            or payload_result not in {"underload", "good", "oversize", "overload"}
        ):
            raise ValueError("payload_result must be underload, good, oversize, overload, or None")
        if self._state in (RuntimeState.IDLE, RuntimeState.COMPLETED, RuntimeState.STOPPED, RuntimeState.FAULTED):
            return self.snapshot()
        self._advance_clock(now_ms)
        self._payload_result = payload_result

        observation_is_new = False
        if self._requires_di:
            if not self._input_seen and observation is None:
                self._input_status = None
                self._input_reason = "Waiting for the first fresh DI acquisition"
                if self._step_deadline_ms is not None and now_ms >= self._step_deadline_ms:
                    step_id = self._active_step.id if self._active_step is not None else "?"
                    self._fault(now_ms, f"Step {step_id} timed out before the first DI acquisition", code="input_admission_timeout")
                elif self._eligible_at_ms is not None:
                    self._transition_statuses = self._build_transition_statuses(
                        now_ms=now_ms, observation=None, observation_is_new=False,
                        payload_result=payload_result,
                    )
                    if self._transition_statuses and all(
                        status.state is PredicateState.EXPIRED for status in self._transition_statuses
                    ):
                        self._fault(now_ms, "All transition wait windows expired before the first DI acquisition", code="transition_timeout")
                return self.snapshot()
            result = self._consume_input(now_ms, observation)
            if result.status in (ObservationStatus.UNAVAILABLE, ObservationStatus.IDENTITY_CHANGED):
                self._fault(now_ms, result.reason, code=f"input_{result.status.value}")
                return self.snapshot()
            observation_is_new = result.status is ObservationStatus.NEW
        elif observation is not None and observation.session_id != self._run_session_id:
            self._input_status = ObservationStatus.IDENTITY_CHANGED
            self._input_reason = "DI session identity does not match this run"
            self._fault(now_ms, self._input_reason, code="input_identity_changed")
            return self.snapshot()

        if self._active_step is None:
            self._fault(now_ms, "Runtime has no active Step", code="missing_active_step")
            return self.snapshot()
        if self._step_deadline_ms is not None and now_ms >= self._step_deadline_ms:
            self._fault(now_ms, f"Step {self._active_step.id} timed out", code="step_timeout")
            return self.snapshot()
        if self._active_ticket is not None and self._action_deadline_ms is not None and now_ms >= self._action_deadline_ms:
            self._emit(
                RuntimeEventKind.ACTION_FAILED,
                now_ms,
                "Entry action timed out before correlated terminal completion",
                action_ticket=self._active_ticket,
                action_result=ActionResult.TIMED_OUT,
                details={"deadline_ms": self._action_deadline_ms},
            )
            self._fault(now_ms, "Entry action timed out", code="action_timeout")
            return self.snapshot()
        if self._delay_deadline_ms is not None and now_ms >= self._delay_deadline_ms:
            self._finish_delay(now_ms)
            return self.snapshot()

        if not self._actions_done:
            if self._requires_di and not self._input_seen:
                return self.snapshot()
            if self._active_ticket is None and self._delay_deadline_ms is None:
                self._dispatch_next_action(now_ms)
            return self.snapshot()

        if self._eligible_at_ms is None:
            self._fault(now_ms, "Action sequence completed without transition eligibility", code="missing_eligibility")
            return self.snapshot()

        statuses = self._build_transition_statuses(
            now_ms=now_ms,
            observation=self._latest_observation,
            observation_is_new=observation_is_new,
            payload_result=payload_result,
        )
        self._transition_statuses = statuses
        ready = next((status for status in statuses if status.state is PredicateState.TRUE), None)
        if ready is not None:
            transition = next(t for t in self._outgoing[self._active_step.id] if t.id == ready.transition_id)
            self._take_transition(transition, now_ms)
            return self.snapshot()

        if statuses and all(status.state is PredicateState.EXPIRED for status in statuses):
            expired = ", ".join(status.transition_id for status in statuses)
            self._fault(now_ms, f"All transition wait windows expired: {expired}", code="transition_timeout")
        return self.snapshot()

    def accept(self, ticket: ActionTicket, *, now_ms: int) -> bool:
        """Record exact mailbox/controller admission; acceptance never completes motion."""
        if self._is_terminal():
            return False
        self._advance_clock(now_ms)
        if self._refresh_input_for_callback(now_ms):
            return False
        if self._check_callback_deadlines(now_ms):
            return False
        if (
            not isinstance(ticket, ActionTicket)
            or self._active_ticket is None
            or ticket != self._active_ticket
            or self._action_phase is not ActionPhase.DISPATCHED
        ):
            self._ignore_response(now_ms, ticket, "acceptance did not match the outstanding dispatch")
            return False
        self._action_phase = ActionPhase.ACCEPTED
        self._emit(
            RuntimeEventKind.ACTION_ACCEPTED,
            now_ms,
            "Matching action ticket accepted by the adapter",
            action_ticket=ticket,
        )
        return True

    def complete(
        self,
        ticket: ActionTicket,
        *,
        now_ms: int,
        result: ActionResult,
        settled_idle: bool = False,
        detail: str = "",
    ) -> bool:
        """Consume only a terminal response correlated to the accepted active ticket."""
        if self._is_terminal():
            return False
        self._advance_clock(now_ms)
        if self._refresh_input_for_callback(now_ms):
            return False
        if self._check_callback_deadlines(now_ms):
            return False
        if not isinstance(result, ActionResult):
            raise ValueError("result must be an ActionResult")
        if (
            not isinstance(ticket, ActionTicket)
            or self._active_ticket is None
            or ticket != self._active_ticket
            or self._action_phase is not ActionPhase.ACCEPTED
        ):
            self._ignore_response(now_ms, ticket, "completion did not match an accepted outstanding ticket")
            return False

        action = self._current_action()
        if action is None:
            self._ignore_response(now_ms, ticket, "there is no active entry action")
            return False
        action_type = getattr(action, "type", "unknown")
        is_motion = self._contains_motion(action)
        is_compound = action_type in ("vacuum_cycle", "repeat")

        if result in (ActionResult.FAILED, ActionResult.TIMED_OUT, ActionResult.ABORTED, ActionResult.UNRESOLVED):
            self._emit(
                RuntimeEventKind.ACTION_FAILED,
                now_ms,
                detail or f"Action returned {result.value}",
                action_ticket=ticket,
                action_result=result,
            )
            self._fault(now_ms, detail or f"Action {ticket.action_id} ended {result.value}", code=f"action_{result.value}")
            return True

        if result is ActionResult.WRITE_ACK:
            self._emit(
                RuntimeEventKind.ACTION_ACKNOWLEDGED,
                now_ms,
                detail or "Matching action write acknowledgement received",
                action_ticket=ticket,
                action_result=result,
            )
            if is_motion or is_compound:
                return True
            self._complete_action(now_ms, ticket, result, "matching_write_ack")
            return True

        if result is ActionResult.MOTION_DONE:
            if not is_motion:
                self._emit(
                    RuntimeEventKind.ACTION_FAILED,
                    now_ms,
                    "Motion completion was reported for an action with no motion",
                    action_ticket=ticket,
                    action_result=result,
                )
                self._fault(now_ms, "Unexpected motion completion for non-motion action", code="action_protocol_mismatch")
                return True
            if not settled_idle:
                self._emit(
                    RuntimeEventKind.ACTION_DONE_AWAITING_IDLE,
                    now_ms,
                    "Correlated motion DONE received; waiting for settled idle",
                    action_ticket=ticket,
                    action_result=result,
                    details={"settled_idle": False},
                )
                return True
            self._complete_action(now_ms, ticket, result, "motion_done_and_settled_idle")
            return True

        if result is ActionResult.ACTION_DONE:
            if not is_compound or is_motion:
                self._emit(
                    RuntimeEventKind.ACTION_FAILED,
                    now_ms,
                    "Compound terminal completion was reported for an incompatible action",
                    action_ticket=ticket,
                    action_result=result,
                )
                self._fault(now_ms, "Unexpected compound completion result", code="action_protocol_mismatch")
                return True
            self._complete_action(now_ms, ticket, result, "compound_action_done")
            return True

        return False

    def _consume_input(self, now_ms: int, observation: DIObservation | None) -> ObservationResult:
        if observation is None:
            result = self._input_tracker.check(now_ms=now_ms)
        elif observation.session_id != self._run_session_id:
            result = ObservationResult(ObservationStatus.IDENTITY_CHANGED, "DI session identity changed")
        else:
            result = self._input_tracker.accept(observation, now_ms=now_ms)
        self._input_status = result.status
        self._input_reason = result.reason
        if result.status is ObservationStatus.NEW:
            self._latest_observation = result.observation
            self._input_seen = True
            if self._boot_epoch is None:
                self._boot_epoch = result.observation.boot_epoch if result.observation is not None else None
        return result

    def _enter_step(self, step: Step, now_ms: int) -> None:
        self._active_step = step
        self._payload_result = None
        self._visit_counter += 1
        self._step_visit_id = self._visit_counter
        self._step_deadline_ms = now_ms + step.step_timeout_ms
        self._action_index = 0
        self._actions_done = False
        self._active_ticket = None
        self._action_phase = None
        self._action_deadline_ms = None
        self._delay_deadline_ms = None
        self._delay_action_id = None
        self._eligible_at_ms = None
        self._guard_evaluators = {}
        self._transition_statuses = ()
        self._emit(
            RuntimeEventKind.STEP_ENTERED,
            now_ms,
            f"Entered Step {step.name}",
            details={"step_name": step.name, "step_visit_id": self._step_visit_id},
        )
        if not step.entry_actions:
            self._mark_actions_done(now_ms)

    def _mark_actions_done(self, now_ms: int) -> None:
        if self._actions_done or self._active_step is None:
            return
        self._actions_done = True
        self._eligible_at_ms = now_ms
        self._guard_evaluators = {
            transition.id: GuardEvaluator(
                transition.guard,
                stable_ms=transition.stable_ms,
                eligible_at_ms=now_ms,
            )
            for transition in self._outgoing[self._active_step.id]
        }
        if not self._outgoing[self._active_step.id]:
            self._complete_run(now_ms)
            return
        for transition in self._outgoing[self._active_step.id]:
            self._emit(
                RuntimeEventKind.TRANSITION_ELIGIBLE,
                now_ms,
                f"Transition {transition.id} is eligible after entry actions completed",
                transition_id=transition.id,
                details={"deadline_ms": now_ms + transition.wait_timeout_ms},
            )

    def _dispatch_next_action(self, now_ms: int) -> None:
        if self._active_step is None or self._actions_done or self._active_ticket is not None:
            return
        if self._action_index >= len(self._active_step.entry_actions):
            self._mark_actions_done(now_ms)
            return
        node = self._active_step.entry_actions[self._action_index]
        action_id = str(getattr(node, "id"))
        action_type = str(getattr(node, "type", "unknown"))
        if action_type == "wait_time":
            duration_ms = getattr(node, "duration_ms")
            self._delay_action_id = action_id
            self._action_phase = ActionPhase.INTERNAL_DELAY
            self._delay_deadline_ms = now_ms + duration_ms
            self._emit(
                RuntimeEventKind.ACTION_DELAY_STARTED,
                now_ms,
                f"Started internal wait action {action_id}",
                details={
                    "action_id": action_id,
                    "action_type": action_type,
                    "action_index": self._action_index,
                    "duration_ms": duration_ms,
                    "deadline_ms": self._delay_deadline_ms,
                },
            )
            return

        ticket = ActionTicket(
            run_id=self._run_id or "",
            step_visit_id=self._step_visit_id or 0,
            action_id=action_id,
            dispatch_id=uuid4().hex,
        )
        self._active_ticket = ticket
        self._action_phase = ActionPhase.DISPATCHED
        timeout_ms = getattr(node, "timeout_ms", None)
        self._action_deadline_ms = now_ms + timeout_ms if type(timeout_ms) is int and timeout_ms > 0 else None
        self._emit(
            RuntimeEventKind.ACTION_DISPATCHED,
            now_ms,
            f"Dispatch requested for {action_type} action {action_id}",
            action_ticket=ticket,
            details={
                "action_id": action_id,
                "action_type": action_type,
                "action_index": self._action_index,
                "deadline_ms": self._action_deadline_ms,
            },
        )

    def _finish_delay(self, now_ms: int) -> None:
        if self._delay_deadline_ms is None or self._delay_action_id is None:
            return
        action_id = self._delay_action_id
        self._emit(
            RuntimeEventKind.ACTION_COMPLETED,
            now_ms,
            f"Internal wait action {action_id} elapsed",
            details={"action_id": action_id, "completion": "delay_elapsed"},
        )
        self._action_index += 1
        self._delay_deadline_ms = None
        self._delay_action_id = None
        self._action_phase = None
        if self._active_step is not None and self._action_index >= len(self._active_step.entry_actions):
            self._mark_actions_done(now_ms)

    def _complete_action(
        self,
        now_ms: int,
        ticket: ActionTicket,
        result: ActionResult,
        completion: str,
    ) -> None:
        self._emit(
            RuntimeEventKind.ACTION_COMPLETED,
            now_ms,
            f"Entry action {ticket.action_id} reached correlated terminal completion",
            action_ticket=ticket,
            action_result=result,
            details={"completion": completion},
        )
        self._active_ticket = None
        self._action_phase = None
        self._action_deadline_ms = None
        self._action_index += 1
        if self._active_step is not None and self._action_index >= len(self._active_step.entry_actions):
            self._mark_actions_done(now_ms)

    def _build_transition_statuses(
        self,
        *,
        now_ms: int,
        observation: DIObservation | None,
        observation_is_new: bool,
        payload_result: str | None,
    ) -> tuple[TransitionStatus, ...]:
        if self._active_step is None or self._eligible_at_ms is None:
            return ()
        statuses: list[TransitionStatus] = []
        for transition in self._outgoing[self._active_step.id]:
            evaluator = self._guard_evaluators[transition.id]
            evaluation: PredicateEvaluation = evaluator.evaluate(
                now_ms=now_ms,
                observation=observation,
                observation_is_new=observation_is_new,
                payload_result=payload_result,
            )
            deadline_ms = self._eligible_at_ms + transition.wait_timeout_ms
            if now_ms >= deadline_ms:
                explanation = PredicateExplanation(
                    kind="timeout",
                    state=PredicateState.EXPIRED,
                    message="Transition wait deadline reached before the transition was taken",
                    elapsed_ms=max(0, now_ms - self._eligible_at_ms),
                    required_ms=transition.wait_timeout_ms,
                    children=(evaluation.explanation,),
                )
                state = PredicateState.EXPIRED
            else:
                explanation = evaluation.explanation
                state = evaluation.state
            statuses.append(TransitionStatus(
                transition_id=transition.id,
                priority=transition.priority,
                state=state,
                deadline_ms=deadline_ms,
                predicate=explanation,
            ))
        return tuple(statuses)

    def _take_transition(self, transition: Transition, now_ms: int) -> None:
        from_step = self._active_step
        if from_step is None:
            self._fault(now_ms, "Transition fired without an active Step", code="missing_active_step")
            return
        self._emit(
            RuntimeEventKind.TRANSITION_TAKEN,
            now_ms,
            f"Transition {transition.id} selected by priority {transition.priority}",
            transition_id=transition.id,
            details={
                "from_step_id": transition.from_step_id,
                "to_step_id": transition.to_step_id,
                "priority": transition.priority,
                "predicate": next(
                    (status.predicate for status in self._transition_statuses if status.transition_id == transition.id),
                    None,
                ),
                "observation_sequence": (
                    self._latest_observation.sample_sequence if self._latest_observation is not None else None
                ),
                "boot_epoch": self._boot_epoch,
                "source_timestamp_ms": (
                    self._latest_observation.source_timestamp_ms if self._latest_observation is not None else None
                ),
            },
        )
        self._enter_step(self._steps[transition.to_step_id], now_ms)

    def _complete_run(self, now_ms: int) -> None:
        self._state = RuntimeState.COMPLETED
        self._reason = "chart_complete"
        self._emit(RuntimeEventKind.RUN_COMPLETED, now_ms, "Terminal Step actions completed; chart run finished")

    def _fault(self, now_ms: int, message: str, *, code: str) -> None:
        if self._is_terminal():
            return
        self._state = RuntimeState.FAULTED
        self._reason = message
        self._emit(RuntimeEventKind.FAULT, now_ms, message, details={"code": code})
        if not self._stop_required_emitted:
            self._stop_required_emitted = True
            self._emit(
                RuntimeEventKind.CONTROLLED_STOP_REQUIRED,
                now_ms,
                "Runtime fault requires the adapter's existing controlled-stop path",
                details={"reason": message, "code": code},
            )

    def _check_callback_deadlines(self, now_ms: int) -> bool:
        """Callbacks arriving at/after a deadline cannot retroactively beat it."""
        if self._active_step is not None and self._step_deadline_ms is not None and now_ms >= self._step_deadline_ms:
            self._fault(now_ms, f"Step {self._active_step.id} timed out", code="step_timeout")
            return True
        if self._active_ticket is not None and self._action_deadline_ms is not None and now_ms >= self._action_deadline_ms:
            self._emit(
                RuntimeEventKind.ACTION_FAILED,
                now_ms,
                "Entry action timed out before correlated terminal completion",
                action_ticket=self._active_ticket,
                action_result=ActionResult.TIMED_OUT,
                details={"deadline_ms": self._action_deadline_ms},
            )
            self._fault(now_ms, "Entry action timed out", code="action_timeout")
            return True
        return False

    def _refresh_input_for_callback(self, now_ms: int) -> bool:
        """Do not advance an action while required DI evidence has expired."""
        if not self._requires_di:
            return False
        result = self._input_tracker.check(now_ms=now_ms)
        self._input_status = result.status
        self._input_reason = result.reason
        if result.status is ObservationStatus.UNAVAILABLE:
            self._fault(now_ms, result.reason, code="input_unavailable")
            return True
        return False

    def _ignore_response(self, now_ms: int, ticket: ActionTicket, reason: str) -> None:
        self._emit(
            RuntimeEventKind.LATE_RESPONSE_IGNORED,
            now_ms,
            reason,
            action_ticket=ticket if isinstance(ticket, ActionTicket) else None,
        )

    def _emit(
        self,
        kind: RuntimeEventKind,
        now_ms: int,
        message: str,
        *,
        transition_id: str | None = None,
        action_ticket: ActionTicket | None = None,
        action_result: ActionResult | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        self._event_sequence += 1
        self._journal.append(RuntimeEvent(
            sequence=self._event_sequence,
            kind=kind,
            at_ms=now_ms,
            message=message,
            run_id=self._run_id,
            step_id=self._active_step.id if self._active_step is not None else None,
            step_visit_id=self._step_visit_id,
            transition_id=transition_id,
            action_ticket=action_ticket,
            action_result=action_result,
            details=details or {},
        ))

    def _advance_clock(self, now_ms: int) -> None:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a nonnegative monotonic integer")
        if self._last_now_ms is not None and now_ms < self._last_now_ms:
            raise ValueError("now_ms must be monotonic")
        self._last_now_ms = now_ms

    def _current_action(self) -> object | None:
        if self._active_step is None or self._actions_done or self._action_index >= len(self._active_step.entry_actions):
            return None
        return self._active_step.entry_actions[self._action_index]

    @classmethod
    def _contains_motion(cls, node: object) -> bool:
        node_type = getattr(node, "type", None)
        if node_type in {
            "move_point", "move_z", "move_xy_counts", "move_z_counts", "move_xyz_counts"
        }:
            return True
        if node_type == "repeat":
            return any(cls._contains_motion(child) for child in getattr(node, "children", ()))
        return False

    def _is_terminal(self) -> bool:
        return self._state in (
            RuntimeState.COMPLETED,
            RuntimeState.STOPPED,
            RuntimeState.FAULTED,
        )
