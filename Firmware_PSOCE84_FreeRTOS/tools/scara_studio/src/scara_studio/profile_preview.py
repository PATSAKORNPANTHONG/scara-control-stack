"""Read-only, profile-gated kinematic and range advisory for program targets.

This module never binds a document or sends commands. A ready report only says
that the listed targets fit the locally decoded retained geometry and ranges;
it is not commissioning evidence or authorization to move a robot.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from .domain import ProgramDocument, validate_project
from .installation_profile import validate_installation_profile
from .live_monitor import LiveStatus
from .models import TypedProgramDocument
from .protocol import ControlResult, RuntimeSnapshot

PREVIEW_ADVISORY_LABEL = "Local kinematic/range advisory only; tool map not commissioned."
_DEFAULT_MAX_STATUS_AGE_MS = 1500
_U32_MAX = 0xFFFF_FFFF


@dataclass(frozen=True)
class ProfileTargetCheck:
    """One local XY kinematic or Z count-range result for a source node."""

    node_id: str
    target_kind: Literal["xy", "z"]
    within_limits: bool
    detail: str


@dataclass(frozen=True)
class ProfilePreviewReport:
    """Profile-match state and local-only target checks; never grants motion."""

    status: str
    fingerprint: str | None
    checks: tuple[ProfileTargetCheck, ...]
    issues: tuple[ProfileTargetCheck, ...]
    motion_authorized: bool = field(default=False, init=False)

    @property
    def advisory_label(self) -> str:
        """UI-ready statement of the limits and commissioning status."""

        return PREVIEW_ADVISORY_LABEL


def _unavailable(status: str, fingerprint: str | None = None) -> ProfilePreviewReport:
    return ProfilePreviewReport(status, fingerprint, (), ())


def _valid_generation(value: object) -> bool:
    return (
        type(value) is int
        and 2 <= value <= 0xFFFF_FFFE
        and value % 2 == 0
    )


def _valid_u32(value: object, *, nonzero: bool = False) -> bool:
    return (
        type(value) is int
        and (not nonzero or value != 0)
        and 0 <= value <= _U32_MAX
    )


def _finite_float(value: object) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) else None


def _sample_is_fresh(timestamp: object, now: float, limit_s: float) -> bool:
    sample_time = _finite_float(timestamp)
    return sample_time is not None and sample_time <= now and now - sample_time <= limit_s


def _validate_status(status: object, now: float, max_age_ms: object) -> str | None:
    """Return the first unavailable status, or None for a coherent fresh pair."""

    if not isinstance(status, LiveStatus):
        return "snapshot_incoherent"
    now_value = _finite_float(now)
    age_limit_ms = _finite_float(max_age_ms)
    if now_value is None or age_limit_ms is None or age_limit_ms < 0:
        return "status_stale"
    age_limit_s = age_limit_ms / 1000.0

    if not _sample_is_fresh(status.received_monotonic_s, now_value, age_limit_s):
        return "status_stale"
    # Compatibility fallbacks in LiveStatus.snapshot_age_ms intentionally use
    # transport receive time. A profile preview requires observed generation
    # timestamps for both independent PLC windows, so unknown ages fail closed.
    if status.generation_changed_monotonic_s is None:
        return "snapshot_stale"
    if status.control_generation_changed_monotonic_s is None:
        return "snapshot_stale"
    received_at = _finite_float(status.received_monotonic_s)
    runtime_changed_at = _finite_float(status.generation_changed_monotonic_s)
    control_changed_at = _finite_float(status.control_generation_changed_monotonic_s)
    if runtime_changed_at is None or control_changed_at is None:
        return "snapshot_stale"
    if runtime_changed_at > received_at or control_changed_at > received_at:
        return "snapshot_incoherent"
    if not _sample_is_fresh(runtime_changed_at, now_value, age_limit_s):
        return "snapshot_stale"
    if not _sample_is_fresh(control_changed_at, now_value, age_limit_s):
        return "snapshot_stale"

    control, runtime = status.control, status.runtime
    if not isinstance(control, ControlResult) or not isinstance(runtime, RuntimeSnapshot):
        return "snapshot_incoherent"
    if not _valid_generation(control.snapshot_generation) or not _valid_generation(runtime.generation):
        return "snapshot_incoherent"
    if (
        not _valid_u32(control.boot_id, nonzero=True)
        or not _valid_u32(runtime.boot_id, nonzero=True)
        or not _valid_u32(control.session_id)
        or not _valid_u32(runtime.session_id)
        or not _valid_u32(control.active_revision)
        or not _valid_u32(runtime.program_revision)
        or not _valid_u32(control.active_crc32)
        or not _valid_u32(runtime.image_crc32)
    ):
        return "snapshot_incoherent"
    if (
        control.boot_id != runtime.boot_id
        or control.session_id != runtime.session_id
        or control.active_revision != runtime.program_revision
        or control.active_crc32 != runtime.image_crc32
    ):
        return "identity_mismatch"
    return None


def _validated_document(document: object) -> ProgramDocument:
    if isinstance(document, ProgramDocument):
        raw = document.copy_data()
    elif isinstance(document, TypedProgramDocument):
        raw = document.to_mapping()
    elif isinstance(document, Mapping):
        raw = dict(document)
    else:
        raise TypeError("program document must be a project mapping")
    # Offline validation checks the full schema, referenced points, repeat
    # nesting, and IDs without requiring or changing a live machine binding.
    return validate_project(raw, for_live=False)


def _walk_nodes(nodes: list[dict[str, object]]):
    for node in nodes:
        yield node
        if node["type"] == "repeat":
            children = node["children"]
            assert isinstance(children, list)
            yield from _walk_nodes(children)


def _source_target_angle(y_value: float, x_value: float) -> float:
    """Port the controller's explicit ATAN quadrant handling for TargetAngleRad."""

    if x_value > 0.0:
        return math.atan(y_value / x_value)
    if x_value < 0.0:
        if y_value >= 0.0:
            return math.atan(y_value / x_value) + math.pi
        return math.atan(y_value / x_value) - math.pi
    if y_value > 0.0:
        return math.pi / 2.0
    if y_value < 0.0:
        return -math.pi / 2.0
    return 0.0


def _source_j2_angle(sin_j2: float, cos_j2: float) -> float:
    """Port the controller's signed ATAN ratio branch; caller excludes cos == 0."""

    ratio_angle = math.atan(sin_j2 / cos_j2)
    if cos_j2 > 0.0:
        return ratio_angle
    if sin_j2 >= 0.0:
        return ratio_angle + math.pi
    return ratio_angle - math.pi


def _source_link_angle(temp_a: float, temp_b: float) -> float:
    """Port the controller's link-angle quadrant branches, including zero fallback."""

    if temp_b > 0.0:
        return math.atan(temp_a / temp_b)
    if temp_b < 0.0:
        if temp_a >= 0.0:
            return math.atan(temp_a / temp_b) + math.pi
        return math.atan(temp_a / temp_b) - math.pi
    if temp_a >= 0.0:
        return math.pi / 2.0
    return -math.pi / 2.0


def _branch_angles(
    x_mm: float,
    y_mm: float,
    link1_mm: float,
    link2_mm: float,
) -> tuple[dict[str, tuple[float, float]] | None, bool]:
    """Return branches and singularity state; None branches means unreachable."""

    radius_squared = x_mm * x_mm + y_mm * y_mm
    cos_j2 = (radius_squared - link1_mm * link1_mm - link2_mm * link2_mm) / (
        2.0 * link1_mm * link2_mm
    )
    # FB_PSoC_E84_SCARA.st tests ABS(CosJ2) <= 1 before clamping it.
    if not math.isfinite(cos_j2) or abs(cos_j2) > 1.0:
        return None, False
    cos_j2 = min(1.0, max(-1.0, cos_j2))
    # The PLC's quadrant implementation divides by CosJ2. Its result is
    # undefined at exactly zero, so a preview must not substitute atan2's
    # well-defined +/-90 degree result and claim a branch is in range.
    if cos_j2 == 0.0:
        return None, True
    sin_magnitude = math.sqrt(max(0.0, 1.0 - cos_j2 * cos_j2))
    target_angle = _source_target_angle(y_mm, x_mm)
    branches: dict[str, tuple[float, float]] = {}
    for name, sin_j2 in (("up", sin_magnitude), ("down", -sin_magnitude)):
        standard_j2 = _source_j2_angle(sin_j2, cos_j2)
        temp_a = link2_mm * sin_j2
        temp_b = link1_mm + (link2_mm * cos_j2)
        link_angle = _source_link_angle(temp_a, temp_b)
        j1_deg = 90.0 - math.degrees(target_angle - link_angle)
        j2_deg = -math.degrees(standard_j2)
        branches[name] = (j1_deg, j2_deg)
    return branches, False


def _xy_check(node: Mapping[str, object], point: Mapping[str, object], config: Mapping[str, object]) -> ProfileTargetCheck:
    node_id = node["id"]
    pose = point["pose_mm"]
    assert isinstance(node_id, str) and isinstance(pose, Mapping)
    x_mm, y_mm = float(pose["x"]), float(pose["y"])
    link1_mm = float(config["link1_cm"]) * 10.0
    link2_mm = float(config["link2_cm"]) * 10.0
    branches, controller_singularity = _branch_angles(x_mm, y_mm, link1_mm, link2_mm)
    label = PREVIEW_ADVISORY_LABEL
    if controller_singularity:
        return ProfileTargetCheck(
            node_id,
            "xy",
            False,
            f"{label} Local classification is unavailable at a controller IK singularity "
            "(CosJ2 == 0).",
        )
    if branches is None:
        return ProfileTargetCheck(
            node_id,
            "xy",
            False,
            f"{label} Target ({x_mm:g}, {y_mm:g}) mm is outside the two-link workspace.",
        )

    j1_min, j1_max = float(config["j1_min_deg"]), float(config["j1_max_deg"])
    j2_min, j2_max = float(config["j2_min_deg"]), float(config["j2_max_deg"])

    def within(branch: tuple[float, float]) -> bool:
        j1, j2 = branch
        return j1_min <= j1 <= j1_max and j2_min <= j2 <= j2_max

    elbow = node["elbow"]
    if elbow == "auto":
        valid_names = tuple(name for name, candidate in branches.items() if within(candidate))
        allowed = bool(valid_names)
        if allowed:
            summary = "auto elbow has an in-limit branch: " + ", ".join(valid_names)
        else:
            summary = "neither auto elbow branch satisfies both retained joint limits"
    else:
        candidate = branches[str(elbow)]
        allowed = within(candidate)
        j1, j2 = candidate
        summary = (
            f"{elbow} elbow gives J1={j1:.3f}°, J2={j2:.3f}°; "
            f"limits are J1=[{j1_min:g}, {j1_max:g}]°, J2=[{j2_min:g}, {j2_max:g}]°"
        )
    return ProfileTargetCheck(node_id, "xy", allowed, f"{label} {summary}.")


def _z_check(node_id: str, z_mm: float, config: Mapping[str, object]) -> ProfileTargetCheck:
    counts_per_mm = (
        float(config["motor_counts_per_rev"])
        * float(config["z_gear"])
        / float(config["z_pitch_mm"])
    )
    target_count = (
        float(config["z_zero_count"])
        + z_mm * counts_per_mm * int(config["z_count_sign"])
    )
    min_count, max_count = int(config["z_min_count"]), int(config["z_max_count"])
    # Comparing the unrounded count is conservative around the PLC's
    # LREAL_TO_DINT conversion and cannot admit a target outside the retained
    # count envelope due to rounding.
    allowed = math.isfinite(target_count) and min_count <= target_count <= max_count
    return ProfileTargetCheck(
        node_id,
        "z",
        allowed,
        f"{PREVIEW_ADVISORY_LABEL} Z={z_mm:g} mm maps to {target_count:.3f} counts; "
        f"retained range is [{min_count}, {max_count}].",
    )


def evaluate_profile_preview(
    profile: Mapping[str, object] | None,
    status: LiveStatus | None,
    document: object,
    now_monotonic_s: float,
    *,
    max_status_age_ms: float = _DEFAULT_MAX_STATUS_AGE_MS,
) -> ProfilePreviewReport:
    """Check all move targets only when a fresh coherent PLC pair matches profile.

    ``ready`` means inputs passed the profile/status gates. Individual checks
    still carry their own ``within_limits`` results. Every outcome is read-only
    and ``motion_authorized`` is structurally fixed to False.
    """

    if profile is None:
        return _unavailable("profile_missing")
    try:
        validated_profile = validate_installation_profile(profile)
        validated_document = _validated_document(document)
    except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
        # Invalid external mappings/documents must produce no checks.
        return _unavailable("profile_invalid")

    fingerprint = validated_profile["calibration"]["fingerprint"]
    assert isinstance(fingerprint, str)
    if status is None:
        return _unavailable("status_missing", fingerprint)
    unavailable = _validate_status(status, now_monotonic_s, max_status_age_ms)
    if unavailable is not None:
        return _unavailable(unavailable, fingerprint)

    assert status is not None
    control, runtime = status.control, status.runtime
    fingerprint_value = int(fingerprint, 16)
    if (
        fingerprint_value == 0
        or not _valid_u32(control.calibration_fingerprint, nonzero=True)
        or not _valid_u32(runtime.calibration_fingerprint, nonzero=True)
        or control.calibration_fingerprint != fingerprint_value
        or runtime.calibration_fingerprint != fingerprint_value
    ):
        return _unavailable("fingerprint_mismatch", fingerprint)

    config = validated_profile["calibration"]["parameters"]
    assert isinstance(config, Mapping)
    points = {point["id"]: point for point in validated_document.data["points"]}
    checks: list[ProfileTargetCheck] = []
    for node in _walk_nodes(validated_document.data["blocks"]):
        kind = node["type"]
        node_id = node["id"]
        assert isinstance(kind, str) and isinstance(node_id, str)
        if kind == "move_point":
            point = points[node["point_id"]]
            checks.append(_xy_check(node, point, config))
            if node["axes"] == "xyz":
                pose = point["pose_mm"]
                checks.append(_z_check(node_id, float(pose["z"]), config))
        elif kind == "move_z":
            checks.append(_z_check(node_id, float(node["z_mm"]), config))

    result_checks = tuple(checks)
    issues = tuple(check for check in result_checks if not check.within_limits)
    return ProfilePreviewReport("ready", fingerprint, result_checks, issues)
