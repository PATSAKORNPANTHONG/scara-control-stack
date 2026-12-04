from __future__ import annotations

import copy
import json
import math
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.fingerprints import calibration_fingerprint, calibration_words
from scara_studio.installation_profile import build_installation_profile
from scara_studio.live_monitor import LiveStatus
from scara_studio.profile_preview import (
    PREVIEW_ADVISORY_LABEL,
    evaluate_profile_preview,
)
from scara_studio.protocol import (
    CalibrationProfileSnapshot,
    ControlResult,
    RuntimeSnapshot,
)

NOW = 100.0


def _config(**overrides):
    values = {
        "link1_cm": 10.0,
        "link2_cm": 10.0,
        "motor_counts_per_rev": 1000,
        "gear_j1": 1.0,
        "gear_j2": 1.0,
        "zero_j1_count": 0,
        "zero_j2_count": 0,
        "j1_count_sign": 1,
        "j2_count_sign": 1,
        "j1_min_deg": -180.0,
        "j1_max_deg": 180.0,
        "j2_min_deg": -180.0,
        "j2_max_deg": 180.0,
        "j2_comp_enabled": False,
        "j1_comp_reference_count": 1,
        "j2_compensation_count": 0,
        "z_pitch_mm": 10.0,
        "z_gear": 1.0,
        "z_zero_count": 1000,
        "z_count_sign": 1,
        "z_min_count": 0,
        "z_max_count": 2000,
        "home_offset_counts": [0, 0, 0],
        "synchronized_arrival": False,
    }
    values.update(overrides)
    return values


def _profile(config=None):
    source = config or _config()
    vector = calibration_words(source)
    fingerprint = calibration_fingerprint(source)
    snapshot = CalibrationProfileSnapshot(
        generation=2,
        boot_id=55,
        calibration_fingerprint=fingerprint,
        calibration_words=vector,
    )
    return build_installation_profile(
        snapshot,
        machine_id="SCARA-LAB-01",
        captured_at_utc="2026-10-09T00:00:00Z",
    )


def _document():
    example = Path(__file__).resolve().parents[1] / "src" / "scara_studio" / "data" / "example.simulation.json"
    return json.loads(example.read_text(encoding="utf-8"))


def _one_move(*, x=100.0, y=0.0, z=0.0, axes="xy", elbow="auto"):
    document = _document()
    document["points"] = [
        {
            "id": "target",
            "name": "Target",
            "pose_mm": {"x": x, "y": y, "z": z},
            "provenance": {"source": "simulation", "calibration_fingerprint": None},
        }
    ]
    document["blocks"] = [
        {
            "id": "move-target",
            "type": "move_point",
            "point_id": "target",
            "axes": axes,
            "speed_rpm": 60,
            "acceleration": 100,
            "elbow": elbow,
            "timeout_ms": 60000,
        }
    ]
    return document


def _status(profile=None):
    fingerprint = int(profile["calibration"]["fingerprint"], 16) if profile else 0x12345678
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=55,
        session_id=77,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=3,
        active_crc32=0xAABBCCDD,
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=4,
        boot_id=55,
        session_id=77,
        run_id=0,
        program_revision=3,
        image_crc32=0xAABBCCDD,
        program_state=0,
        action_phase=0,
        active_pc=0xFFFF,
        instruction_count=0,
        source_ordinal=0,
        occurrence_ordinal=0,
        action_id=0,
        last_completed_pc=0xFFFF,
        last_action_result=0,
        completed_action_id=0,
        error=0,
        controller_reject_reason=0,
        controller_fault_word=0,
        command_owner=0,
        elapsed_run_ms=0,
        elapsed_action_ms=0,
        heartbeat_age_ms=0,
        pose_um=(0, 0, 0),
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=1000,
    )
    timestamp = NOW - 0.1
    return LiveStatus(
        control,
        runtime,
        received_monotonic_s=timestamp,
        generation_changed_monotonic_s=timestamp,
        control_generation_changed_monotonic_s=timestamp,
    )


def _evaluate(document=None, *, profile=None, status=None, now=NOW):
    profile = profile or _profile()
    return evaluate_profile_preview(
        profile,
        status or _status(profile),
        _one_move() if document is None else document,
        now,
    )


def _st_branch_reference(x_mm, y_mm, link1_mm, link2_mm):
    """Test oracle following the controller's explicit ATAN quadrant branches."""
    cos_j2 = (x_mm * x_mm + y_mm * y_mm - link1_mm**2 - link2_mm**2) / (
        2.0 * link1_mm * link2_mm
    )
    sin_magnitude = math.sqrt(max(0.0, 1.0 - cos_j2 * cos_j2))
    if x_mm > 0:
        target_angle = math.atan(y_mm / x_mm)
    elif x_mm < 0:
        if y_mm >= 0:
            target_angle = math.atan(y_mm / x_mm) + math.pi
        else:
            target_angle = math.atan(y_mm / x_mm) - math.pi
    elif y_mm > 0:
        target_angle = math.pi / 2.0
    elif y_mm < 0:
        target_angle = -math.pi / 2.0
    else:
        target_angle = 0.0

    result = {}
    for name, sin_j2 in (("up", sin_magnitude), ("down", -sin_magnitude)):
        if cos_j2 > 0:
            standard_j2 = math.atan(sin_j2 / cos_j2)
        elif sin_j2 >= 0:
            standard_j2 = math.atan(sin_j2 / cos_j2) + math.pi
        else:
            standard_j2 = math.atan(sin_j2 / cos_j2) - math.pi

        temp_a = link2_mm * sin_j2
        temp_b = link1_mm + link2_mm * cos_j2
        if temp_b > 0:
            link_angle = math.atan(temp_a / temp_b)
        elif temp_b < 0:
            if temp_a >= 0:
                link_angle = math.atan(temp_a / temp_b) + math.pi
            else:
                link_angle = math.atan(temp_a / temp_b) - math.pi
        elif temp_a >= 0:
            link_angle = math.pi / 2.0
        else:
            link_angle = -math.pi / 2.0
        result[name] = (
            90.0 - math.degrees(target_angle - link_angle),
            -math.degrees(standard_j2),
        )
    return result


def test_matching_fresh_profile_checks_xy_target_and_never_authorizes_motion():
    report = _evaluate()

    assert report.status == "ready"
    assert len(report.checks) == 1
    assert report.checks[0].node_id == "move-target"
    assert report.checks[0].target_kind == "xy"
    assert report.checks[0].within_limits
    assert report.issues == ()
    assert report.motion_authorized is False
    assert report.advisory_label == PREVIEW_ADVISORY_LABEL
    assert "tool map not commissioned" in report.checks[0].detail


def test_reachable_target_is_rejected_when_both_inverse_kinematic_branches_violate_limits():
    profile = _profile(_config(j1_min_deg=-10, j1_max_deg=10, j2_min_deg=-10, j2_max_deg=10))

    report = _evaluate(profile=profile)

    assert report.status == "ready"
    assert len(report.checks) == 1
    assert not report.checks[0].within_limits
    assert report.issues == report.checks
    assert "joint limits" in report.checks[0].detail


def test_out_of_reach_xy_target_is_reported_as_an_issue():
    report = _evaluate(_one_move(x=201.0, y=0.0))

    assert report.status == "ready"
    assert not report.checks[0].within_limits
    assert "outside the two-link workspace" in report.checks[0].detail


def test_exact_zero_cosine_is_unresolved_controller_singularity_not_unreachable():
    # 3-4-5 right triangle: (50² - 30² - 40²) / (2·30·40) == 0.
    profile = _profile(_config(link1_cm=3.0, link2_cm=4.0))

    report = _evaluate(_one_move(x=50.0, y=0.0), profile=profile)

    assert report.status == "ready"
    assert len(report.checks) == 1
    assert not report.checks[0].within_limits
    assert "controller IK singularity" in report.checks[0].detail
    assert "CosJ2 == 0" in report.checks[0].detail
    assert "outside the two-link workspace" not in report.checks[0].detail


@pytest.mark.parametrize("cos_j2_target", [-1e-5, 1e-5])
@pytest.mark.parametrize("elbow", ["up", "down"])
def test_near_zero_cosine_angles_match_explicit_controller_quadrants(cos_j2_target, elbow):
    profile = _profile(_config(link1_cm=3.0, link2_cm=4.0))
    x_mm = math.sqrt(50.0**2 + (2.0 * 30.0 * 40.0 * cos_j2_target))
    reference = _st_branch_reference(x_mm, 0.0, 30.0, 40.0)[elbow]
    report = _evaluate(_one_move(x=x_mm, y=0.0, elbow=elbow), profile=profile)

    expected = f"{elbow} elbow gives J1={reference[0]:.3f}°, J2={reference[1]:.3f}°"
    assert report.status == "ready"
    assert report.checks[0].within_limits
    assert expected in report.checks[0].detail


@pytest.mark.parametrize("elbow", ["up", "down"])
def test_equal_link_folded_pose_uses_codesys_positive_pi_over_two_fallback(elbow):
    profile = _profile(
        _config(
            j1_min_deg=179.9,
            j1_max_deg=180.0,
            j2_min_deg=-180.0,
            j2_max_deg=-179.9,
        )
    )

    report = _evaluate(_one_move(x=0.0, y=0.0, elbow=elbow), profile=profile)

    assert report.checks[0].within_limits
    assert f"{elbow} elbow gives J1=180.000°, J2=-180.000°" in report.checks[0].detail


@pytest.mark.parametrize(
    ("elbow", "joint_limits", "expected"),
    [
        ("up", (140, 160, -130, -110), True),
        ("down", (140, 160, -130, -110), False),
        ("auto", (140, 160, -130, -110), True),
        ("down", (20, 40, 110, 130), True),
        ("up", (20, 40, 110, 130), False),
    ],
)
def test_requested_elbow_branch_is_checked_with_codesys_angle_convention(elbow, joint_limits, expected):
    j1_min, j1_max, j2_min, j2_max = joint_limits
    profile = _profile(
        _config(
            j1_min_deg=j1_min,
            j1_max_deg=j1_max,
            j2_min_deg=j2_min,
            j2_max_deg=j2_max,
        )
    )

    report = _evaluate(_one_move(elbow=elbow), profile=profile)

    assert report.checks[0].within_limits is expected


def test_move_z_and_xyz_point_check_inclusive_retained_count_boundaries():
    document = _one_move(axes="xyz", z=10.0)
    document["blocks"].append(
        {"id": "move-z", "type": "move_z", "z_mm": -10.0, "speed_rpm": 60, "acceleration": 100, "timeout_ms": 60000}
    )

    report = _evaluate(document)

    z_checks = [check for check in report.checks if check.target_kind == "z"]
    assert [(check.node_id, check.within_limits) for check in z_checks] == [
        ("move-target", True),
        ("move-z", True),
    ]
    assert all("2000.000" in check.detail or "0.000" in check.detail for check in z_checks)


def test_xyz_point_and_move_z_count_range_violations_are_reported():
    document = _one_move(axes="xyz", z=10.01)
    document["blocks"].append(
        {"id": "move-z", "type": "move_z", "z_mm": -10.01, "speed_rpm": 60, "acceleration": 100, "timeout_ms": 60000}
    )

    report = _evaluate(document)

    z_checks = [check for check in report.checks if check.target_kind == "z"]
    assert len(z_checks) == 2
    assert all(not check.within_limits for check in z_checks)
    assert report.issues == tuple(z_checks)


@pytest.mark.parametrize(
    ("status_change", "expected"),
    [
        (lambda base: replace(base, received_monotonic_s=NOW - 2), "status_stale"),
        (lambda base: replace(base, generation_changed_monotonic_s=NOW - 2), "snapshot_stale"),
        (lambda base: replace(base, control_generation_changed_monotonic_s=NOW - 2), "snapshot_stale"),
        (lambda base: replace(base, control_generation_changed_monotonic_s=None), "snapshot_stale"),
        (lambda base: replace(base, control=replace(base.control, snapshot_generation=None)), "snapshot_incoherent"),
        (lambda base: replace(base, runtime=replace(base.runtime, generation=3)), "snapshot_incoherent"),
        (lambda base: replace(base, runtime=replace(base.runtime, boot_id=56)), "identity_mismatch"),
        (lambda base: replace(base, runtime=replace(base.runtime, calibration_fingerprint=0)), "fingerprint_mismatch"),
        (lambda base: replace(base, control=replace(base.control, calibration_fingerprint=0)), "fingerprint_mismatch"),
    ],
)
def test_invalid_freshness_sequence_identity_or_fingerprint_returns_no_checks(status_change, expected):
    profile = _profile()

    report = _evaluate(status=status_change(_status(profile)))

    assert report.status == expected
    assert report.checks == ()
    assert report.issues == ()
    assert report.motion_authorized is False


def test_control_runtime_fingerprint_must_both_exactly_match_profile():
    profile = _profile()
    base = _status(profile)
    status = replace(
        base,
        runtime=replace(base.runtime, calibration_fingerprint=base.runtime.calibration_fingerprint ^ 1),
    )

    report = _evaluate(status=status)

    assert report.status == "fingerprint_mismatch"
    assert report.checks == ()


def test_malformed_profile_or_document_fails_closed_without_partial_checks():
    malformed_profile = _profile()
    malformed_profile["tool_configuration"]["status"] = "commissioned"
    bad_profile_report = evaluate_profile_preview(malformed_profile, _status(), _one_move(), NOW)

    malformed_document = _one_move()
    del malformed_document["blocks"][0]["elbow"]
    bad_document_report = _evaluate(malformed_document)

    assert bad_profile_report.status == "profile_invalid"
    assert bad_profile_report.checks == ()
    assert bad_document_report.status == "profile_invalid"
    assert bad_document_report.checks == ()
    assert bad_document_report.issues == ()


def test_missing_profile_or_status_has_explicit_unavailable_status():
    document = _one_move()

    no_profile = evaluate_profile_preview(None, _status(), document, NOW)
    no_status = evaluate_profile_preview(_profile(), None, document, NOW)

    assert no_profile.status == "profile_missing"
    assert no_profile.checks == ()
    assert no_status.status == "status_missing"
    assert no_status.checks == ()


def test_malformed_or_impossible_monotonic_samples_fail_closed():
    profile = _profile()
    base = _status(profile)
    malformed_clock = replace(base, received_monotonic_s=10**10000)
    future_generation = replace(
        base,
        control_generation_changed_monotonic_s=base.received_monotonic_s + 0.01,
    )

    assert _evaluate(status=malformed_clock).status == "status_stale"
    assert _evaluate(status=future_generation).status == "snapshot_incoherent"


def test_nested_repeat_children_are_walked_without_mutating_machine_binding():
    document = _document()
    document["machine_binding"] = {
        "machine_id": "bound-for-preview-test",
        "calibration_fingerprint": _profile()["calibration"]["fingerprint"],
        "tool_fingerprint": "00000000",
        "verified_at": "2026-10-09T00:00:00Z",
    }
    original_binding = copy.deepcopy(document["machine_binding"])
    original = document["blocks"]
    document["blocks"] = [{"id": "outer-repeat", "type": "repeat", "count": 2, "children": original}]

    report = _evaluate(document)

    assert report.status == "ready"
    assert {check.node_id for check in report.checks} >= {
        "move_above_pick",
        "move_above_place",
        "lower_to_pick",
        "lower_to_place",
    }
    assert document["machine_binding"] == original_binding
    assert report.motion_authorized is False

