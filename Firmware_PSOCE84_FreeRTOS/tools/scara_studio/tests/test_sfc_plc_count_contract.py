"""Pure reference-contract tests for PLC-owned count-move preparation."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, asdict, replace
import math

import pytest

from scara_studio.sfc.plc_count_contract import (
    ActionTicket,
    CountMoveRejected,
    CountMoveRequest,
    CountMoveState,
    prepare_count_move,
)


UINT32_MAX = 0xFFFFFFFF
DINT_MIN = -(2**31)
DINT_MAX = 2**31 - 1


def _ticket(**overrides: int) -> ActionTicket:
    fields = {
        "plc_boot_id": 5,
        "session_id": 6,
        "run_id": 7,
        "step_visit_id": 8,
        "action_id": 9,
        "dispatch_id": 10,
    }
    fields.update(overrides)
    return ActionTicket(**fields)


def _state(**overrides: object) -> CountMoveState:
    fields: dict[str, object] = {
        "plc_boot_id": 5,
        "session_id": 6,
        "identity_valid": True,
        "auto_permitted": True,
        "controller_enabled": True,
        "idle": True,
        "command_pending": False,
        "stop_latched": False,
        "configuration_valid": True,
        "parameters_valid": True,
        "enable_authority_valid": True,
        "fault_evidence_valid": True,
        "fault_code": 0,
        "sequence_ready": True,
        "actual_counts": (111, -222, 333),
        "online_mask": 0b111,
        "homed_mask": 0b111,
        "released_mask": 0,
        "enable_known_mask": 0b111,
        "enabled_mask": 0b111,
        "position_age_ms": (1, 1, 1),
        "zeros": (0, 0),
        "counts_per_degree": (1000.0, 1000.0),
        "count_signs": (1, 1),
        "j2_comp_enabled": True,
        "comp_ratio": 0.1,
        "joint_min_deg": (-90.0, -90.0),
        "joint_max_deg": (90.0, 90.0),
        "z_min_count": -10000,
        "z_max_count": 10000,
    }
    fields.update(overrides)
    return CountMoveState(**fields)


def _request(
    *,
    axis_mask: int = 3,
    target_counts: tuple[int, int, int] = (10000, 10000, 0),
    speed_rpm: tuple[int, int, int] = (100, 200, 0),
    acceleration: int = 10,
    timeout_ms: int = 200,
    ticket: ActionTicket | None = None,
) -> CountMoveRequest:
    return CountMoveRequest(
        ticket=ticket or _ticket(),
        axis_mask=axis_mask,
        target_counts=target_counts,
        speed_rpm=speed_rpm,
        acceleration=acceleration,
        timeout_ms=timeout_ms,
    )


def _assert_rejected(request: CountMoveRequest, state: CountMoveState) -> str:
    with pytest.raises(CountMoveRejected) as exc_info:
        prepare_count_move(request, state)
    reason = str(exc_info.value)
    assert reason.strip(), "rejections must include a specific reason"
    return reason


@pytest.mark.parametrize("axis_mask", [3, 4], ids=["xy", "z"])
def test_count_move_accepts_exact_supported_masks_and_normalizes_unselected_axes(
    axis_mask: int,
) -> None:
    if axis_mask == 3:
        request = _request()
        expected_targets = (10000, 10000, 333)
        expected_speeds = (100, 200, 0)
    else:
        request = _request(
            axis_mask=4,
            target_counts=(0, 0, -4000),
            speed_rpm=(0, 0, 300),
        )
        expected_targets = (111, -222, -4000)
        expected_speeds = (0, 0, 300)

    prepared = prepare_count_move(request, _state())

    assert prepared.ticket is request.ticket
    assert prepared.axis_mask == axis_mask
    assert prepared.target_counts == expected_targets
    assert prepared.speed_rpm == expected_speeds
    assert prepared.acceleration == request.acceleration
    assert prepared.timeout_ms == request.timeout_ms


@pytest.mark.parametrize("axis_mask", [0, 1, 2, 5, 6, 7, 8, True], ids=str)
def test_count_move_rejects_masks_other_than_exact_xy_or_z(axis_mask: int) -> None:
    _assert_rejected(_request(axis_mask=axis_mask), _state())


@pytest.mark.parametrize(
    ("axis_mask", "target_counts", "speed_rpm"),
    [
        (3, (10000, 10000, 1), (100, 200, 0)),
        (3, (10000, 10000, 0), (100, 200, 1)),
        (4, (1, 0, 4000), (0, 0, 300)),
        (4, (0, -1, 4000), (0, 0, 300)),
        (4, (0, 0, 4000), (1, 0, 300)),
        (4, (0, 0, 4000), (0, 1, 300)),
    ],
    ids=["xy-unused-target", "xy-unused-speed", "z-unused-j1-target", "z-unused-j2-target", "z-unused-j1-speed", "z-unused-j2-speed"],
)
def test_unselected_wire_targets_and_speeds_must_be_zero(
    axis_mask: int,
    target_counts: tuple[int, int, int],
    speed_rpm: tuple[int, int, int],
) -> None:
    _assert_rejected(
        _request(axis_mask=axis_mask, target_counts=target_counts, speed_rpm=speed_rpm),
        _state(),
    )


@pytest.mark.parametrize(
    ("axis_mask", "speed_rpm"),
    [
        (3, (1, 3000, 0)),
        (3, (3000, 1, 0)),
        (4, (0, 0, 1)),
        (4, (0, 0, 3000)),
    ],
    ids=["xy-min", "xy-max", "z-min", "z-max"],
)
def test_selected_speed_boundaries_are_inclusive(
    axis_mask: int, speed_rpm: tuple[int, int, int]
) -> None:
    request = _request(
        axis_mask=axis_mask,
        target_counts=(10000, 10000, 0) if axis_mask == 3 else (0, 0, 4000),
        speed_rpm=speed_rpm,
    )

    prepared = prepare_count_move(request, _state())

    assert prepared.speed_rpm == speed_rpm


@pytest.mark.parametrize(
    ("axis_mask", "speed_rpm"),
    [
        (3, (0, 100, 0)),
        (3, (100, 0, 0)),
        (3, (3001, 100, 0)),
        (3, (100, 3001, 0)),
        (4, (0, 0, 0)),
        (4, (0, 0, 3001)),
    ],
)
def test_selected_speed_outside_one_through_three_thousand_is_rejected(
    axis_mask: int, speed_rpm: tuple[int, int, int]
) -> None:
    request = _request(
        axis_mask=axis_mask,
        target_counts=(10000, 10000, 0) if axis_mask == 3 else (0, 0, 4000),
        speed_rpm=speed_rpm,
    )
    _assert_rejected(request, _state())


@pytest.mark.parametrize("acceleration", [1, 255])
def test_acceleration_inclusive_boundaries_are_accepted(acceleration: int) -> None:
    request = _request(acceleration=acceleration)

    assert prepare_count_move(request, _state()).acceleration == acceleration


@pytest.mark.parametrize("acceleration", [0, 256, True])
def test_acceleration_outside_byte_range_or_boolean_is_rejected(acceleration: int) -> None:
    _assert_rejected(_request(acceleration=acceleration), _state())


@pytest.mark.parametrize("timeout_ms", [1, 600000])
def test_timeout_inclusive_boundaries_are_accepted(timeout_ms: int) -> None:
    request = _request(timeout_ms=timeout_ms)

    assert prepare_count_move(request, _state()).timeout_ms == timeout_ms


@pytest.mark.parametrize("timeout_ms", [0, 600001, True])
def test_timeout_outside_range_or_boolean_is_rejected(timeout_ms: int) -> None:
    _assert_rejected(_request(timeout_ms=timeout_ms), _state())


@pytest.mark.parametrize("field", ["plc_boot_id", "session_id"])
def test_ticket_boot_and_session_must_match_state(field: str) -> None:
    ticket = _ticket(**{field: 55})
    _assert_rejected(_request(ticket=ticket), _state())


@pytest.mark.parametrize(
    "gate,value",
    [
        ("identity_valid", False),
        ("auto_permitted", False),
        ("controller_enabled", False),
        ("idle", False),
        ("command_pending", True),
        ("stop_latched", True),
        ("configuration_valid", False),
        ("parameters_valid", False),
        ("enable_authority_valid", False),
    ],
)
def test_count_move_requires_each_identity_authority_and_readiness_gate(
    gate: str, value: bool
) -> None:
    _assert_rejected(_request(), _state(**{gate: value}))


def test_zero_fault_and_ready_sequence_are_accepted() -> None:
    prepared = prepare_count_move(
        _request(), _state(fault_code=0, sequence_ready=True)
    )

    assert prepared.axis_mask == 3


def test_zero_fault_code_is_not_healthy_without_valid_fault_evidence() -> None:
    _assert_rejected(_request(), _state(fault_evidence_valid=False))


def test_fault_evidence_validity_is_a_required_state_field() -> None:
    state_fields = asdict(_state())
    del state_fields["fault_evidence_valid"]

    with pytest.raises(TypeError):
        CountMoveState(**state_fields)


def test_fault_evidence_validity_rejects_nonboolean_input() -> None:
    state = replace(_state(), fault_evidence_valid=1)

    _assert_rejected(_request(), state)


@pytest.mark.parametrize("fault_code", [1, 0xFFFF], ids=["fault-set", "max-fault-code"])
def test_any_nonzero_fault_code_rejects_count_move(fault_code: int) -> None:
    _assert_rejected(_request(), _state(fault_code=fault_code))


def test_count_move_requires_sequence_readiness() -> None:
    _assert_rejected(_request(), _state(sequence_ready=False))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("fault_code", True),
        ("fault_code", -1),
        ("fault_code", 0x10000),
        ("fault_code", 1.0),
        ("sequence_ready", 1),
        ("sequence_ready", None),
    ],
    ids=[
        "boolean-fault-code",
        "negative-fault-code",
        "fault-code-above-word",
        "float-fault-code",
        "integer-sequence-ready",
        "missing-sequence-ready",
    ],
)
def test_fault_and_sequence_readiness_fields_reject_malformed_types_or_ranges(
    field: str, value: object
) -> None:
    request = _request()
    state = replace(_state(), **{field: value})

    with pytest.raises(CountMoveRejected) as exc_info:
        prepare_count_move(request, state)
    assert str(exc_info.value).strip()


@pytest.mark.parametrize(
    ("axis_mask", "state_field", "selected_bits"),
    [
        (3, "online_mask", 0b011),
        (3, "homed_mask", 0b011),
        (3, "enable_known_mask", 0b011),
        (3, "enabled_mask", 0b011),
        (3, "released_mask", 0b011),
        (4, "online_mask", 0b100),
        (4, "homed_mask", 0b100),
        (4, "enable_known_mask", 0b100),
        (4, "enabled_mask", 0b100),
        (4, "released_mask", 0b100),
    ],
)
def test_count_move_requires_selected_axes_online_homed_unreleased_and_enabled(
    axis_mask: int, state_field: str, selected_bits: int
) -> None:
    request = _request(
        axis_mask=axis_mask,
        target_counts=(10000, 10000, 0) if axis_mask == 3 else (0, 0, 4000),
        speed_rpm=(100, 200, 0) if axis_mask == 3 else (0, 0, 300),
    )
    current = getattr(_state(), state_field)
    altered = (current & ~selected_bits) if state_field != "released_mask" else selected_bits

    _assert_rejected(request, _state(**{state_field: altered}))


@pytest.mark.parametrize(
    ("axis_mask", "position_age_ms"),
    [
        (3, (0, 699, 0)),
        (3, (699, 0, 0)),
        (4, (0, 0, 699)),
    ],
    ids=["xy-j1-max-fresh", "xy-j2-max-fresh", "z-max-fresh"],
)
def test_selected_position_age_under_seven_hundred_ms_is_accepted(
    axis_mask: int, position_age_ms: tuple[int, int, int]
) -> None:
    request = _request(
        axis_mask=axis_mask,
        target_counts=(10000, 10000, 0) if axis_mask == 3 else (0, 0, 4000),
        speed_rpm=(100, 200, 0) if axis_mask == 3 else (0, 0, 300),
    )

    assert prepare_count_move(request, _state(position_age_ms=position_age_ms))


@pytest.mark.parametrize(
    ("axis_mask", "position_age_ms"),
    [
        (3, (None, 1, 1)),
        (3, (1, None, 1)),
        (3, (700, 1, 1)),
        (3, (1, 700, 1)),
        (3, (-1, 1, 1)),
        (3, (1, -1, 1)),
        (4, (0, 0, None)),
        (4, (0, 0, 700)),
        (4, (0, 0, -1)),
    ],
)
def test_selected_position_age_missing_negative_or_at_limit_is_rejected(
    axis_mask: int, position_age_ms: tuple[int | None, int | None, int | None]
) -> None:
    request = _request(
        axis_mask=axis_mask,
        target_counts=(10000, 10000, 0) if axis_mask == 3 else (0, 0, 4000),
        speed_rpm=(100, 200, 0) if axis_mask == 3 else (0, 0, 300),
    )
    _assert_rejected(request, _state(position_age_ms=position_age_ms))


def test_unused_axis_age_may_be_unavailable_without_rejecting_selected_axes() -> None:
    prepared = prepare_count_move(
        _request(), _state(position_age_ms=(1, 1, None))
    )

    assert prepared.target_counts[2] == 333


def test_unselected_axis_health_does_not_gate_selected_z_move() -> None:
    prepared = prepare_count_move(
        _request(axis_mask=4, target_counts=(0, 0, 4000), speed_rpm=(0, 0, 300)),
        _state(
            online_mask=0b100,
            homed_mask=0b100,
            released_mask=0b011,
            enable_known_mask=0b100,
            enabled_mask=0b100,
            position_age_ms=(None, None, 1),
        ),
    )

    assert prepared.axis_mask == 4


def test_xy_candidate_uses_controller_j2_compensation_formula() -> None:
    # Controller formula: J1=(target1-zero1)/CPD1*sign1;
    # J2=((target2-zero2)-(target1-zero1)*ratio)/CPD2*sign2.
    request = _request(target_counts=(10000, 10000, 0))
    bounded_by_compensated_j2 = _state(joint_max_deg=(90.0, 9.0))

    prepared = prepare_count_move(request, bounded_by_compensated_j2)

    assert prepared.target_counts[:2] == (10000, 10000)
    _assert_rejected(
        request,
        _state(j2_comp_enabled=False, joint_max_deg=(90.0, 9.5)),
    )


@pytest.mark.parametrize(
    ("target_counts", "zeros", "count_signs"),
    [
        ((-10000, -10000, 0), (0, 0), (-1, -1)),
        ((-10000, 10000, 0), (0, 0), (-1, 1)),
    ],
    ids=["negative-counts-both-reversed", "negative-j1-count"],
)
def test_xy_candidate_accepts_negative_counts_with_valid_signs(
    target_counts: tuple[int, int, int],
    zeros: tuple[int, int],
    count_signs: tuple[int, int],
) -> None:
    prepared = prepare_count_move(
        _request(target_counts=target_counts),
        _state(zeros=zeros, count_signs=count_signs),
    )

    assert prepared.target_counts[:2] == target_counts[:2]


@pytest.mark.parametrize(
    ("target_counts", "joint_min_deg", "joint_max_deg"),
    [
        ((91000, 10000, 0), (-90.0, -90.0), (90.0, 90.0)),
        ((10000, 10000, 0), (11.0, -90.0), (90.0, 90.0)),
        ((10000, 0, 0), (-90.0, 0.0), (90.0, 90.0)),
    ],
    ids=["j1-above-max", "j1-below-min", "j2-below-min"],
)
def test_xy_candidate_outside_joint_limits_is_rejected(
    target_counts: tuple[int, int, int],
    joint_min_deg: tuple[float, float],
    joint_max_deg: tuple[float, float],
) -> None:
    _assert_rejected(
        _request(target_counts=target_counts),
        _state(joint_min_deg=joint_min_deg, joint_max_deg=joint_max_deg),
    )


@pytest.mark.parametrize(
    "state_changes",
    [
        {"counts_per_degree": (0.0, 1000.0)},
        {"counts_per_degree": (-1.0, 1000.0)},
        {"counts_per_degree": (float("inf"), 1000.0)},
        {"counts_per_degree": (1000.0, float("nan"))},
        {"count_signs": (0, 1)},
        {"count_signs": (1, -2)},
        {"comp_ratio": float("nan")},
        {"counts_per_degree": (1.0e-19, 1000.0)},
        {"comp_ratio": 1.0e19},
        {"joint_min_deg": (float("nan"), -90.0)},
        {"joint_max_deg": (90.0, float("inf"))},
        {"joint_min_deg": (1.0, -90.0), "joint_max_deg": (0.0, 90.0)},
        {"joint_min_deg": (-90.0, 10.0), "joint_max_deg": (90.0, 9.0)},
        {"z_min_count": 10, "z_max_count": 9},
    ],
    ids=[
        "zero-calibration",
        "negative-calibration",
        "infinite-j1-calibration",
        "nan-j2-calibration",
        "zero-sign",
        "invalid-sign",
        "non-finite-compensation",
        "counts-per-degree-below-safe-minimum",
        "compensation-ratio-above-safe-magnitude",
        "nan-joint-minimum",
        "infinite-joint-maximum",
        "unordered-j1-limits",
        "unordered-j2-limits",
        "unordered-z-limits",
    ],
)
def test_invalid_xy_calibration_or_joint_limits_are_rejected(
    state_changes: dict[str, object],
) -> None:
    _assert_rejected(_request(), _state(**state_changes))


@pytest.mark.parametrize("target", [-10000, 10000])
def test_z_count_bounds_are_inclusive(target: int) -> None:
    request = _request(
        axis_mask=4,
        target_counts=(0, 0, target),
        speed_rpm=(0, 0, 300),
    )

    assert prepare_count_move(request, _state()).target_counts[2] == target


@pytest.mark.parametrize("target", [-10001, 10001])
def test_z_count_outside_configured_bounds_is_rejected(target: int) -> None:
    request = _request(
        axis_mask=4,
        target_counts=(0, 0, target),
        speed_rpm=(0, 0, 300),
    )

    _assert_rejected(request, _state())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("plc_boot_id", 0),
        ("session_id", -1),
        ("run_id", UINT32_MAX + 1),
        ("step_visit_id", True),
        ("action_id", 1.0),
        ("dispatch_id", 0),
    ],
)
def test_action_ticket_rejects_nonpositive_non_uint32_and_boolean_ids(
    field: str, value: object
) -> None:
    with pytest.raises((TypeError, ValueError)):
        replace(_ticket(), **{field: value})


@pytest.mark.parametrize(
    ("request_changes", "state_changes"),
    [
        ({"axis_mask": True}, {}),
        ({"target_counts": (10000, 10000)}, {}),
        ({"target_counts": (10000, 10000, True)}, {}),
        ({"target_counts": (DINT_MAX + 1, 10000, 0)}, {}),
        ({"speed_rpm": (100, 200, True)}, {}),
        ({"speed_rpm": (100.0, 200, 0)}, {}),
        ({"acceleration": 10.0}, {}),
        ({"timeout_ms": "200"}, {}),
        ({}, {"actual_counts": (0, 0)}),
        ({}, {"actual_counts": (0, DINT_MIN - 1, 0)}),
        ({}, {"online_mask": True}),
        ({}, {"homed_mask": 0x10000}),
        ({}, {"released_mask": -1}),
        ({}, {"position_age_ms": (True, 1, 1)}),
        ({}, {"zeros": (0,)}),
        ({}, {"counts_per_degree": (1000, 1000.0)}),
        ({}, {"count_signs": (True, 1)}),
        ({}, {"j2_comp_enabled": 1}),
        ({}, {"z_min_count": DINT_MIN - 1}),
        ({}, {"z_max_count": DINT_MAX + 1}),
    ],
    ids=[
        "boolean-mask",
        "short-target-tuple",
        "boolean-count",
        "count-above-dint",
        "boolean-speed",
        "float-speed",
        "float-acceleration",
        "string-timeout",
        "short-actual-count-tuple",
        "actual-count-below-dint",
        "boolean-word-mask",
        "word-mask-above-range",
        "negative-word-mask",
        "boolean-age",
        "short-zero-tuple",
        "integer-calibration-not-float",
        "boolean-sign",
        "non-boolean-compensation-flag",
        "z-minimum-below-dint",
        "z-maximum-above-dint",
    ],
)
def test_malformed_request_or_state_types_and_ranges_are_rejected(
    request_changes: dict[str, object], state_changes: dict[str, object]
) -> None:
    request = _request()
    state = _state()
    try:
        request = replace(request, **request_changes)
        state = replace(state, **state_changes)
    except (TypeError, ValueError):
        return

    with pytest.raises(CountMoveRejected) as exc_info:
        prepare_count_move(request, state)
    assert str(exc_info.value).strip()


def test_dint_negative_and_positive_boundaries_are_preserved_for_z_normalization() -> None:
    request = _request(axis_mask=4, target_counts=(0, 0, DINT_MIN), speed_rpm=(0, 0, 1))
    state = _state(
        actual_counts=(DINT_MAX, DINT_MIN, DINT_MAX),
        z_min_count=DINT_MIN,
        z_max_count=DINT_MAX,
    )

    prepared = prepare_count_move(request, state)

    assert prepared.target_counts == (DINT_MAX, DINT_MIN, DINT_MIN)


def test_safe_numerical_bounds_are_inclusive_without_overflowing_xy_arithmetic() -> None:
    request = _request(target_counts=(10000, 10000, 0))
    state = _state(
        zeros=(10000, 10000),
        counts_per_degree=(1.0e-18, 1.0e-18),
        comp_ratio=1.0e18,
    )

    prepared = prepare_count_move(request, state)

    assert prepared.target_counts[:2] == (10000, 10000)


@pytest.mark.parametrize(
    ("counts_per_degree", "comp_ratio"),
    [
        ((math.nextafter(1.0e-18, 0.0), 1.0e-18), 1.0e18),
        ((1.0e-18, 1.0e-18), math.nextafter(1.0e18, math.inf)),
    ],
    ids=["denominator-next-below-minimum", "ratio-next-above-maximum"],
)
def test_safe_numerical_bounds_reject_immediately_outside_values(
    counts_per_degree: tuple[float, float], comp_ratio: float
) -> None:
    _assert_rejected(
        _request(),
        _state(counts_per_degree=counts_per_degree, comp_ratio=comp_ratio),
    )


def test_z_request_preserves_reference_calibration_validation_policy() -> None:
    request = _request(
        axis_mask=4,
        target_counts=(0, 0, 4000),
        speed_rpm=(0, 0, 300),
    )

    _assert_rejected(request, _state(counts_per_degree=(1.0e-19, 1000.0)))


def test_preparation_is_immutable_preserves_ticket_and_allocates_no_identity() -> None:
    request = _request()
    state = _state()
    original_request = replace(request)
    original_state = replace(state)

    first = prepare_count_move(request, state)
    second = prepare_count_move(request, state)

    assert first == second
    assert first.ticket is request.ticket
    assert first.ticket == request.ticket
    assert first.ticket.run_id == request.ticket.run_id
    assert first.ticket.step_visit_id == request.ticket.step_visit_id
    assert first.ticket.action_id == request.ticket.action_id
    assert first.ticket.dispatch_id == request.ticket.dispatch_id
    assert request == original_request
    assert state == original_state
    assert not hasattr(first, "sequence")
    with pytest.raises(FrozenInstanceError):
        first.timeout_ms = 1
    with pytest.raises(FrozenInstanceError):
        state.stop_latched = True

