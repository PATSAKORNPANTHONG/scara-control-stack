"""Pure, observation-driven evaluation for the SFC v2 guard language."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .contract import (
    Guard,
    GuardAlways,
    GuardEdge,
    GuardGroup,
    GuardLevel,
    GuardPayloadResult,
    GuardTimer,
)
from .inputs import DIObservation


class PredicateState(str, Enum):
    TRUE = "true"
    FALSE = "false"
    PENDING = "pending"
    UNAVAILABLE = "unavailable"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class PredicateExplanation:
    kind: str
    state: PredicateState
    message: str
    actual: bool | int | str | None = None
    expected: bool | int | str | None = None
    channel: int | None = None
    elapsed_ms: int | None = None
    required_ms: int | None = None
    children: tuple[PredicateExplanation, ...] = ()


@dataclass(frozen=True, slots=True)
class PredicateEvaluation:
    state: PredicateState
    explanation: PredicateExplanation


@dataclass(slots=True)
class _LevelHistory:
    started_at_source_ms: int | None = None
    last_source_ms: int | None = None


@dataclass(slots=True)
class _EdgeHistory:
    armed: bool = False
    candidate_started_at_source_ms: int | None = None
    candidate_last_source_ms: int | None = None
    qualified: bool = False


def guard_requires_di(guard: Guard) -> bool:
    """Whether any branch of a guard expression needs a coherent DI sample."""
    if isinstance(guard, (GuardLevel, GuardEdge)):
        return True
    if isinstance(guard, GuardGroup):
        return any(guard_requires_di(term) for term in guard.terms)
    return False


def chart_requires_di(guards: tuple[Guard, ...]) -> bool:
    return any(guard_requires_di(guard) for guard in guards)


def guard_requires_payload_result(guard: Guard) -> bool:
    """Whether a guard expression depends on a current payload classification."""
    if isinstance(guard, GuardPayloadResult):
        return True
    if isinstance(guard, GuardGroup):
        return any(guard_requires_payload_result(term) for term in guard.terms)
    return False


def chart_requires_payload_result(guards: tuple[Guard, ...]) -> bool:
    return any(guard_requires_payload_result(guard) for guard in guards)


def _source_elapsed(later_ms: int, earlier_ms: int) -> int:
    """UINT32 source timestamp delta; InputTracker bounds valid intervals."""
    return (later_ms - earlier_ms) & 0xFFFFFFFF


def _combine(op: str, states: tuple[PredicateState, ...]) -> PredicateState:
    if op == "and":
        if PredicateState.FALSE in states:
            return PredicateState.FALSE
        if all(state is PredicateState.TRUE for state in states):
            return PredicateState.TRUE
        if PredicateState.UNAVAILABLE in states:
            return PredicateState.UNAVAILABLE
        return PredicateState.PENDING
    if PredicateState.TRUE in states:
        return PredicateState.TRUE
    if all(state is PredicateState.FALSE for state in states):
        return PredicateState.FALSE
    if PredicateState.UNAVAILABLE in states:
        return PredicateState.UNAVAILABLE
    return PredicateState.PENDING


class GuardEvaluator:
    """Evaluate one transition after eligibility, retaining only volatile guard history.

    Level and edge stability advance only on distinct accepted acquisitions. Edge
    guards must first observe their release level after eligibility. A qualified
    edge is consumed when the complete group expression is still false or pending,
    so an early button press cannot be queued behind another condition.
    """

    def __init__(self, guard: Guard, *, stable_ms: int, eligible_at_ms: int):
        if type(stable_ms) is not int or stable_ms < 0:
            raise ValueError("stable_ms must be a nonnegative integer")
        if type(eligible_at_ms) is not int or eligible_at_ms < 0:
            raise ValueError("eligible_at_ms must be a nonnegative integer")
        self.guard = guard
        self.stable_ms = stable_ms
        self.eligible_at_ms = eligible_at_ms
        self._levels: dict[str, _LevelHistory] = {}
        self._edges: dict[str, _EdgeHistory] = {}
        self._last_now_ms: int | None = None

    def evaluate(
        self,
        *,
        now_ms: int,
        observation: DIObservation | None,
        observation_is_new: bool,
        payload_result: str | None = None,
    ) -> PredicateEvaluation:
        if type(now_ms) is not int or now_ms < 0:
            raise ValueError("now_ms must be a nonnegative monotonic integer")
        if self._last_now_ms is not None and now_ms < self._last_now_ms:
            raise ValueError("now_ms must be monotonic")
        self._last_now_ms = now_ms
        evaluation = self._evaluate(
            self.guard,
            path="g",
            now_ms=now_ms,
            observation=observation,
            observation_is_new=observation_is_new,
            payload_result=payload_result,
        )
        if evaluation.state is not PredicateState.TRUE:
            self._consume_unmatched_edges(self.guard, path="g")
        return evaluation

    def _consume_unmatched_edges(self, guard: Guard, *, path: str) -> None:
        if isinstance(guard, GuardEdge):
            history = self._edges.get(path)
            if history is not None and history.qualified:
                history.armed = False
                history.candidate_started_at_source_ms = None
                history.candidate_last_source_ms = None
                history.qualified = False
        elif isinstance(guard, GuardGroup):
            for index, term in enumerate(guard.terms):
                self._consume_unmatched_edges(term, path=f"{path}.{index}")

    def _evaluate(
        self,
        guard: Guard,
        *,
        path: str,
        now_ms: int,
        observation: DIObservation | None,
        observation_is_new: bool,
        payload_result: str | None,
    ) -> PredicateEvaluation:
        if isinstance(guard, GuardAlways):
            return PredicateEvaluation(
                PredicateState.TRUE,
                PredicateExplanation("always", PredicateState.TRUE, "Unconditional guard is satisfied"),
            )

        if isinstance(guard, GuardTimer):
            elapsed = max(0, now_ms - self.eligible_at_ms)
            # The timer's own duration is its stability interval; do not add the
            # transition's DI debounce a second time to a monotonic timer guard.
            required = guard.duration_ms
            state = PredicateState.TRUE if elapsed >= required else PredicateState.PENDING
            return PredicateEvaluation(
                state,
                PredicateExplanation(
                    "timer", state,
                    "Timer elapsed" if state is PredicateState.TRUE else "Waiting for monotonic timer",
                    actual=elapsed, expected=required, elapsed_ms=elapsed, required_ms=required,
                ),
            )

        if isinstance(guard, GuardPayloadResult):
            if type(payload_result) is not str or payload_result not in (
                "underload", "good", "oversize", "overload"
            ):
                state = PredicateState.UNAVAILABLE
                message = "Payload result unavailable"
            else:
                state = PredicateState.TRUE if payload_result == guard.result else PredicateState.FALSE
                message = (
                    "Payload result matches the expected class"
                    if state is PredicateState.TRUE else
                    "Payload result does not match the expected class"
                )
            return PredicateEvaluation(
                state,
                PredicateExplanation(
                    "payload_result", state, message,
                    actual=payload_result if type(payload_result) is str else None,
                    expected=guard.result,
                ),
            )

        if isinstance(guard, GuardLevel):
            return self._evaluate_level(
                guard, path=path, now_ms=now_ms, observation=observation,
                observation_is_new=observation_is_new,
            )

        if isinstance(guard, GuardEdge):
            return self._evaluate_edge(
                guard, path=path, observation=observation,
                observation_is_new=observation_is_new,
            )

        if isinstance(guard, GuardGroup):
            children = tuple(
                self._evaluate(
                    term,
                    path=f"{path}.{index}",
                    now_ms=now_ms,
                    observation=observation,
                    observation_is_new=observation_is_new,
                    payload_result=payload_result,
                )
                for index, term in enumerate(guard.terms)
            )
            state = _combine(guard.op, tuple(child.state for child in children))
            return PredicateEvaluation(
                state,
                PredicateExplanation(
                    guard.op,
                    state,
                    f"{guard.op.upper()} predicate {state.value}",
                    children=tuple(child.explanation for child in children),
                ),
            )

        raise ValueError(f"Unsupported guard type: {type(guard).__name__}")

    def _eligible_sample(self, observation: DIObservation | None) -> bool:
        if observation is None:
            return False
        # The observation age includes a conservative transport-delay bound,
        # making this a lower bound on local acquisition time, not raw IR90.
        source_capture_ms = observation.received_at_ms - observation.source_age_ms
        return source_capture_ms > self.eligible_at_ms

    def _evaluate_level(
        self,
        guard: GuardLevel,
        *,
        path: str,
        now_ms: int,
        observation: DIObservation | None,
        observation_is_new: bool,
    ) -> PredicateEvaluation:
        if observation is None:
            return PredicateEvaluation(
                PredicateState.UNAVAILABLE,
                PredicateExplanation(
                    "level", PredicateState.UNAVAILABLE, "DI observation unavailable",
                    expected=guard.expected, channel=guard.channel, required_ms=self.stable_ms,
                ),
            )
        actual = observation.level(guard.channel)
        history = self._levels.setdefault(path, _LevelHistory())
        if not self._eligible_sample(observation):
            state = PredicateState.PENDING
            return PredicateEvaluation(
                state,
                PredicateExplanation(
                    "level", state, "Waiting for a fresh post-eligibility acquisition",
                    actual=actual, expected=guard.expected, channel=guard.channel,
                    required_ms=self.stable_ms,
                ),
            )
        if observation_is_new:
            if actual != guard.expected:
                history.started_at_source_ms = None
                history.last_source_ms = None
            elif history.started_at_source_ms is None:
                history.started_at_source_ms = observation.source_timestamp_ms
                history.last_source_ms = observation.source_timestamp_ms
            else:
                history.last_source_ms = observation.source_timestamp_ms

        if actual != guard.expected:
            state = PredicateState.FALSE
            elapsed = None
            message = "DI level does not match the expected value"
        elif history.started_at_source_ms is None or history.last_source_ms is None:
            state = PredicateState.PENDING
            elapsed = 0
            message = "Waiting for a new matching DI acquisition"
        else:
            elapsed = _source_elapsed(history.last_source_ms, history.started_at_source_ms)
            state = PredicateState.TRUE if elapsed >= self.stable_ms else PredicateState.PENDING
            message = "DI level is stable" if state is PredicateState.TRUE else "DI level is matching; stability is accumulating"

        return PredicateEvaluation(
            state,
            PredicateExplanation(
                "level", state, message, actual=actual, expected=guard.expected,
                channel=guard.channel, elapsed_ms=elapsed, required_ms=self.stable_ms,
            ),
        )

    def _evaluate_edge(
        self,
        guard: GuardEdge,
        *,
        path: str,
        observation: DIObservation | None,
        observation_is_new: bool,
    ) -> PredicateEvaluation:
        if observation is None:
            return PredicateEvaluation(
                PredicateState.UNAVAILABLE,
                PredicateExplanation(
                    guard.kind, PredicateState.UNAVAILABLE, "DI observation unavailable",
                    expected=guard.kind, channel=guard.channel, required_ms=self.stable_ms,
                ),
            )
        actual = observation.level(guard.channel)
        history = self._edges.setdefault(path, _EdgeHistory())
        release_level = False if guard.kind == "rising" else True
        active_level = not release_level

        if not self._eligible_sample(observation):
            state = PredicateState.PENDING
            message = "Waiting for a fresh post-eligibility release level"
            elapsed = None
        elif observation_is_new and not history.armed:
            if actual == release_level:
                history.armed = True
                message = "Edge armed by a fresh release level"
            else:
                message = "Waiting for release before accepting this edge"
            state = PredicateState.PENDING
            elapsed = 0
        elif not history.armed:
            state = PredicateState.PENDING
            message = "Waiting for a fresh release level"
            elapsed = None
        elif history.qualified:
            state = PredicateState.TRUE
            message = "Fresh stable edge qualified for this transition"
            elapsed = self.stable_ms
        elif actual == release_level:
            history.candidate_started_at_source_ms = None
            history.candidate_last_source_ms = None
            state = PredicateState.PENDING
            message = "Edge is armed; waiting for the active level"
            elapsed = 0
        else:
            if observation_is_new:
                if history.candidate_started_at_source_ms is None:
                    history.candidate_started_at_source_ms = observation.source_timestamp_ms
                    history.candidate_last_source_ms = observation.source_timestamp_ms
                else:
                    history.candidate_last_source_ms = observation.source_timestamp_ms
            if history.candidate_started_at_source_ms is None or history.candidate_last_source_ms is None:
                elapsed = 0
                state = PredicateState.PENDING
                message = "Waiting for a fresh active-level acquisition"
            else:
                elapsed = _source_elapsed(
                    history.candidate_last_source_ms,
                    history.candidate_started_at_source_ms,
                )
                if elapsed >= self.stable_ms:
                    history.qualified = True
                    state = PredicateState.TRUE
                    message = "Fresh stable edge qualified for this transition"
                else:
                    state = PredicateState.PENDING
                    message = "Active level observed; edge stability is accumulating"

        return PredicateEvaluation(
            state,
            PredicateExplanation(
                guard.kind, state, message, actual=actual, expected=active_level,
                channel=guard.channel, elapsed_ms=elapsed, required_ms=self.stable_ms,
            ),
        )
