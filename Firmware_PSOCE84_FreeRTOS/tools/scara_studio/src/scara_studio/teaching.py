"""Fail-closed capture of teach points from a coherent read-only PLC snapshot."""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime

from .live_monitor import LiveStatus
from .psoc_direct import DirectPsocSnapshot, FEEDBACK_MAX_AGE_MS
from .protocol import (
    MOTION_FEEDBACK_MAX_AGE_MS,
    RUNTIME_FLAG_FEEDBACK_FRESH,
    RUNTIME_FLAG_POSE_VALID,
)


class TeachCaptureError(ValueError):
    """The latest PLC sample is not suitable for teaching a point."""


def direct_teach_capture_block_reason(
    snapshot: DirectPsocSnapshot | None,
    *,
    now_monotonic_s: float,
    connected: bool,
) -> str | None:
    """Return why a Direct PSoC encoder snapshot cannot be taught safely."""
    if not connected:
        return "A Direct PSoC connection is required to teach encoder counts."
    if snapshot is None:
        return "No Direct PSoC snapshot is available."
    if not math.isfinite(now_monotonic_s):
        return "Direct PSoC snapshot timestamp is invalid."

    received_age_ms = snapshot.received_elapsed_ms(now_monotonic_s)
    if received_age_ms is None or received_age_ms >= FEEDBACK_MAX_AGE_MS:
        return "Direct PSoC snapshot is stale."
    if not snapshot.map_supported:
        return "A fresh supported Direct PSoC map snapshot is required."
    if not snapshot.input_word_fresh(80, now_monotonic_s):
        return "Direct PSoC map version sample is stale."
    if not snapshot.input_word_fresh(99, now_monotonic_s):
        return "Drive online status is stale."
    if snapshot.words[99] == 0xFFFF:
        return "Drive online status is unknown."
    if snapshot.online_mask & 0b111 != 0b111:
        return "All three drives must be online before teaching encoder counts."

    position_age_ms = snapshot.effective_source_age_ms(120, now_monotonic_s)
    if position_age_ms is None or position_age_ms >= FEEDBACK_MAX_AGE_MS:
        return "Position age is stale or unknown."
    if not all(snapshot.input_word_fresh(offset, now_monotonic_s) for offset in range(100, 106)):
        return "One or more encoder positions are not fresh."

    words = snapshot.words
    for axis in range(3):
        label = f"J{axis + 1}"
        status_offset = 106 + axis
        status_age_offset = 91 + axis
        if not snapshot.input_word_fresh(status_offset, now_monotonic_s):
            return f"{label} drive status is stale."
        if words[status_offset] == 0xFFFF:
            return f"{label} drive status is unknown."
        status_age_ms = snapshot.effective_source_age_ms(status_age_offset, now_monotonic_s)
        if status_age_ms is None or status_age_ms >= FEEDBACK_MAX_AGE_MS:
            return f"{label} status age is stale or unknown."
        if not snapshot.motion_fresh(axis, now_monotonic_s):
            return f"{label} encoder position or online status is stale."
    return None


def capture_direct_teach_point(
    snapshot: DirectPsocSnapshot | None,
    name: str,
    *,
    now_monotonic_s: float,
    connected: bool,
    point_id: str | None = None,
    captured_at: str | None = None,
) -> dict:
    """Capture signed J1/J2/J3 counts without Cartesian conversion or commands."""
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 80:
        raise TeachCaptureError("Point name must contain 1..80 characters.")
    reason = direct_teach_capture_block_reason(
        snapshot,
        now_monotonic_s=now_monotonic_s,
        connected=connected,
    )
    if reason:
        raise TeachCaptureError(reason)
    assert snapshot is not None
    counts = list(snapshot.actual_counts)
    timestamp = captured_at or datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {
        "id": point_id or uuid.uuid4().hex[:12],
        "name": clean_name,
        "encoder_counts": counts,
        "provenance": {
            "source": "teach",
            "calibration_fingerprint": None,
            "captured_at": timestamp,
            "actual_counts": list(counts),
        },
    }


def teach_capture_block_reason(
    status: LiveStatus | None,
    *,
    now_monotonic_s: float,
    max_snapshot_age_ms: int = 1500,
    max_feedback_age_ms: int = MOTION_FEEDBACK_MAX_AGE_MS,
) -> str | None:
    """Return why capture is unsafe, or ``None`` when the pose is usable."""
    if status is None:
        return "Connect to the read-only PLC monitor first."
    snapshot_timestamp = status.snapshot_timestamp_monotonic_s
    if not math.isfinite(now_monotonic_s) or not math.isfinite(snapshot_timestamp):
        return "Snapshot timestamp is invalid."
    age_ms = status.snapshot_age_ms(now_monotonic_s)
    if age_ms < 0 or age_ms > max_snapshot_age_ms:
        return f"PLC snapshot is stale ({max(0, int(age_ms))} ms)."
    if not math.isfinite(status.received_monotonic_s):
        return "Snapshot timestamp is invalid."
    transport_age_ms = (now_monotonic_s - status.received_monotonic_s) * 1000.0
    if transport_age_ms < 0 or transport_age_ms > max_snapshot_age_ms:
        return f"PLC snapshot read is stale ({max(0, int(transport_age_ms))} ms)."
    if status.control_snapshot_best_effort:
        return "Control snapshot is unsequenced diagnostics and cannot validate a taught point."
    control = status.control
    runtime = status.runtime
    if (control.boot_id != runtime.boot_id or control.session_id != runtime.session_id or
            control.active_revision != runtime.program_revision or
            control.active_crc32 != runtime.image_crc32):
        return "Control and runtime snapshots do not describe the same PLC program state."
    if not (runtime.flags & RUNTIME_FLAG_POSE_VALID):
        return "PLC has not marked the Cartesian pose valid."
    if not (runtime.flags & RUNTIME_FLAG_FEEDBACK_FRESH):
        return "PLC has not confirmed fresh motion feedback."
    if runtime.feedback_age_ms == 0xFFFF_FFFF or runtime.feedback_age_ms >= max_feedback_age_ms:
        return f"Motion feedback is stale ({runtime.feedback_age_ms} ms)."
    if (runtime.calibration_fingerprint == 0 or
            runtime.calibration_fingerprint != control.calibration_fingerprint):
        return "A matching, nonzero live calibration fingerprint is required."
    return None


def capture_teach_point(
    status: LiveStatus,
    name: str,
    *,
    now_monotonic_s: float,
    point_id: str | None = None,
    captured_at: str | None = None,
    max_snapshot_age_ms: int = 1500,
    max_feedback_age_ms: int = MOTION_FEEDBACK_MAX_AGE_MS,
) -> dict:
    """Create a point from live FK pose without changing the machine binding."""
    clean_name = name.strip()
    if not clean_name or len(clean_name) > 80:
        raise TeachCaptureError("Point name must contain 1..80 characters.")
    reason = teach_capture_block_reason(
        status,
        now_monotonic_s=now_monotonic_s,
        max_snapshot_age_ms=max_snapshot_age_ms,
        max_feedback_age_ms=max_feedback_age_ms,
    )
    if reason:
        raise TeachCaptureError(reason)

    runtime = status.runtime
    x_um, y_um, z_um = runtime.pose_um
    return {
        "id": point_id or uuid.uuid4().hex[:12],
        "name": clean_name,
        "pose_mm": {
            "x": x_um / 1000.0,
            "y": y_um / 1000.0,
            "z": z_um / 1000.0,
        },
        "provenance": {
            "source": "teach",
            "calibration_fingerprint": f"{runtime.calibration_fingerprint:08X}",
            "captured_at": captured_at or datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        },
    }
