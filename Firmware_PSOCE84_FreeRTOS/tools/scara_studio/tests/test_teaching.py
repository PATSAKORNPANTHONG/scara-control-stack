from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.domain import validate_project
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import ControlResult, RuntimeSnapshot
from scara_studio.teaching import (
    TeachCaptureError,
    capture_teach_point,
    teach_capture_block_reason,
)


def fresh_status(*, received: float = 10.0) -> LiveStatus:
    fingerprint = 0x1234ABCD
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=42,
        session_id=7,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=3,
        active_crc32=0x9876,
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0x5678,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=42,
        session_id=7,
        run_id=0,
        program_revision=3,
        image_crc32=0x9876,
        program_state=1,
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
        pose_um=(-1234, 254000, -8000),
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0x5678,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0b11,
        feedback_age_ms=120,
        uptime_ms=1000,
    )
    return LiveStatus(control, runtime, received)


def test_capture_records_mm_calibration_and_timestamp_without_binding_document():
    status = fresh_status()
    point = capture_teach_point(
        status,
        "Pick approach",
        now_monotonic_s=10.5,
        point_id="taught_pick",
        captured_at="2026-10-08T08:00:00Z",
    )

    assert point == {
        "id": "taught_pick",
        "name": "Pick approach",
        "pose_mm": {"x": -1.234, "y": 254.0, "z": -8.0},
        "provenance": {
            "source": "teach",
            "calibration_fingerprint": "1234ABCD",
            "captured_at": "2026-10-08T08:00:00Z",
        },
    }

    example_path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
    document = json.loads(example_path.read_text(encoding="utf-8"))
    document["points"].append(point)
    assert validate_project(document).data["machine_binding"] is None


@pytest.mark.parametrize(
    "mutate,now,reason",
    [
        (lambda status: replace(status, runtime=replace(status.runtime, flags=0b10)), 10.5, "pose valid"),
        (lambda status: replace(status, runtime=replace(status.runtime, flags=0b01)), 10.5, "fresh motion feedback"),
        (lambda status: replace(status, runtime=replace(status.runtime, feedback_age_ms=700)), 10.5, "stale"),
        (lambda status: replace(status, runtime=replace(status.runtime, calibration_fingerprint=0)), 10.5, "fingerprint"),
        (lambda status: replace(status, runtime=replace(status.runtime, boot_id=99)), 10.5, "same PLC program state"),
        (lambda status: status, 12.0, "stale"),
        (lambda status: status, 9.9, "stale"),
        (lambda status: replace(status, generation_changed_monotonic_s=8.9), 10.5, "stale"),
    ],
)
def test_capture_refuses_invalid_or_stale_snapshot(mutate, now, reason):
    status = mutate(fresh_status())
    assert reason in (teach_capture_block_reason(status, now_monotonic_s=now) or "")
    with pytest.raises(TeachCaptureError, match=reason):
        capture_teach_point(status, "Pick", now_monotonic_s=now)


def test_capture_refuses_unsequenced_best_effort_control_snapshot():
    status = fresh_status()
    status = replace(status, control=replace(status.control, snapshot_generation=None))

    assert status.control_snapshot_best_effort
    assert "unsequenced diagnostics" in (
        teach_capture_block_reason(status, now_monotonic_s=10.5) or ""
    )
    with pytest.raises(TeachCaptureError, match="unsequenced diagnostics"):
        capture_teach_point(status, "Pick", now_monotonic_s=10.5)


@pytest.mark.parametrize("name", ["", " "])
def test_capture_requires_a_nonempty_name(name):
    with pytest.raises(TeachCaptureError, match="Point name"):
        capture_teach_point(fresh_status(), name, now_monotonic_s=10.1)
