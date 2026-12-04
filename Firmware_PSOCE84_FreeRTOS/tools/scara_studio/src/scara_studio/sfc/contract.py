"""Immutable schema-v2 chart contract and strict JSON boundary."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, fields
from functools import lru_cache
from importlib.resources import files
from typing import Any, Literal, TypeAlias, get_args

from jsonschema import Draft202012Validator, FormatChecker

from ..domain import validate_project
from ..models import (
    CartesianPoseMM,
    PayloadCapture,
    PayloadTagNode,
    PointProvenance,
    ProgramNode,
    ProgramPoint,
    MoveZCountsNode,
    VacuumTool,
    node_from_mapping,
    node_to_mapping,
)

ExecutionOwner: TypeAlias = Literal["studio_hosted", "plc"]
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ACTION_KEYS: dict[str, frozenset[str]] = {
    "move_point": frozenset(("id", "type", "point_id", "axes", "speed_rpm", "acceleration", "elbow", "timeout_ms")),
    "move_z": frozenset(("id", "type", "z_mm", "speed_rpm", "acceleration", "timeout_ms")),
    "move_xy_counts": frozenset(("id", "type", "point_id", "speed_rpm", "acceleration", "timeout_ms")),
    "move_z_counts": frozenset(("id", "type", "point_id", "speed_rpm", "acceleration", "timeout_ms")),
    "move_xyz_counts": frozenset(("id", "type", "point_id", "speed_rpm", "acceleration", "timeout_ms")),
    "vacuum": frozenset(("id", "type", "tool_id", "enabled", "timeout_ms")),
    "vacuum_cycle": frozenset(("id", "type", "action", "suction_ms")),
    "set_do": frozenset(("id", "type", "channel", "value", "timeout_ms")),
    "set_do_group": frozenset(("id", "type", "channels", "value", "timeout_ms")),
    "set_ao": frozenset(("id", "type", "channel", "value", "timeout_ms")),
    "payload_tag": frozenset(("id", "type", "phase", "mass_g", "mass_known", "timeout_ms")),
    "wait_time": frozenset(("id", "type", "duration_ms")),
    "wait_di": frozenset(("id", "type", "channel", "expected", "stable_ms", "timeout_ms")),
    "repeat": frozenset(("id", "type", "count", "children")),
}
_ACTION_OPTIONAL_KEYS: dict[str, frozenset[str]] = {
    "move_z_counts": frozenset(("payload_capture", "payload_estimate")),
    "set_do": frozenset(("marks_no_payload",)),
    "set_do_group": frozenset(("marks_no_payload",)),
}
_MAX_STEPS = 256
_MAX_TRANSITIONS = 1024
_MAX_ACTIONS = 256
_MAX_GUARD_NODES = 256
_MAX_GUARD_DEPTH = 16
_PROGRAM_NODE_TYPES = get_args(ProgramNode)
_SOURCE_MODEL_TYPES = frozenset((
    *_PROGRAM_NODE_TYPES, ProgramPoint, PointProvenance, CartesianPoseMM, PayloadCapture, VacuumTool
))


def _require_tuple(value: Any, path: str) -> tuple[Any, ...]:
    if type(value) is not tuple:
        raise TypeError(f"{path} must be a tuple; mutable collections are not allowed")
    return value


def _require_immutable_value(value: Any, path: str) -> None:
    if value is None or type(value) in (str, int, float, bool):
        return
    if type(value) is tuple:
        for index, item in enumerate(value):
            _require_immutable_value(item, f"{path}[{index}]")
        return
    if type(value) in _SOURCE_MODEL_TYPES or type(value) in _SFC_MODEL_TYPES:
        for item in fields(value):
            _require_immutable_value(getattr(value, item.name), f"{path}.{item.name}")
        return
    raise TypeError(f"{path} contains a mutable or unsupported value ({type(value).__name__})")


@dataclass(frozen=True, slots=True)
class GuardAlways:
    """Unconditional transition guard; action completion still gates departure."""

    kind: Literal["always"] = field(default="always", init=False)


@dataclass(frozen=True, slots=True)
class GuardLevel:
    channel: int
    expected: bool
    kind: Literal["level"] = field(default="level", init=False)

    def __post_init__(self) -> None:
        if type(self.channel) is not int or type(self.expected) is not bool:
            raise TypeError("GuardLevel requires an integer channel and boolean expected value")


@dataclass(frozen=True, slots=True)
class GuardEdge:
    kind: Literal["rising", "falling"]
    channel: int

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in ("rising", "falling") or type(self.channel) is not int:
            raise TypeError("GuardEdge requires kind 'rising' or 'falling' and an integer channel")


@dataclass(frozen=True, slots=True)
class GuardTimer:
    duration_ms: int
    kind: Literal["timer"] = field(default="timer", init=False)

    def __post_init__(self) -> None:
        if type(self.duration_ms) is not int:
            raise TypeError("GuardTimer duration_ms must be an integer")


@dataclass(frozen=True, slots=True)
class GuardPayloadResult:
    """Exact branch on the latest result from the step's payload estimate."""

    result: Literal["underload", "good", "oversize", "overload"]
    kind: Literal["payload_result"] = field(default="payload_result", init=False)

    def __post_init__(self) -> None:
        if type(self.result) is not str or self.result not in (
            "underload", "good", "oversize", "overload"
        ):
            raise TypeError(
                "GuardPayloadResult result must be 'underload', 'good', 'oversize' or 'overload'"
            )


@dataclass(frozen=True, slots=True)
class GuardGroup:
    op: Literal["and", "or"]
    terms: tuple[Guard, ...]

    def __post_init__(self) -> None:
        terms = _require_tuple(self.terms, "GuardGroup.terms")
        if type(self.op) is not str or self.op not in ("and", "or") or any(
            type(term) not in _GUARD_TYPES for term in terms
        ):
            raise TypeError("GuardGroup requires an 'and'/'or' operator and immutable Guard terms")


Guard: TypeAlias = GuardAlways | GuardLevel | GuardEdge | GuardTimer | GuardPayloadResult | GuardGroup
_GUARD_TYPES = (GuardAlways, GuardLevel, GuardEdge, GuardTimer, GuardPayloadResult, GuardGroup)


@dataclass(frozen=True, slots=True)
class Step:
    id: str
    name: str
    entry_actions: tuple[ProgramNode, ...]
    step_timeout_ms: int

    def __post_init__(self) -> None:
        actions = _require_tuple(self.entry_actions, "Step.entry_actions")
        if type(self.id) is not str or type(self.name) is not str or type(self.step_timeout_ms) is not int:
            raise TypeError("Step requires string identities/names and an integer timeout")
        if any(type(action) not in _PROGRAM_NODE_TYPES for action in actions):
            raise TypeError("Step.entry_actions must contain existing immutable program action models")
        for index, action in enumerate(actions):
            _require_immutable_value(action, f"Step.entry_actions[{index}]")


@dataclass(frozen=True, slots=True)
class Transition:
    id: str
    from_step_id: str
    to_step_id: str
    guard: Guard
    stable_ms: int
    wait_timeout_ms: int
    priority: int

    def __post_init__(self) -> None:
        if any(type(value) is not str for value in (self.id, self.from_step_id, self.to_step_id)):
            raise TypeError("Transition identities must be strings")
        if any(type(value) is not int for value in (self.stable_ms, self.wait_timeout_ms, self.priority)):
            raise TypeError("Transition timing and priority fields must be integers")
        if type(self.guard) not in _GUARD_TYPES:
            raise TypeError("Transition.guard must be an immutable Guard model")


@dataclass(frozen=True, slots=True)
class SFCChart:
    schema_version: Literal[2, 3]
    program_kind: Literal["sfc"]
    chart_id: str
    name: str
    revision: int
    execution_owner: ExecutionOwner
    initial_step_id: str
    points: tuple[ProgramPoint, ...]
    tools: tuple[VacuumTool, ...]
    steps: tuple[Step, ...]
    transitions: tuple[Transition, ...]

    def __post_init__(self) -> None:
        for field_name, values, expected in (
            ("points", self.points, ProgramPoint),
            ("tools", self.tools, VacuumTool),
            ("steps", self.steps, Step),
            ("transitions", self.transitions, Transition),
        ):
            items = _require_tuple(values, f"SFCChart.{field_name}")
            if any(type(item) is not expected for item in items):
                raise TypeError(f"SFCChart.{field_name} must contain immutable {expected.__name__} models")
            for index, item in enumerate(items):
                _require_immutable_value(item, f"SFCChart.{field_name}[{index}]")
        if (
            type(self.schema_version) is not int
            or type(self.program_kind) is not str
            or type(self.chart_id) is not str
            or type(self.name) is not str
            or type(self.revision) is not int
            or type(self.execution_owner) is not str
            or type(self.initial_step_id) is not str
        ):
            raise TypeError("SFCChart scalar fields must use immutable string and integer values")

    @classmethod
    def from_mapping(cls, value: Any) -> SFCChart:
        return _parse_chart(value)

    def to_mapping(self) -> dict[str, Any]:
        validate_chart(self)
        return _chart_mapping(self)


_SFC_MODEL_TYPES = (*_GUARD_TYPES, Step, Transition, SFCChart)


def _object(
    value: Any,
    keys: set[str] | frozenset[str],
    path: str,
    *,
    optional_keys: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a JSON object")
    actual = set(value)
    allowed = set(keys) | set(optional_keys)
    missing, extra = set(keys) - actual, actual - allowed
    if missing:
        raise ValueError(f"{path} is missing required field(s): {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{path} has unknown field(s): {', '.join(sorted(extra))}")
    return value


def _array(value: Any, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{path} must be a JSON array")
    if len(value) > maximum:
        raise ValueError(f"{path} exceeds the limit of {maximum} items")
    return value


def _text(value: Any, path: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{path} must be a nonempty string of at most {maximum} characters")
    return value


def _id(value: Any, path: str) -> str:
    text = _text(value, path, 64)
    if not _ID.fullmatch(text):
        raise ValueError(f"{path} must match the chart ID format")
    return text


def _integer(value: Any, path: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{path} must be an integer from {minimum} through {maximum}")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{path} must be a JSON boolean")
    return value


def _parse_guard(
    value: Any,
    path: str,
    *,
    schema_version: int,
    depth: int = 0,
    budget: list[int] | None = None,
) -> Guard:
    if budget is None:
        budget = [0]
    budget[0] += 1
    if budget[0] > _MAX_GUARD_NODES:
        raise ValueError(f"{path} exceeds the guard-node limit")
    if depth >= _MAX_GUARD_DEPTH:
        raise ValueError(f"{path} exceeds the guard-depth limit")
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a guard object")
    if "op" in value:
        _object(value, {"op", "terms"}, path)
        op = value["op"]
        if op not in ("and", "or"):
            raise ValueError(f"{path}.op must be 'and' or 'or'")
        terms = _array(value["terms"], f"{path}.terms", _MAX_GUARD_NODES)
        if len(terms) < 2:
            raise ValueError(f"{path}.terms must contain at least two guards")
        return GuardGroup(op, tuple(
            _parse_guard(
                term,
                f"{path}.terms[{index}]",
                schema_version=schema_version,
                depth=depth + 1,
                budget=budget,
            )
            for index, term in enumerate(terms)
        ))

    kind = value.get("kind")
    if kind == "always":
        _object(value, {"kind"}, path)
        return GuardAlways()
    if kind == "level":
        _object(value, {"kind", "channel", "expected"}, path)
        return GuardLevel(
            _integer(value["channel"], f"{path}.channel", 1, 16),
            _boolean(value["expected"], f"{path}.expected"),
        )
    if kind in ("rising", "falling"):
        _object(value, {"kind", "channel"}, path)
        return GuardEdge(kind, _integer(value["channel"], f"{path}.channel", 1, 16))
    if kind == "timer":
        _object(value, {"kind", "duration_ms"}, path)
        return GuardTimer(_integer(value["duration_ms"], f"{path}.duration_ms", 1, 600_000))
    if kind == "payload_result":
        _object(value, {"kind", "result"}, path)
        result = value["result"]
        if type(result) is not str or result not in (
            "underload", "good", "oversize", "overload"
        ):
            raise ValueError(
                f"{path}.result must be 'underload', 'good', 'oversize' or 'overload'"
            )
        if schema_version == 2 and result == "overload":
            # In v2, `overload` was a historical alias for `oversize`.
            result = "oversize"
        return GuardPayloadResult(result)
    raise ValueError(f"{path}.kind is unsupported")


def _guard_mapping(guard: Guard) -> dict[str, Any]:
    if isinstance(guard, GuardAlways):
        return {"kind": "always"}
    if isinstance(guard, GuardLevel):
        return {"kind": "level", "channel": guard.channel, "expected": guard.expected}
    if isinstance(guard, GuardEdge):
        return {"kind": guard.kind, "channel": guard.channel}
    if isinstance(guard, GuardTimer):
        return {"kind": "timer", "duration_ms": guard.duration_ms}
    if isinstance(guard, GuardPayloadResult):
        return {"kind": "payload_result", "result": guard.result}
    if isinstance(guard, GuardGroup):
        return {"op": guard.op, "terms": [_guard_mapping(term) for term in guard.terms]}
    raise ValueError(f"Unsupported guard model: {type(guard).__name__}")


def _parse_action(
    value: Any,
    path: str,
    *,
    repeat_depth: int = 0,
    budget: list[int] | None = None,
) -> ProgramNode:
    if budget is None:
        budget = [0]
    budget[0] += 1
    if budget[0] > _MAX_ACTIONS:
        raise ValueError(f"{path} exceeds the chart action limit of {_MAX_ACTIONS}")
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be a JSON action object")
    kind = value.get("type")
    keys = _ACTION_KEYS.get(kind) if isinstance(kind, str) else None
    if keys is None:
        raise ValueError(f"{path}.type is unsupported")
    _object(value, keys, path, optional_keys=_ACTION_OPTIONAL_KEYS.get(kind, frozenset()))
    if kind == "repeat":
        if repeat_depth >= 4:
            raise ValueError(f"{path} exceeds the maximum repeat nesting depth of 4")
        children = _array(value["children"], f"{path}.children", _MAX_ACTIONS)
        for index, child in enumerate(children):
            _parse_action(child, f"{path}.children[{index}]", repeat_depth=repeat_depth + 1, budget=budget)
    try:
        node = node_from_mapping(value)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path} is not a valid {kind} action: {exc}") from exc
    if kind == "payload_tag" and type(node) is not PayloadTagNode:
        raise ValueError(f"{path} did not parse as a payload_tag action")
    # node_from_mapping is deliberately shared with v1; this comparison catches any
    # future model field that is not yet part of the closed SFC action contract.
    if set(node_to_mapping(node)) != set(value):
        raise ValueError(f"{path} does not match the current action model")
    return node


def _iter_actions(actions: tuple[ProgramNode, ...]):
    for action in actions:
        yield action
        if action.type == "repeat":
            yield from _iter_actions(action.children)


def _step_mapping(step: Step) -> dict[str, Any]:
    return {
        "id": step.id,
        "name": step.name,
        "entry_actions": [node_to_mapping(node) for node in step.entry_actions],
        "step_timeout_ms": step.step_timeout_ms,
    }


def _transition_mapping(transition: Transition) -> dict[str, Any]:
    return {
        "id": transition.id,
        "from": transition.from_step_id,
        "to": transition.to_step_id,
        "guard": _guard_mapping(transition.guard),
        "stable_ms": transition.stable_ms,
        "wait_timeout_ms": transition.wait_timeout_ms,
        "priority": transition.priority,
    }


def _chart_mapping(chart: SFCChart) -> dict[str, Any]:
    return {
        "schema_version": chart.schema_version,
        "program_kind": chart.program_kind,
        "chart_id": chart.chart_id,
        "name": chart.name,
        "revision": chart.revision,
        "execution_owner": chart.execution_owner,
        "initial_step_id": chart.initial_step_id,
        "points": [point.to_mapping() for point in chart.points],
        "tools": [tool.to_mapping() for tool in chart.tools],
        "steps": [_step_mapping(step) for step in chart.steps],
        "transitions": [_transition_mapping(transition) for transition in chart.transitions],
    }


def _parse_step(value: Any, index: int, action_budget: list[int]) -> Step:
    path = f"steps[{index}]"
    _object(value, {"id", "name", "entry_actions", "step_timeout_ms"}, path)
    actions_raw = _array(value["entry_actions"], f"{path}.entry_actions", _MAX_ACTIONS)
    actions = tuple(
        _parse_action(action, f"{path}.entry_actions[{i}]", budget=action_budget)
        for i, action in enumerate(actions_raw)
    )
    return Step(
        _id(value["id"], f"{path}.id"),
        _text(value["name"], f"{path}.name", 80),
        actions,
        _integer(value["step_timeout_ms"], f"{path}.step_timeout_ms", 1, 600_000),
    )


def _parse_transition(
    value: Any, index: int, guard_budget: list[int], *, schema_version: int
) -> Transition:
    path = f"transitions[{index}]"
    _object(value, {"id", "from", "to", "guard", "stable_ms", "wait_timeout_ms", "priority"}, path)
    stable_ms = _integer(value["stable_ms"], f"{path}.stable_ms", 0, 5000)
    timeout_ms = _integer(value["wait_timeout_ms"], f"{path}.wait_timeout_ms", 1, 600_000)
    if stable_ms > timeout_ms:
        raise ValueError(f"{path}.stable_ms cannot exceed wait_timeout_ms")
    return Transition(
        _id(value["id"], f"{path}.id"),
        _id(value["from"], f"{path}.from"),
        _id(value["to"], f"{path}.to"),
        _parse_guard(
            value["guard"],
            f"{path}.guard",
            schema_version=schema_version,
            budget=guard_budget,
        ),
        stable_ms,
        timeout_ms,
        _integer(value["priority"], f"{path}.priority", 0, 65_535),
    )


def _guard_is_unconditional(guard: Guard) -> bool:
    if isinstance(guard, GuardAlways):
        return True
    if isinstance(guard, GuardGroup):
        if guard.op == "and":
            return all(_guard_is_unconditional(term) for term in guard.terms)
        return any(_guard_is_unconditional(term) for term in guard.terms)
    return False


def _guard_has_di_predicate(guard: Guard) -> bool:
    if isinstance(guard, (GuardLevel, GuardEdge)):
        return True
    if isinstance(guard, GuardGroup):
        return any(_guard_has_di_predicate(term) for term in guard.terms)
    return False


def _guard_has_payload_result(guard: Guard) -> bool:
    if isinstance(guard, GuardPayloadResult):
        return True
    if isinstance(guard, GuardGroup):
        return any(_guard_has_payload_result(term) for term in guard.terms)
    return False


def _validate_payload_result_transitions(chart: SFCChart) -> None:
    """Keep payload-result branching tied to one completed hosted estimate."""
    if chart.execution_owner == "plc" and any(
        _guard_has_payload_result(transition.guard) for transition in chart.transitions
    ):
        raise ValueError("Payload-result transitions require Studio-hosted SFC execution")

    transitions_by_source: dict[str, list[Transition]] = {}
    for transition in chart.transitions:
        if _guard_has_payload_result(transition.guard):
            if not isinstance(transition.guard, GuardPayloadResult):
                raise ValueError("Payload-result predicates must be direct transition guards, not grouped")
            transitions_by_source.setdefault(transition.from_step_id, []).append(transition)

    if not transitions_by_source:
        return
    step_by_id = {step.id: step for step in chart.steps}
    for source_step_id, payload_transitions in transitions_by_source.items():
        outgoing = [t for t in chart.transitions if t.from_step_id == source_step_id]
        if any(not isinstance(t.guard, GuardPayloadResult) for t in outgoing):
            raise ValueError(
                f"Every outgoing transition from payload-result Step {source_step_id!r} must be a payload_result branch"
            )
        results = [t.guard.result for t in payload_transitions]
        if chart.schema_version == 2 and "overload" in results:
            raise ValueError("Schema-v2 payload-result guards use overload as the oversize alias")
        if len(results) != len(set(results)):
            raise ValueError(f"Payload-result branches from Step {source_step_id!r} must have unique results")

        actions = step_by_id[source_step_id].entry_actions
        estimates = [
            action for action in _iter_actions(actions)
            if isinstance(action, MoveZCountsNode) and action.payload_estimate is True
        ]
        if len(estimates) != 1:
            raise ValueError(
                f"Payload-result Step {source_step_id!r} requires exactly one move_z_counts action with payload_estimate=true"
            )
        if not actions or actions[-1] is not estimates[0]:
            raise ValueError(
                f"Payload-result Step {source_step_id!r} requires its estimated Move Z action to be last in its entry actions"
            )


def _has_unconditional_zero_work_cycle(steps: tuple[Step, ...], transitions: tuple[Transition, ...]) -> bool:
    step_by_id = {step.id: step for step in steps}
    edges: dict[str, list[str]] = {step.id: [] for step in steps}
    for transition in transitions:
        if (
            _guard_is_unconditional(transition.guard)
            and not step_by_id[transition.from_step_id].entry_actions
            and not step_by_id[transition.to_step_id].entry_actions
        ):
            edges[transition.from_step_id].append(transition.to_step_id)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(step_id: str) -> bool:
        if step_id in visiting:
            return True
        if step_id in visited:
            return False
        visiting.add(step_id)
        if any(visit(target) for target in edges[step_id]):
            return True
        visiting.remove(step_id)
        visited.add(step_id)
        return False

    return any(visit(step.id) for step in steps)


def _validate_action_context(chart: SFCChart) -> None:
    action_nodes = [action for step in chart.steps for action in _iter_actions(step.entry_actions)]
    if len(action_nodes) > _MAX_ACTIONS:
        raise ValueError(f"Chart exceeds the limit of {_MAX_ACTIONS} actions")
    if chart.execution_owner == "plc" and any(
        action.type in {"set_do", "set_do_group"}
        and action.marks_no_payload is True
        for action in action_nodes
    ):
        raise ValueError(
            "Logical payload release markers require Studio-hosted SFC execution"
        )
    tool_channels = {tool.id: tool.do_channel for tool in chart.tools}
    for action in action_nodes:
        if action.type == "wait_di":
            raise ValueError("DI waits belong in typed transitions, not Step entry actions")
        if action.type == "vacuum" and tool_channels.get(action.tool_id, 0) > 4:
            raise ValueError(f"Action {action.id!r} uses a vacuum tool outside physical DO1..DO4")
        if action.type == "set_do" and action.channel > 4:
            raise ValueError(f"Action {action.id!r} must target physical DO1..DO4")
        if action.type == "set_do_group" and any(channel > 4 for channel in action.channels):
            raise ValueError(f"Action {action.id!r} must target only physical DO1..DO4")


@lru_cache(maxsize=1)
def _sfc_schema() -> dict[str, Any]:
    return json.loads(files("scara_studio.data").joinpath("sfc.schema.json").read_text(encoding="utf-8"))


def _validate_sfc_schema(value: dict[str, Any]) -> None:
    validator = Draft202012Validator(_sfc_schema(), format_checker=FormatChecker())
    issues = sorted(validator.iter_errors(value), key=lambda issue: tuple(str(part) for part in issue.absolute_path))
    if issues:
        issue = issues[0]
        path = ".".join(str(part) for part in issue.absolute_path)
        raise ValueError(f"SFC schema validation failed{f' at {path}' if path else ''}: {issue.message}")


def _validate_mapping_semantics(chart: SFCChart, point_mappings: list[dict[str, Any]], tool_mappings: list[dict[str, Any]]) -> None:
    if chart.schema_version not in (2, 3) or chart.program_kind != "sfc":
        raise ValueError("SFC documents require schema_version 2 or 3 and program_kind 'sfc'")
    if chart.execution_owner not in ("studio_hosted", "plc"):
        raise ValueError("execution_owner must be 'studio_hosted' or 'plc'")
    if not chart.steps:
        raise ValueError("Chart must contain at least one Step")
    step_ids = {step.id for step in chart.steps}
    if chart.initial_step_id not in step_ids:
        raise ValueError("initial_step_id must identify exactly one Step")
    if len(step_ids) != len(chart.steps):
        raise ValueError("Step IDs must be unique")

    ids = [chart.chart_id, *(point.id for point in chart.points), *(tool.id for tool in chart.tools)]
    ids.extend(step.id for step in chart.steps)
    ids.extend(transition.id for transition in chart.transitions)
    ids.extend(action.id for step in chart.steps for action in _iter_actions(step.entry_actions))
    if len(ids) != len(set(ids)):
        raise ValueError("Chart, point, tool, Step, Transition and action IDs must be globally unique")
    for transition in chart.transitions:
        if transition.from_step_id not in step_ids or transition.to_step_id not in step_ids:
            raise ValueError(f"Transition {transition.id!r} references an unknown Step")
    _validate_payload_result_transitions(chart)
    priorities: dict[str, set[int]] = {}
    for transition in chart.transitions:
        seen = priorities.setdefault(transition.from_step_id, set())
        if transition.priority in seen:
            raise ValueError(f"Priorities from Step {transition.from_step_id!r} must be unique")
        seen.add(transition.priority)
        if transition.stable_ms and not _guard_has_di_predicate(transition.guard):
            raise ValueError(f"Transition {transition.id!r} sets stable_ms without a DI predicate")
    if any(tool.do_channel > 4 for tool in chart.tools):
        raise ValueError("SFC vacuum tools must bind to physical DO1..DO4")
    _validate_action_context(chart)
    if _has_unconditional_zero_work_cycle(chart.steps, chart.transitions):
        raise ValueError("Chart contains an unconditional cycle with no Step actions")

    # Use the existing v1 validator for point, tool and action semantics. This keeps
    # count ranges/units, references and established action limits identical to v1.
    actions = [node_to_mapping(action) for step in chart.steps for action in step.entry_actions]
    if not actions:
        sentinel_id = "SfcValidationSentinel"
        while sentinel_id in ids:
            sentinel_id += "X"
        actions = [{"id": sentinel_id, "type": "wait_time", "duration_ms": 1}]
    validate_project({
        "schema_version": 1,
        "document_id": chart.chart_id,
        "name": chart.name,
        "revision": chart.revision,
        "simulation_only": True,
        "machine_binding": None,
        "points": point_mappings,
        "tools": tool_mappings,
        "blocks": actions,
    })


def _parse_chart(value: Any) -> SFCChart:
    root = _object(value, {
        "schema_version", "program_kind", "chart_id", "name", "revision", "execution_owner",
        "initial_step_id", "points", "tools", "steps", "transitions",
    }, "chart")
    _validate_sfc_schema(root)
    schema_version = _integer(root["schema_version"], "schema_version", 2, 3)
    if root["program_kind"] != "sfc":
        raise ValueError("program_kind must be 'sfc'")
    chart_id = _id(root["chart_id"], "chart_id")
    name = _text(root["name"], "name", 100)
    revision = _integer(root["revision"], "revision", 1, 0xFFFFFFFF)
    owner = root["execution_owner"]
    if owner not in ("studio_hosted", "plc"):
        raise ValueError("execution_owner must be 'studio_hosted' or 'plc'")
    initial_step_id = _id(root["initial_step_id"], "initial_step_id")
    point_mappings = _array(root["points"], "points", 512)
    tool_mappings = _array(root["tools"], "tools", 16)
    step_mappings = _array(root["steps"], "steps", _MAX_STEPS)
    transition_mappings = _array(root["transitions"], "transitions", _MAX_TRANSITIONS)
    action_budget = [0]
    steps = tuple(_parse_step(step, i, action_budget) for i, step in enumerate(step_mappings))
    guard_budget = [0]
    transitions = tuple(
        _parse_transition(
            transition, i, guard_budget, schema_version=schema_version
        )
        for i, transition in enumerate(transition_mappings)
    )

    points: tuple[ProgramPoint, ...]
    tools: tuple[VacuumTool, ...]
    try:
        points = tuple(ProgramPoint.from_mapping(point) for point in point_mappings)
        tools = tuple(VacuumTool.from_mapping(tool) for tool in tool_mappings)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid chart point or tool: {exc}") from exc

    chart = SFCChart(
        schema_version=schema_version,
        program_kind="sfc",
        chart_id=chart_id,
        name=name,
        revision=revision,
        execution_owner=owner,
        initial_step_id=initial_step_id,
        points=points,
        tools=tools,
        steps=steps,
        transitions=transitions,
    )
    _validate_mapping_semantics(chart, point_mappings, tool_mappings)
    return chart


def validate_chart(chart: SFCChart) -> None:
    """Raise ValueError unless a chart model is fully valid for the v2 contract."""
    if not isinstance(chart, SFCChart):
        raise ValueError("chart must be an SFCChart")
    try:
        _parse_chart(_chart_mapping(chart))
    except (AttributeError, KeyError, RecursionError, TypeError, OverflowError) as exc:
        raise ValueError(f"Invalid SFC chart model: {exc}") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(token: str) -> None:
    raise ValueError(f"Non-finite JSON number is forbidden: {token}")


def loads_chart(raw: str | bytes) -> SFCChart:
    """Parse a UTF-8 JSON chart, rejecting duplicate keys and non-finite numbers."""
    if isinstance(raw, bytes):
        if len(raw) > 2_000_000:
            raise ValueError("Chart JSON exceeds the 2 MB limit")
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Chart JSON must be UTF-8: {exc}") from exc
    elif not isinstance(raw, str):
        raise ValueError("Chart JSON must be text or UTF-8 bytes")
    try:
        raw_size = len(raw.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"Chart JSON contains invalid Unicode text: {exc}") from exc
    if raw_size > 2_000_000:
        raise ValueError("Chart JSON exceeds the 2 MB limit")
    try:
        mapping = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ValueError(f"Could not parse chart JSON: {exc}") from exc
    return SFCChart.from_mapping(mapping)


def dumps_chart(chart: SFCChart, *, indent: int | None = 2) -> str:
    """Serialize only a validated chart model to standard finite JSON."""
    validate_chart(chart)
    return json.dumps(_chart_mapping(chart), ensure_ascii=False, allow_nan=False, indent=indent)
