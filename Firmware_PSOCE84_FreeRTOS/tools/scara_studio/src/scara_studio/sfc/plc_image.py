"""Bounded PLC graph image on the existing OPC UA transport.

Compilation is pure. It neither uploads nor grants a runtime capability.
Count speed planning remains a dispatch-time operation on fresh feedback.
"""

from __future__ import annotations

import hashlib
import json
import struct
import zlib
from dataclasses import dataclass

from ..models import MoveXYCountsNode, MoveZCountsNode, SetDONode, SetDOGroupNode, WaitTimeNode
from ..settings import DEFAULT_DAMAGED_DO_CHANNELS
from .contract import (
    Guard, GuardAlways, GuardLevel, GuardEdge, GuardPayloadResult, GuardTimer, GuardGroup,
    SFCChart, validate_chart,
)
from .predicates import guard_requires_payload_result

MAGIC = 0x5346
IMAGE_VERSION = 1
HEADER_WORDS = 32
STEP_WORDS = TRANSITION_WORDS = GUARD_WORDS = 12
ACTION_WORDS = 16
MAX_STEPS = 32
MAX_TRANSITIONS = 64
MAX_ACTIONS = MAX_GUARDS = 128
MAX_GUARD_DEPTH = 32
MAX_IMAGE_WORDS = (HEADER_WORDS + MAX_STEPS * STEP_WORDS +
                   MAX_TRANSITIONS * TRANSITION_WORDS +
                   MAX_ACTIONS * ACTION_WORDS + MAX_GUARDS * GUARD_WORDS)
OP_MOVE_COUNTS, OP_SET_DO, OP_WAIT = 1, 2, 3
G_ALWAYS, G_LEVEL, G_RISING, G_FALLING, G_TIMER, G_AND, G_OR = range(1, 8)


class PlcImageError(ValueError):
    """Chart/image is outside the explicit PLC execution contract."""


def _u32(value: int) -> tuple[int, int]:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise PlcImageError("Expected UINT32")
    return value >> 16, value & 0xFFFF


def _dint(value: int) -> tuple[int, int]:
    if type(value) is not int or not -(2**31) <= value < 2**31:
        raise PlcImageError("Count target must be signed DINT")
    return _u32(value & 0xFFFFFFFF)


def _read_u32(words, offset: int) -> int:
    return (words[offset] << 16) | words[offset + 1]


def _word_tuple(words) -> tuple[int, ...]:
    if type(words) not in (list, tuple) or not HEADER_WORDS <= len(words) <= MAX_IMAGE_WORDS:
        raise PlcImageError("PLC image length is outside its bounded WORD capacity")
    if any(type(word) is not int or not 0 <= word <= 0xFFFF for word in words):
        raise PlcImageError("PLC image must contain WORD integers, not bools or coercions")
    return tuple(words)


def image_crc32(words) -> int:
    values = list(_word_tuple(words))
    values[6:8] = [0, 0]
    return zlib.crc32(struct.pack(f">{len(values)}H", *values)) & 0xFFFFFFFF


@dataclass(frozen=True, slots=True)
class PlcImageInfo:
    revision: int
    source_sha256: str
    image_crc32: int
    initial_step: int
    step_count: int
    transition_count: int
    action_count: int
    guard_count: int
    transition_offset: int
    action_offset: int
    guard_offset: int


@dataclass(frozen=True, slots=True)
class CompiledPlcChart:
    words: tuple[int, ...]
    step_ids: tuple[str, ...]
    transition_ids: tuple[str, ...]
    action_ids: tuple[str, ...]

    def __post_init__(self):
        if type(self.words) is not tuple:
            raise TypeError("Compiled image must be immutable")
        info = validate_plc_image(self.words)
        for ids, count in ((self.step_ids, info.step_count),
                           (self.transition_ids, info.transition_count),
                           (self.action_ids, info.action_count)):
            if type(ids) is not tuple or len(ids) != count or any(type(x) is not str or not x for x in ids):
                raise PlcImageError("Image/source identity mapping is incomplete")
        all_ids = (*self.step_ids, *self.transition_ids, *self.action_ids)
        if len(set(all_ids)) != len(all_ids):
            raise PlcImageError("Image/source identity mappings must be unique")

    @property
    def info(self) -> PlcImageInfo:
        return validate_plc_image(self.words)


def compile_plc_chart(
    chart: SFCChart, *, damaged_do_channels=DEFAULT_DAMAGED_DO_CHANNELS,
) -> CompiledPlcChart:
    if isinstance(chart, SFCChart) and chart.execution_owner == "plc" and any(
        guard_requires_payload_result(transition.guard) for transition in chart.transitions
    ):
        raise PlcImageError("PLC backend does not support payload-result transitions")
    validate_chart(chart)
    if chart.execution_owner != "plc":
        raise PlcImageError("PLC compilation requires explicit execution_owner='plc'")
    if len(chart.steps) > MAX_STEPS or len(chart.transitions) > MAX_TRANSITIONS:
        raise PlcImageError("PLC chart capacity is 32 Steps and 64 Transitions; no truncation")
    if type(damaged_do_channels) not in (tuple, frozenset, set, list):
        raise PlcImageError("Damaged output annotations must be an explicit collection")
    if any(type(x) is not int or not 1 <= x <= 16 for x in damaged_do_channels):
        raise PlcImageError("Damaged output annotation outside DO1..DO16")
    damaged = frozenset(damaged_do_channels)
    points = {point.id: point for point in chart.points}
    step_index = {step.id: index for index, step in enumerate(chart.steps)}
    step_rows, transition_rows, action_rows, guard_rows = [], [], [], []
    transition_ids, action_ids = [], []

    def emit_guard(guard: Guard) -> int:
        if isinstance(guard, GuardGroup):
            def balanced(terms) -> int:
                if len(terms) == 1:
                    return emit_guard(terms[0])
                mid = len(terms) // 2
                left, right = balanced(terms[:mid]), balanced(terms[mid:])
                return append_guard([G_AND if guard.op == "and" else G_OR, left, right, 0, 0, 0])
            return balanced(guard.terms)
        if isinstance(guard, GuardAlways):
            row = [G_ALWAYS, 0, 0, 0, 0, 0]
        elif isinstance(guard, GuardLevel):
            row = [G_LEVEL, guard.channel - 1, int(guard.expected), 0, 0, 0]
        elif isinstance(guard, GuardEdge):
            row = [G_RISING if guard.kind == "rising" else G_FALLING, guard.channel - 1, 0, 0, 0, 0]
        elif isinstance(guard, GuardTimer):
            row = [G_TIMER, 0, 0, 0, *_u32(guard.duration_ms)]
        elif isinstance(guard, GuardPayloadResult):
            raise PlcImageError("PLC backend does not support payload-result transitions")
        else:
            raise PlcImageError("Unsupported PLC guard")
        return append_guard(row)

    def append_guard(row) -> int:
        if len(guard_rows) >= MAX_GUARDS:
            raise PlcImageError("PLC guard image exceeds 128 nodes after binary lowering")
        index = len(guard_rows)
        guard_rows.append([*row, *([0] * (GUARD_WORDS - len(row)))])
        return index

    for step_number, step in enumerate(chart.steps):
        first_action = len(action_rows)
        for action in step.entry_actions:
            if len(action_rows) >= MAX_ACTIONS:
                raise PlcImageError("PLC action capacity is 128; no loop expansion/truncation")
            row = [0] * ACTION_WORDS
            if isinstance(action, MoveZCountsNode):
                if action.payload_capture is not None:
                    raise PlcImageError(
                        f"Action {action.id}: PLC backend does not support payload_capture"
                    )
                if action.payload_estimate is True:
                    raise PlcImageError(
                        f"Action {action.id}: PLC backend does not support payload_estimate"
                    )
            if isinstance(action, (MoveXYCountsNode, MoveZCountsNode)):
                point = points[action.point_id]
                if point.encoder_counts is None:
                    raise PlcImageError(f"Action {action.id}: encoder-count point required")
                mask = 3 if isinstance(action, MoveXYCountsNode) else 4
                row[0:2] = [OP_MOVE_COUNTS, mask]
                for axis in range(3):
                    target = point.encoder_counts[axis] if mask & (1 << axis) else 0
                    row[2 + axis * 2:4 + axis * 2] = _dint(target)
                # Plan per-axis RPM from fresh actual counts at dispatch, not here.
                row[8], row[11], row[15] = action.speed_rpm, action.acceleration, 1
                row[12:14] = _u32(action.timeout_ms)
            elif isinstance(action, (SetDONode, SetDOGroupNode)):
                channels = (action.channel,) if isinstance(action, SetDONode) else action.channels
                if any(channel in damaged for channel in channels):
                    raise PlcImageError(f"Action {action.id}: selected DO is marked damaged")
                row[0:2] = [OP_SET_DO, sum(1 << (channel - 1) for channel in channels)]
                row[12:14], row[14] = _u32(action.timeout_ms), int(action.value)
            elif isinstance(action, WaitTimeNode):
                row[0], row[12:14] = OP_WAIT, _u32(action.duration_ms)
            else:
                raise PlcImageError(f"Action {action.id}: PLC backend does not support {action.type}; explicit lowering required")
            action_rows.append(row)
            action_ids.append(action.id)
        first_transition = len(transition_rows)
        outgoing = sorted((t for t in chart.transitions if t.from_step_id == step.id), key=lambda t: t.priority)
        for transition in outgoing:
            root = emit_guard(transition.guard)
            transition_rows.append([
                step_number, step_index[transition.to_step_id], root, transition.priority,
                *_u32(transition.stable_ms), *_u32(transition.wait_timeout_ms),
                *_u32(len(transition_rows) + 1), 0, 0,
            ])
            transition_ids.append(transition.id)
        step_rows.append([
            first_action, len(step.entry_actions), first_transition, len(outgoing),
            *_u32(step.step_timeout_ms), *_u32(step_number + 1), int(not outgoing), 0, 0, 0,
        ])

    canonical = json.dumps(chart.to_mapping(), sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(canonical).digest()
    header = [MAGIC, IMAGE_VERSION, 0, 0, *_u32(chart.revision), 0, 0,
              len(step_rows), len(transition_rows), len(action_rows), len(guard_rows),
              step_index[chart.initial_step_id], 0, 1, 0, *struct.unpack(">16H", digest)]
    words = header + [word for rows in (step_rows, transition_rows, action_rows, guard_rows) for row in rows for word in row]
    words[2:4] = _u32(len(words))
    words[6:8] = _u32(image_crc32(words))
    return CompiledPlcChart(tuple(words), tuple(step.id for step in chart.steps), tuple(transition_ids), tuple(action_ids))


def validate_plc_image(image) -> PlcImageInfo:
    words = _word_tuple(image)
    if words[:2] != (MAGIC, IMAGE_VERSION) or words[13:16] != (0, 1, 0):
        raise PlcImageError("Unsupported PLC graph image version/flags/layout")
    steps, transitions, actions, guards = words[8:12]
    if not (1 <= steps <= MAX_STEPS and transitions <= MAX_TRANSITIONS and actions <= MAX_ACTIONS and guards <= MAX_GUARDS):
        raise PlcImageError("PLC graph counts exceed capacity")
    transition_offset = HEADER_WORDS + steps * STEP_WORDS
    action_offset = transition_offset + transitions * TRANSITION_WORDS
    guard_offset = action_offset + actions * ACTION_WORDS
    expected_length = guard_offset + guards * GUARD_WORDS
    if len(words) != expected_length or _read_u32(words, 2) != expected_length:
        raise PlcImageError("PLC graph count/length mismatch or trailing data")
    if not _read_u32(words, 4) or words[12] >= steps or not any(words[16:32]):
        raise PlcImageError("Invalid revision, initial Step or source hash")
    if _read_u32(words, 6) != image_crc32(words):
        raise PlcImageError("PLC graph CRC mismatch")
    step_rows = [words[HEADER_WORDS + n * STEP_WORDS:HEADER_WORDS + (n + 1) * STEP_WORDS] for n in range(steps)]
    transition_rows = [words[transition_offset + n * TRANSITION_WORDS:transition_offset + (n + 1) * TRANSITION_WORDS] for n in range(transitions)]
    action_rows = [words[action_offset + n * ACTION_WORDS:action_offset + (n + 1) * ACTION_WORDS] for n in range(actions)]
    guard_rows = [words[guard_offset + n * GUARD_WORDS:guard_offset + (n + 1) * GUARD_WORDS] for n in range(guards)]
    unconditional, depths, has_di = [], [], []
    for index, row in enumerate(guard_rows):
        kind = row[0]
        if any(row[6:]) or row[3]:
            raise PlcImageError("Guard reserved fields are nonzero")
        if kind in (G_AND, G_OR):
            left, right = row[1:3]
            if left >= index or right >= index or left == right or any(row[4:6]):
                raise PlcImageError("Guard children must be distinct earlier nodes")
            unconditional.append((unconditional[left] and unconditional[right]) if kind == G_AND else (unconditional[left] or unconditional[right]))
            depths.append(1 + max(depths[left], depths[right]))
            has_di.append(has_di[left] or has_di[right])
        elif kind in (G_ALWAYS, G_LEVEL, G_RISING, G_FALLING, G_TIMER):
            if kind in (G_LEVEL, G_RISING, G_FALLING):
                if row[1] >= 16 or row[2] > (1 if kind == G_LEVEL else 0) or any(row[4:6]):
                    raise PlcImageError("Invalid DI guard binding")
            elif (row[1] or row[2] or (kind == G_ALWAYS and any(row[4:6]))
                  or _read_u32(row, 4) > 600_000
                  or (kind == G_TIMER and _read_u32(row, 4) < 1)):
                raise PlcImageError("Invalid constant/timer guard")
            unconditional.append(kind == G_ALWAYS)
            depths.append(1)
            has_di.append(kind in (G_LEVEL, G_RISING, G_FALLING))
        else:
            raise PlcImageError("Unknown PLC guard opcode")
        if depths[-1] > MAX_GUARD_DEPTH:
            raise PlcImageError("PLC guard depth exceeds capacity")
    for row in action_rows:
        opcode, mask = row[:2]
        duration = _read_u32(row, 12)
        if opcode == OP_MOVE_COUNTS:
            if mask not in (3, 4) or not 1 <= row[8] <= 3000 or any(row[9:11]) or not 1 <= row[11] <= 255 or row[14:] != (0, 1) or not 1 <= duration <= 600_000:
                raise PlcImageError("Invalid count action/speed policy")
            if any(any(row[2 + axis * 2:4 + axis * 2]) for axis in range(3) if not mask & (1 << axis)):
                raise PlcImageError("Unselected count target must be zero on the wire")
        elif opcode == OP_SET_DO:
            if not 1 <= mask <= 15 or any(row[2:12]) or row[14] not in (0, 1) or row[15] or not 1 <= duration <= 600_000:
                raise PlcImageError("Invalid physical DO action")
        elif opcode == OP_WAIT:
            if mask or any(row[2:12]) or any(row[14:]) or duration > 600_000:
                raise PlcImageError("Invalid delay action")
        else:
            raise PlcImageError("Unknown PLC action opcode")
    action_cursor = transition_cursor = 0
    visited_guards = set()
    zero_edges = [[] for _ in range(steps)]

    def own_guard(index: int):
        if index in visited_guards:
            raise PlcImageError("Guard nodes cannot share transition/edge history")
        visited_guards.add(index)
        row = guard_rows[index]
        if row[0] in (G_AND, G_OR):
            own_guard(row[1]); own_guard(row[2])

    for step_index, row in enumerate(step_rows):
        if row[0] != action_cursor or row[2] != transition_cursor or row[0] + row[1] > actions or row[2] + row[3] > transitions:
            raise PlcImageError("Step row ranges must partition the image")
        if not 1 <= _read_u32(row, 4) <= 600_000 or _read_u32(row, 6) != step_index + 1 or row[8] != int(row[3] == 0) or any(row[9:]):
            raise PlcImageError("Invalid Step timeout/identity/terminal flag")
        last_priority = -1
        for index in range(row[2], row[2] + row[3]):
            transition = transition_rows[index]
            target, root = transition[1:3]
            stable, timeout = _read_u32(transition, 4), _read_u32(transition, 6)
            if transition[0] != step_index or target >= steps or root >= guards or transition[3] <= last_priority or _read_u32(transition, 8) != index + 1 or any(transition[10:]):
                raise PlcImageError("Invalid Transition range/priority/identity")
            if not 1 <= timeout <= 600_000 or stable > min(timeout, 5000) or (stable and not has_di[root]):
                raise PlcImageError("Invalid Transition timing")
            own_guard(root)
            last_priority = transition[3]
            if unconditional[root] and not row[1] and not step_rows[target][1]:
                zero_edges[step_index].append(target)
        action_cursor += row[1]
        transition_cursor += row[3]
    if action_cursor != actions or transition_cursor != transitions or len(visited_guards) != guards:
        raise PlcImageError("Unowned action, Transition or guard rows")
    visiting, visited = set(), set()

    def visit(index: int):
        if index in visiting:
            raise PlcImageError("Unconditional zero-work cycle")
        if index in visited:
            return
        visiting.add(index)
        for target in zero_edges[index]:
            visit(target)
        visiting.remove(index)
        visited.add(index)
    for index in range(steps):
        visit(index)
    digest = struct.pack(">16H", *words[16:32]).hex()
    return PlcImageInfo(_read_u32(words, 4), digest, _read_u32(words, 6), words[12],
                        steps, transitions, actions, guards,
                        transition_offset, action_offset, guard_offset)
