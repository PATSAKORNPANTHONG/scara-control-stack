"""Pure reference contract for preparing PLC-owned count moves.

This module validates a request against one supplied controller snapshot and
returns normalized count fields. It does not allocate command identities,
write a mailbox, dispatch work, or provide evidence that the snapshot fields
are wired to a PLC runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
import math


_UINT32_MAX = 0xFFFFFFFF
_WORD_MAX = 0xFFFF
_DINT_MIN = -(2**31)
_DINT_MAX = 2**31 - 1
_SELECTED_SPEED_MIN_RPM = 1
_SELECTED_SPEED_MAX_RPM = 3000
_MAX_POSITION_AGE_MS = 700
_MIN_COUNTS_PER_DEGREE = 1.0e-18
_MAX_ABS_COMP_RATIO = 1.0e18


def _is_plain_int(value: object) -> bool:
    """Return whether value is an int without accepting bool or int subclasses."""

    return type(value) is int


def _check_uint32(value: object, field_name: str) -> None:
    if not _is_plain_int(value) or not 1 <= value <= _UINT32_MAX:
        raise ValueError(f"{field_name} must be a positive UINT32")


@dataclass(frozen=True, slots=True)
class ActionTicket:
    """Existing action identity carried through the preparation seam."""

    plc_boot_id: int
    session_id: int
    run_id: int
    step_visit_id: int
    action_id: int
    dispatch_id: int

    def __post_init__(self) -> None:
        for field_name in (
            "plc_boot_id",
            "session_id",
            "run_id",
            "step_visit_id",
            "action_id",
            "dispatch_id",
        ):
            _check_uint32(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class CountMoveRequest:
    """Wire-shaped count move request before selected-axis normalization."""

    ticket: ActionTicket
    axis_mask: int
    target_counts: tuple[int, int, int]
    speed_rpm: tuple[int, int, int]
    acceleration: int
    timeout_ms: int


@dataclass(frozen=True, slots=True)
class CountMoveState:
    """Explicit snapshot inputs required by the pure count-move contract."""

    plc_boot_id: int
    session_id: int
    identity_valid: bool
    auto_permitted: bool
    controller_enabled: bool
    idle: bool
    command_pending: bool
    stop_latched: bool
    configuration_valid: bool
    parameters_valid: bool
    enable_authority_valid: bool
    fault_evidence_valid: bool
    fault_code: int
    sequence_ready: bool
    actual_counts: tuple[int, int, int]
    online_mask: int
    homed_mask: int
    released_mask: int
    enable_known_mask: int
    enabled_mask: int
    position_age_ms: tuple[int | None, int | None, int | None]
    zeros: tuple[int, int]
    counts_per_degree: tuple[float, float]
    count_signs: tuple[int, int]
    j2_comp_enabled: bool
    comp_ratio: float
    joint_min_deg: tuple[float, float]
    joint_max_deg: tuple[float, float]
    z_min_count: int
    z_max_count: int


@dataclass(frozen=True, slots=True)
class PreparedCountMove:
    """Validated request with unselected axes replaced by current counts."""

    ticket: ActionTicket
    axis_mask: int
    target_counts: tuple[int, int, int]
    speed_rpm: tuple[int, int, int]
    acceleration: int
    timeout_ms: int


class CountMoveRejected(ValueError):
    """A request that fails the supplied count-move contract."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _reject(reason: str) -> None:
    raise CountMoveRejected(reason)


def _require_int(
    value: object,
    field_name: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if not _is_plain_int(value) or not minimum <= value <= maximum:
        _reject(f"{field_name} must be an integer in {minimum}..{maximum}")
    return int(value)


def _require_bool(value: object, field_name: str) -> bool:
    if type(value) is not bool:
        _reject(f"{field_name} must be a boolean")
    return bool(value)


def _require_tuple(value: object, field_name: str, size: int) -> tuple[object, ...]:
    if type(value) is not tuple or len(value) != size:
        _reject(f"{field_name} must be a tuple of length {size}")
    return value


def _require_int_tuple2(
    value: object,
    field_name: str,
    *,
    minimum: int,
    maximum: int,
) -> tuple[int, int]:
    values = _require_tuple(value, field_name, 2)
    return (
        _require_int(values[0], f"{field_name}[0]", minimum=minimum, maximum=maximum),
        _require_int(values[1], f"{field_name}[1]", minimum=minimum, maximum=maximum),
    )


def _require_int_tuple3(
    value: object,
    field_name: str,
    *,
    minimum: int,
    maximum: int,
) -> tuple[int, int, int]:
    values = _require_tuple(value, field_name, 3)
    return (
        _require_int(values[0], f"{field_name}[0]", minimum=minimum, maximum=maximum),
        _require_int(values[1], f"{field_name}[1]", minimum=minimum, maximum=maximum),
        _require_int(values[2], f"{field_name}[2]", minimum=minimum, maximum=maximum),
    )


def _require_float(
    value: object,
    field_name: str,
    *,
    positive: bool = False,
) -> float:
    if type(value) is not float or not math.isfinite(value):
        _reject(f"{field_name} must be a finite float")
    if positive and value <= 0.0:
        _reject(f"{field_name} must be greater than zero")
    return float(value)


def _require_float_tuple2(
    value: object,
    field_name: str,
    *,
    positive: bool = False,
) -> tuple[float, float]:
    values = _require_tuple(value, field_name, 2)
    return (
        _require_float(values[0], f"{field_name}[0]", positive=positive),
        _require_float(values[1], f"{field_name}[1]", positive=positive),
    )


def _validate_ticket(ticket: object) -> ActionTicket:
    if not isinstance(ticket, ActionTicket):
        _reject("ticket must be an ActionTicket")
    for field_name in (
        "plc_boot_id",
        "session_id",
        "run_id",
        "step_visit_id",
        "action_id",
        "dispatch_id",
    ):
        _require_int(
            getattr(ticket, field_name),
            f"ticket.{field_name}",
            minimum=1,
            maximum=_UINT32_MAX,
        )
    return ticket


def _validate_request(request: object) -> tuple[
    ActionTicket,
    int,
    tuple[int, int, int],
    tuple[int, int, int],
    int,
    int,
]:
    if not isinstance(request, CountMoveRequest):
        _reject("request must be a CountMoveRequest")

    ticket = _validate_ticket(request.ticket)
    axis_mask = _require_int(request.axis_mask, "axis_mask", minimum=0, maximum=_WORD_MAX)
    if axis_mask not in (3, 4):
        _reject("axis_mask must be exactly 3 (XY) or 4 (Z)")

    target_counts = _require_int_tuple3(
        request.target_counts,
        "target_counts",
        minimum=_DINT_MIN,
        maximum=_DINT_MAX,
    )
    speed_rpm = _require_int_tuple3(
        request.speed_rpm,
        "speed_rpm",
        minimum=0,
        maximum=_WORD_MAX,
    )
    acceleration = _require_int(
        request.acceleration, "acceleration", minimum=1, maximum=255
    )
    timeout_ms = _require_int(
        request.timeout_ms, "timeout_ms", minimum=1, maximum=600000
    )

    selected_axes = _selected_axes(axis_mask)
    for index in range(3):
        if index not in selected_axes and target_counts[index] != 0:
            _reject(f"target_counts[{index}] must be zero for an unselected axis")
        if index not in selected_axes and speed_rpm[index] != 0:
            _reject(f"speed_rpm[{index}] must be zero for an unselected axis")
        if index in selected_axes and not (
            _SELECTED_SPEED_MIN_RPM <= speed_rpm[index] <= _SELECTED_SPEED_MAX_RPM
        ):
            _reject(f"speed_rpm[{index}] must be in 1..3000 for a selected axis")

    return (
        ticket,
        axis_mask,
        target_counts,
        speed_rpm,
        acceleration,
        timeout_ms,
    )


def _selected_axes(axis_mask: int) -> tuple[int, ...]:
    if axis_mask == 3:
        return (0, 1)
    if axis_mask == 4:
        return (2,)
    _reject("axis_mask must be exactly 3 (XY) or 4 (Z)")


def _validate_state(state: object) -> tuple[
    int,
    int,
    int,
    bool,
    tuple[int, int, int],
    int,
    int,
    int,
    int,
    int,
    tuple[int | None, int | None, int | None],
    tuple[int, int],
    tuple[float, float],
    tuple[int, int],
    bool,
    float,
    tuple[float, float],
    tuple[float, float],
    int,
    int,
]:
    if not isinstance(state, CountMoveState):
        _reject("state must be a CountMoveState")

    plc_boot_id = _require_int(
        state.plc_boot_id, "state.plc_boot_id", minimum=1, maximum=_UINT32_MAX
    )
    session_id = _require_int(
        state.session_id, "state.session_id", minimum=1, maximum=_UINT32_MAX
    )
    fault_code = _require_int(
        state.fault_code, "state.fault_code", minimum=0, maximum=_WORD_MAX
    )

    bool_fields = (
        "identity_valid",
        "auto_permitted",
        "controller_enabled",
        "idle",
        "command_pending",
        "stop_latched",
        "configuration_valid",
        "parameters_valid",
        "enable_authority_valid",
        "fault_evidence_valid",
        "sequence_ready",
        "j2_comp_enabled",
    )
    checked_bools = {
        field_name: _require_bool(getattr(state, field_name), f"state.{field_name}")
        for field_name in bool_fields
    }

    actual_counts = _require_int_tuple3(
        state.actual_counts,
        "state.actual_counts",
        minimum=_DINT_MIN,
        maximum=_DINT_MAX,
    )
    mask_values = {
        field_name: _require_int(
            getattr(state, field_name),
            f"state.{field_name}",
            minimum=0,
            maximum=_WORD_MAX,
        )
        for field_name in (
            "online_mask",
            "homed_mask",
            "released_mask",
            "enable_known_mask",
            "enabled_mask",
        )
    }

    raw_ages = _require_tuple(state.position_age_ms, "state.position_age_ms", 3)

    def validate_age(age: object, index: int) -> int | None:
        if age is None:
            return None
        return _require_int(
            age,
            f"state.position_age_ms[{index}]",
            minimum=0,
            maximum=_UINT32_MAX,
        )

    ages = (
        validate_age(raw_ages[0], 0),
        validate_age(raw_ages[1], 1),
        validate_age(raw_ages[2], 2),
    )

    zeros = _require_int_tuple2(
        state.zeros,
        "state.zeros",
        minimum=_DINT_MIN,
        maximum=_DINT_MAX,
    )
    counts_per_degree = _require_float_tuple2(
        state.counts_per_degree,
        "state.counts_per_degree",
        positive=True,
    )
    if any(value < _MIN_COUNTS_PER_DEGREE for value in counts_per_degree):
        _reject("state.counts_per_degree is below the safe numerical minimum")
    raw_signs = _require_int_tuple2(
        state.count_signs,
        "state.count_signs",
        minimum=-1,
        maximum=1,
    )
    if any(sign not in (-1, 1) for sign in raw_signs):
        _reject("state.count_signs values must be -1 or +1")

    comp_ratio_value = _require_float(state.comp_ratio, "state.comp_ratio")
    if abs(comp_ratio_value) > _MAX_ABS_COMP_RATIO:
        _reject("state.comp_ratio exceeds the safe numerical magnitude")

    joint_min = _require_float_tuple2(state.joint_min_deg, "state.joint_min_deg")
    joint_max = _require_float_tuple2(state.joint_max_deg, "state.joint_max_deg")
    for index in range(2):
        if joint_min[index] > joint_max[index]:
            _reject(f"state joint {index + 1} limits must be ordered")

    z_min_count = _require_int(
        state.z_min_count, "state.z_min_count", minimum=_DINT_MIN, maximum=_DINT_MAX
    )
    z_max_count = _require_int(
        state.z_max_count, "state.z_max_count", minimum=_DINT_MIN, maximum=_DINT_MAX
    )
    if z_min_count > z_max_count:
        _reject("state Z count limits must be ordered")

    return (
        plc_boot_id,
        session_id,
        fault_code,
        checked_bools["sequence_ready"],
        actual_counts,
        mask_values["online_mask"],
        mask_values["homed_mask"],
        mask_values["released_mask"],
        mask_values["enable_known_mask"],
        mask_values["enabled_mask"],
        ages,
        zeros,
        counts_per_degree,
        raw_signs,
        checked_bools["j2_comp_enabled"],
        comp_ratio_value,
        joint_min,
        joint_max,
        z_min_count,
        z_max_count,
    )


def prepare_count_move(
    req: CountMoveRequest, state: CountMoveState
) -> PreparedCountMove:
    """Validate and normalize a count move without allocating or dispatching it."""

    (
        ticket,
        axis_mask,
        wire_targets,
        wire_speeds,
        acceleration,
        timeout_ms,
    ) = _validate_request(req)
    (
        plc_boot_id,
        session_id,
        fault_code,
        sequence_ready,
        actual_counts,
        online_mask,
        homed_mask,
        released_mask,
        enable_known_mask,
        enabled_mask,
        position_age_ms,
        zeros,
        counts_per_degree,
        count_signs,
        j2_comp_enabled,
        comp_ratio,
        joint_min_deg,
        joint_max_deg,
        z_min_count,
        z_max_count,
    ) = _validate_state(state)

    if ticket.plc_boot_id != plc_boot_id:
        _reject("ticket PLC boot identity does not match state")
    if ticket.session_id != session_id:
        _reject("ticket session identity does not match state")
    if not state.identity_valid:
        _reject("controller identity is not valid")
    if not state.fault_evidence_valid:
        _reject("controller fault evidence is unavailable")
    if fault_code != 0:
        _reject(f"controller fault_code must be zero, got {fault_code}")
    if not sequence_ready:
        _reject("controller sequence is not ready")

    required_true_gates = (
        ("auto_permitted", state.auto_permitted),
        ("controller_enabled", state.controller_enabled),
        ("idle", state.idle),
        ("configuration_valid", state.configuration_valid),
        ("parameters_valid", state.parameters_valid),
        ("enable_authority_valid", state.enable_authority_valid),
    )
    for gate_name, gate_value in required_true_gates:
        if not gate_value:
            _reject(f"state {gate_name} gate is not satisfied")
    if state.command_pending:
        _reject("a controller command is already pending")
    if state.stop_latched:
        _reject("STOP is latched")

    selected_bits = axis_mask
    if online_mask & selected_bits != selected_bits:
        _reject("selected axis is not online")
    if homed_mask & selected_bits != selected_bits:
        _reject("selected axis is not homed")
    if released_mask & selected_bits:
        _reject("selected axis is released")
    if enable_known_mask & selected_bits != selected_bits:
        _reject("selected axis enable state is unknown")
    if enabled_mask & selected_bits != selected_bits:
        _reject("selected axis is not enabled")

    selected_axes = _selected_axes(axis_mask)
    for index in selected_axes:
        age_ms = position_age_ms[index]
        if age_ms is None:
            _reject(f"position feedback for selected axis {index} is unavailable")
        if age_ms >= _MAX_POSITION_AGE_MS:
            _reject(f"position feedback for selected axis {index} is stale")

    normalized_targets = (
        wire_targets[0] if 0 in selected_axes else actual_counts[0],
        wire_targets[1] if 1 in selected_axes else actual_counts[1],
        wire_targets[2] if 2 in selected_axes else actual_counts[2],
    )
    normalized_speeds = (
        wire_speeds[0] if 0 in selected_axes else 0,
        wire_speeds[1] if 1 in selected_axes else 0,
        wire_speeds[2] if 2 in selected_axes else 0,
    )

    if axis_mask == 3:
        joint1_candidate = (
            (float(normalized_targets[0]) - float(zeros[0]))
            / counts_per_degree[0]
            * count_signs[0]
        )
        joint2_compensation_delta = 0.0
        if j2_comp_enabled:
            joint2_compensation_delta = (
                float(normalized_targets[0]) - float(zeros[0])
            ) * comp_ratio
        joint2_candidate = (
            (
                (float(normalized_targets[1]) - float(zeros[1]))
                - joint2_compensation_delta
            )
            / counts_per_degree[1]
            * count_signs[1]
        )
        if not math.isfinite(joint1_candidate) or not math.isfinite(joint2_candidate):
            _reject("XY calibration produced a non-finite joint candidate")
        if not joint_min_deg[0] <= joint1_candidate <= joint_max_deg[0]:
            _reject("J1 count target is outside configured joint limits")
        if not joint_min_deg[1] <= joint2_candidate <= joint_max_deg[1]:
            _reject("J2 count target is outside configured joint limits")

    if axis_mask == 4 and not z_min_count <= wire_targets[2] <= z_max_count:
        _reject("Z count target is outside configured Z limits")

    return PreparedCountMove(
        ticket=ticket,
        axis_mask=axis_mask,
        target_counts=normalized_targets,
        speed_rpm=normalized_speeds,
        acceleration=acceleration,
        timeout_ms=timeout_ms,
    )
