"""Structured, bounded-runtime event and snapshot types for SFC execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Mapping

from .inputs import ObservationStatus
from .predicates import PredicateExplanation, PredicateState


class RuntimeState(str, Enum):
    IDLE = "idle"
    WAITING_INPUT = "waiting_input"
    READY = "ready"
    ACTION_PENDING = "action_pending"
    ACTION_ACCEPTED = "action_accepted"
    WAITING_TRANSITION = "waiting_transition"
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAULTED = "faulted"


class ActionPhase(str, Enum):
    DISPATCHED = "dispatched"
    ACCEPTED = "accepted"
    INTERNAL_DELAY = "internal_delay"


class ActionResult(str, Enum):
    """Correlated adapter response; ACK is not motion completion."""

    WRITE_ACK = "write_ack"
    MOTION_DONE = "motion_done"
    ACTION_DONE = "action_done"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ABORTED = "aborted"
    UNRESOLVED = "unresolved"


class RuntimeEventKind(str, Enum):
    RUN_STARTED = "run_started"
    STEP_ENTERED = "step_entered"
    ACTION_DISPATCHED = "action_dispatched"
    ACTION_ACCEPTED = "action_accepted"
    ACTION_ACKNOWLEDGED = "action_acknowledged"
    ACTION_DONE_AWAITING_IDLE = "action_done_awaiting_idle"
    ACTION_COMPLETED = "action_completed"
    ACTION_FAILED = "action_failed"
    ACTION_DELAY_STARTED = "action_delay_started"
    TRANSITION_ELIGIBLE = "transition_eligible"
    TRANSITION_TAKEN = "transition_taken"
    RUN_COMPLETED = "run_completed"
    STOP = "stop"
    FAULT = "fault"
    CONTROLLED_STOP_REQUIRED = "controlled_stop_required"
    LATE_RESPONSE_IGNORED = "late_response_ignored"


@dataclass(frozen=True, slots=True)
class ActionTicket:
    run_id: str
    step_visit_id: int
    action_id: str
    dispatch_id: str


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    sequence: int
    kind: RuntimeEventKind
    at_ms: int
    message: str
    run_id: str | None = None
    step_id: str | None = None
    step_visit_id: int | None = None
    transition_id: str | None = None
    action_ticket: ActionTicket | None = None
    action_result: ActionResult | None = None
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))


@dataclass(frozen=True, slots=True)
class TransitionStatus:
    transition_id: str
    priority: int
    state: PredicateState
    deadline_ms: int
    predicate: PredicateExplanation


@dataclass(frozen=True, slots=True)
class RuntimeSnapshot:
    state: RuntimeState
    run_id: str | None
    session_id: str | None
    boot_epoch: str | None
    active_step_id: str | None
    step_visit_id: int | None
    active_action_id: str | None
    active_action_ticket: ActionTicket | None
    action_phase: ActionPhase | None
    actions_done: bool
    eligible_transition_ids: tuple[str, ...]
    transitions: tuple[TransitionStatus, ...]
    step_deadline_ms: int | None
    limiting_deadline_ms: int | None
    input_status: ObservationStatus | None
    input_reason: str | None
    reason: str | None
    events: tuple[RuntimeEvent, ...]
    evaluated_at_ms: int | None = None
    input_age_ms: int | None = None
    input_valid: bool | None = None
    input_sample_sequence: int | None = None
