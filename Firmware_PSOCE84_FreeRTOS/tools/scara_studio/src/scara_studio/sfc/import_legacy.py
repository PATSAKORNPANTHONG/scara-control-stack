"""Explicit, bounded import from the ordered schema-v1 sequence format.

Import always creates a new chart model. The source mapping is copied and
validated before conversion; this module never edits or upgrades the legacy
document in place.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from ..domain import ProgramDocument, ProgramValidationError, validate_project
from ..models import (
    ProgramNode,
    TypedProgramDocument,
    WaitDINode,
    WaitTimeNode,
)
from .contract import (
    ExecutionOwner,
    GuardAlways,
    GuardLevel,
    SFCChart,
    Step,
    Transition,
    validate_chart,
)

_CHART_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MAX_STEPS = 256
_MAX_TRANSITIONS = 1024
_MAX_DOCUMENT_BYTES = 2_000_000
_MAX_INPUT_NODES = 100_000
_MAX_INPUT_DEPTH = 64
_MAX_STEP_TIMEOUT_MS = 600_000
_IMPORT_SCHEDULING_HEADROOM_MS = 1_000
_MAX_IMPORTED_ACTION_MS = _MAX_STEP_TIMEOUT_MS - _IMPORT_SCHEDULING_HEADROOM_MS


@dataclass(frozen=True, slots=True)
class SourceOccurrence:
    """One emitted action/DI-wait occurrence and its original source location."""

    source_block_id: str
    source_path: str
    sequence_iteration: int
    repeat_iterations: tuple[tuple[str, int], ...]
    step_id: str
    action_id: str | None
    transition_id: str
    source_type: str

    def __post_init__(self) -> None:
        if type(self.repeat_iterations) is not tuple:
            raise TypeError("SourceOccurrence.repeat_iterations must be immutable")
        if any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not int
            or item[1] < 1
            for item in self.repeat_iterations
        ):
            raise TypeError("repeat_iterations must contain (repeat_id, one-based iteration) tuples")
        if any(type(value) is not str for value in (
            self.source_block_id, self.source_path, self.step_id, self.transition_id, self.source_type
        )):
            raise TypeError("Source occurrence identities and paths must be strings")
        if self.action_id is not None and type(self.action_id) is not str:
            raise TypeError("SourceOccurrence.action_id must be a string or None")
        if type(self.sequence_iteration) is not int or self.sequence_iteration < 1:
            raise TypeError("sequence_iteration must be a positive one-based integer")


@dataclass(frozen=True, slots=True)
class LegacyImportReport:
    """Immutable summary of source-loop expansion and guard lowering."""

    source_document_id: str | None
    sequence_loop_count: int | None
    occurrence_count: int
    repeat_occurrence_count: int
    lowered_wait_di_count: int
    continuous: bool
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.warnings) is not tuple or any(type(item) is not str for item in self.warnings):
            raise TypeError("LegacyImportReport.warnings must be a tuple of strings")
        if self.source_document_id is not None and type(self.source_document_id) is not str:
            raise TypeError("source_document_id must be a string or None")
        if self.sequence_loop_count is not None and type(self.sequence_loop_count) is not int:
            raise TypeError("sequence_loop_count must be an integer or None")
        if any(type(value) is not int or value < 0 for value in (
            self.occurrence_count, self.repeat_occurrence_count, self.lowered_wait_di_count
        )):
            raise TypeError("LegacyImportReport counts must be nonnegative integers")
        if type(self.continuous) is not bool:
            raise TypeError("LegacyImportReport.continuous must be a boolean")


@dataclass(frozen=True, slots=True)
class LegacyImportResult:
    """An accepted immutable chart or a rejection with explanatory issues."""

    chart: SFCChart | None
    issues: tuple[str, ...]
    occurrences: tuple[SourceOccurrence, ...]
    report: LegacyImportReport

    def __post_init__(self) -> None:
        if type(self.issues) is not tuple or any(type(item) is not str for item in self.issues):
            raise TypeError("LegacyImportResult.issues must be a tuple of strings")
        if type(self.occurrences) is not tuple or any(
            type(item) is not SourceOccurrence for item in self.occurrences
        ):
            raise TypeError("LegacyImportResult.occurrences must be immutable SourceOccurrence values")
        if type(self.report) is not LegacyImportReport:
            raise TypeError("LegacyImportResult.report must be immutable")
        if self.chart is not None and (type(self.chart) is not SFCChart or self.issues):
            raise TypeError("An accepted import must contain an SFCChart and no issues")
        if self.chart is None and not self.issues:
            raise TypeError("A rejected import must include at least one issue")

    @property
    def accepted(self) -> bool:
        return self.chart is not None and not self.issues


@dataclass(frozen=True, slots=True)
class _LeafOccurrence:
    node: ProgramNode
    source_path: str
    sequence_iteration: int
    repeat_iterations: tuple[tuple[str, int], ...]


class _ImportLimitError(ValueError):
    pass


def _copy_json_value(
    value: Any,
    *,
    path: str,
    ancestors: set[int],
    budget: list[int],
    depth: int = 0,
) -> Any:
    """Copy JSON-like input into detached built-ins with finite depth/size."""

    budget[0] += 1
    if budget[0] > _MAX_INPUT_NODES:
        raise ValueError(f"Legacy document exceeds the {_MAX_INPUT_NODES}-value import limit")
    if depth > _MAX_INPUT_DEPTH:
        raise ValueError(f"Legacy document exceeds the {_MAX_INPUT_DEPTH}-level nesting limit at {path}")
    if value is None or type(value) in (str, bool, int, float):
        return value

    marker = id(value)
    if marker in ancestors:
        raise ValueError(f"Legacy document contains a cyclic collection at {path}")
    if isinstance(value, Mapping):
        ancestors.add(marker)
        try:
            copied: dict[str, Any] = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise ValueError(f"Legacy document has a non-string object key at {path}")
                copied[key] = _copy_json_value(
                    item,
                    path=f"{path}.{key}" if path else key,
                    ancestors=ancestors,
                    budget=budget,
                    depth=depth + 1,
                )
            return copied
        finally:
            ancestors.remove(marker)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        ancestors.add(marker)
        try:
            return [
                _copy_json_value(
                    item,
                    path=f"{path}[{index}]",
                    ancestors=ancestors,
                    budget=budget,
                    depth=depth + 1,
                )
                for index, item in enumerate(value)
            ]
        finally:
            ancestors.remove(marker)
    raise ValueError(f"Legacy document contains a non-JSON value at {path}")


def _source_mapping(
    document: Mapping[str, Any] | ProgramDocument | TypedProgramDocument,
) -> dict[str, Any]:
    if isinstance(document, ProgramDocument):
        raw: Any = document.data
    elif isinstance(document, TypedProgramDocument):
        raw = document.to_mapping()
    else:
        raw = document
    if not isinstance(raw, Mapping):
        raise ValueError("Legacy import requires a mapping, ProgramDocument, or TypedProgramDocument")
    copied = _copy_json_value(raw, path="", ancestors=set(), budget=[0])
    try:
        encoded = json.dumps(copied, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValueError(f"Legacy source is not finite UTF-8 JSON: {exc}") from exc
    if len(encoded) > _MAX_DOCUMENT_BYTES:
        raise ValueError(f"Legacy document exceeds the {_MAX_DOCUMENT_BYTES // 1_000_000} MB import limit")
    return copied


def _new_chart_id(document_id: str, reserved: set[str]) -> str:
    candidate = f"{document_id}_sfc"
    if len(candidate) > 64:
        digest = hashlib.sha256(document_id.encode("utf-8")).hexdigest()[:20]
        candidate = f"legacy_sfc_{digest}"
    if candidate not in reserved:
        return candidate
    base = candidate[:55]
    for suffix in range(1, 10_000):
        candidate = f"{base}_{suffix}"
        if candidate not in reserved:
            return candidate
    raise ValueError("Could not generate a unique SFC chart ID")


def _fresh_id(prefix: str, ordinal: int, reserved: set[str]) -> str:
    base = f"{prefix}{ordinal:03d}"
    candidate = base
    suffix = 1
    while candidate in reserved:
        candidate = f"{base}_{suffix}"
        suffix += 1
    reserved.add(candidate)
    return candidate


def _expand_nodes(
    nodes: tuple[ProgramNode, ...],
    *,
    base_path: str,
    sequence_iteration: int,
    repeat_iterations: tuple[tuple[str, int], ...],
    output: list[_LeafOccurrence],
    maximum: int,
) -> None:
    for index, node in enumerate(nodes):
        node_path = f"{base_path}[{index}]"
        if node.type == "repeat":
            for iteration in range(1, node.count + 1):
                _expand_nodes(
                    node.children,
                    base_path=f'{node_path}["children"]',
                    sequence_iteration=sequence_iteration,
                    repeat_iterations=repeat_iterations + ((node.id, iteration),),
                    output=output,
                    maximum=maximum,
                )
            continue
        if len(output) >= maximum:
            raise _ImportLimitError(
                f"Expanded sequence needs more than {maximum} executable occurrences; import was rejected without truncation"
            )
        output.append(_LeafOccurrence(node, node_path, sequence_iteration, repeat_iterations))


def _clone_action(node: ProgramNode, action_id: str) -> ProgramNode:
    """Copy one non-repeat v1 action while changing only its chart-local ID."""
    return replace(node, id=action_id)


def _step_timeout(node: ProgramNode) -> int:
    action_timeout = getattr(node, "timeout_ms", None)
    if type(action_timeout) is int and action_timeout > _MAX_IMPORTED_ACTION_MS:
        raise ValueError(
            "Action timeout exceeds 599000 ms: import requires 1000 ms of scheduling headroom within the SFC Step watchdog"
        )
    if isinstance(node, WaitTimeNode):
        # Runtime checks a Step deadline before finishing a delay at the same
        # monotonic instant. Reject the exact maximum instead of shortening it.
        if node.duration_ms > _MAX_IMPORTED_ACTION_MS:
            raise ValueError(
                "wait_time duration exceeds 599000 ms: import requires 1000 ms of scheduling headroom within the SFC Step watchdog"
            )
        # A 1 ms margin would fault ordinary sub-scan waits before the next
        # UI evaluation. Use the full chart budget; the original duration is
        # still the internal wait's completion threshold.
    return _MAX_STEP_TIMEOUT_MS


def _rejected(
    issue: str,
    *,
    source_document_id: str | None = None,
    sequence_loop_count: int | None = None,
    warnings: tuple[str, ...] = (),
) -> LegacyImportResult:
    return LegacyImportResult(
        chart=None,
        issues=(issue,),
        occurrences=(),
        report=LegacyImportReport(
            source_document_id=source_document_id,
            sequence_loop_count=sequence_loop_count,
            occurrence_count=0,
            repeat_occurrence_count=0,
            lowered_wait_di_count=0,
            continuous=sequence_loop_count == 0,
            warnings=warnings,
        ),
    )


def import_legacy(
    document: Mapping[str, Any] | ProgramDocument | TypedProgramDocument,
    *,
    chart_id: str | None = None,
    chart_name: str | None = None,
    execution_owner: ExecutionOwner = "studio_hosted",
    max_steps: int = _MAX_STEPS,
) -> LegacyImportResult:
    """Create a new schema-v2 chart from one validated schema-v1 document.

    Ordered actions and nested repeat counts are expanded into ordered Step
    visits. ``sequence_loop_count`` is preserved by finite pass expansion;
    zero is represented by a cyclic chart that repeats one template pass.
    Legacy ``wait_di`` nodes lower to a Level transition with the original
    channel, expected value, stability interval and timeout.
    """

    if type(max_steps) is not int or not 2 <= max_steps <= _MAX_STEPS:
        return _rejected(f"max_steps must be an integer from 2 through {_MAX_STEPS}")
    if execution_owner not in ("studio_hosted", "plc"):
        return _rejected("execution_owner must be 'studio_hosted' or 'plc'")

    source_id: str | None = None
    loop_count: int | None = None
    warnings: list[str] = []
    try:
        mapping = _source_mapping(document)
        source = validate_project(mapping)
        typed = source.typed
        source_id = typed.document_id
        loop_count = typed.sequence_loop_count
        if loop_count < 0 or loop_count > 1000:
            raise ValueError("sequence_loop_count must be from 0 through 1000")
        if chart_id is not None and (
            type(chart_id) is not str or not _CHART_ID.fullmatch(chart_id)
        ):
            raise ValueError("chart_id must match the SFC chart ID format and is never truncated")
        if chart_name is not None and (
            type(chart_name) is not str or not chart_name.strip() or len(chart_name) > 100
        ):
            raise ValueError("chart_name must be nonempty and at most 100 characters; it is never truncated")

        reserved = {source_id}
        reserved.update(point.id for point in typed.points)
        reserved.update(tool.id for tool in typed.tools)
        for node in typed.blocks:
            stack = [node]
            while stack:
                current = stack.pop()
                reserved.add(current.id)
                if current.type == "repeat":
                    stack.extend(current.children)

        output_step_count = max_steps - (1 if loop_count != 0 else 0)
        pass_count = 1 if loop_count == 0 else loop_count
        if pass_count == 0:
            raise ValueError("A finite sequence_loop_count must be at least 1")
        leaves: list[_LeafOccurrence] = []
        for sequence_iteration in range(1, pass_count + 1):
            _expand_nodes(
                typed.blocks,
                base_path='$["blocks"]',
                sequence_iteration=sequence_iteration,
                repeat_iterations=(),
                output=leaves,
                maximum=output_step_count,
            )

        if not leaves:
            raise ValueError("Legacy document has no executable block occurrences")
        warnings.append(
            "Imported Steps add a 600000 ms watchdog from Step entry. Action/delay limits above 599000 ms are rejected to reserve 1000 ms scheduling headroom. A stalled host can still fault; review deadlines before use."
        )
        if loop_count == 0:
            warnings.append(
                "sequence_loop_count=0 is represented by a loop-back Transition; the imported chart has no terminal Step."
            )
        if any(leaf.repeat_iterations for leaf in leaves):
            warnings.append(
                "Repeat blocks were expanded in source order; one-based repeat iteration identities are retained in occurrences."
            )
        lowered_wait_di_count = sum(isinstance(leaf.node, WaitDINode) for leaf in leaves)
        if lowered_wait_di_count:
            warnings.append(
                "Legacy wait_di blocks were lowered to typed Level guards using the original channel, expected value, stability, and timeout."
            )
            warnings.append(
                "DI policy changes: each imported Level guard requires new valid acquisition evidence captured after eligibility. An already-true cached level cannot immediately satisfy it; input loss faults the chart. Review sensor timing and timeout."
            )
            warnings.append(
                "Timeout boundary changes: SFC expires at now >= deadline even if stability becomes true on that evaluation; legacy PLC WAIT_DI can prefer completion when both timers finish on the same scan."
            )

        if chart_id is None:
            selected_chart_id = _new_chart_id(source_id, reserved)
        else:
            if chart_id in reserved:
                raise ValueError("chart_id collides with an ID in the source document")
            selected_chart_id = chart_id
        reserved.add(selected_chart_id)
        selected_name = typed.name if chart_name is None else chart_name

        steps: list[Step] = []
        transitions: list[Transition] = []
        occurrences: list[SourceOccurrence] = []
        step_ids = [_fresh_id("SfcStep", index + 1, reserved) for index in range(len(leaves))]
        terminal_id = None
        if loop_count != 0:
            terminal_id = _fresh_id("SfcComplete", 1, reserved)
        transition_ids = [_fresh_id("SfcTransition", index + 1, reserved) for index in range(len(leaves))]

        for index, leaf in enumerate(leaves):
            node = leaf.node
            step_id = step_ids[index]
            transition_id = transition_ids[index]
            if isinstance(node, WaitDINode):
                _step_timeout(node)
                action_id = None
                step_actions = ()
                step_timeout = _MAX_STEP_TIMEOUT_MS
                guard = GuardLevel(node.channel, node.expected)
                stable_ms = node.stable_ms
                wait_timeout_ms = node.timeout_ms
            else:
                action_id = _fresh_id("SfcAction", index + 1, reserved)
                step_actions = (_clone_action(node, action_id),)
                step_timeout = _step_timeout(node)
                guard = GuardAlways()
                stable_ms = 0
                # This guard is immediate once entry actions are complete.
                wait_timeout_ms = _MAX_STEP_TIMEOUT_MS

            if index + 1 < len(leaves):
                target_step_id = step_ids[index + 1]
            elif loop_count == 0:
                target_step_id = step_ids[0]
            else:
                assert terminal_id is not None
                target_step_id = terminal_id

            steps.append(
                Step(
                    id=step_id,
                    name=f"Imported {index + 1:03d} {node.type}",
                    entry_actions=step_actions,
                    step_timeout_ms=step_timeout,
                )
            )
            transitions.append(
                Transition(
                    id=transition_id,
                    from_step_id=step_id,
                    to_step_id=target_step_id,
                    guard=guard,
                    stable_ms=stable_ms,
                    wait_timeout_ms=wait_timeout_ms,
                    priority=0,
                )
            )
            occurrences.append(
                SourceOccurrence(
                    source_block_id=node.id,
                    source_path=leaf.source_path,
                    sequence_iteration=leaf.sequence_iteration,
                    repeat_iterations=leaf.repeat_iterations,
                    step_id=step_id,
                    action_id=action_id,
                    transition_id=transition_id,
                    source_type=node.type,
                )
            )

        if terminal_id is not None:
            steps.append(
                Step(
                    id=terminal_id,
                    name="Import complete",
                    entry_actions=(),
                    step_timeout_ms=_MAX_STEP_TIMEOUT_MS,
                )
            )
        if len(transitions) > _MAX_TRANSITIONS:
            raise _ImportLimitError(f"Import exceeds the SFC transition limit of {_MAX_TRANSITIONS}")

        points = tuple(typed.points)
        tools = tuple(typed.tools)
        chart = SFCChart(
            schema_version=2,
            program_kind="sfc",
            chart_id=selected_chart_id,
            name=selected_name,
            revision=typed.revision,
            execution_owner=execution_owner,
            initial_step_id=step_ids[0],
            points=points,
            tools=tools,
            steps=tuple(steps),
            transitions=tuple(transitions),
        )
        validate_chart(chart)
        return LegacyImportResult(
            chart=chart,
            issues=(),
            occurrences=tuple(occurrences),
            report=LegacyImportReport(
                source_document_id=source_id,
                sequence_loop_count=loop_count,
                occurrence_count=len(occurrences),
                repeat_occurrence_count=sum(bool(item.repeat_iterations) for item in occurrences),
                lowered_wait_di_count=lowered_wait_di_count,
                continuous=loop_count == 0,
                warnings=tuple(warnings),
            ),
        )
    except (ProgramValidationError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        return _rejected(
            str(exc),
            source_document_id=source_id,
            sequence_loop_count=loop_count,
            warnings=tuple(warnings),
        )

