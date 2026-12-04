from __future__ import annotations

import copy
import json
from dataclasses import replace
from pathlib import Path

import pytest
from scara_studio.live_eligibility import analyze_live_draft, evaluate_live_eligibility
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import (
    CAP_COHERENT_SNAPSHOT,
    CAP_FRESH_DI,
    CAP_LATCHED_MOTION_RESULT,
    CAP_PURE_Z,
    CAP_SEQUENCER,
    CAP_VERIFIED_BINDING,
    ControlResult,
    ProgramState,
    RuntimeSnapshot,
)


NOW = 100.0
CALIBRATION_FINGERPRINT = 0x11223344
TOOL_FINGERPRINT = 0x55667788
ALL_CAPABILITIES = (
    CAP_SEQUENCER
    | CAP_PURE_Z
    | CAP_VERIFIED_BINDING
    | CAP_COHERENT_SNAPSHOT
    | CAP_FRESH_DI
    | CAP_LATCHED_MOTION_RESULT
)


@pytest.fixture
def example():
    path = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _bound_document(example):
    document = copy.deepcopy(example)
    document["simulation_only"] = False
    document["machine_binding"] = {
        "machine_id": "test_scara",
        "calibration_fingerprint": f"{CALIBRATION_FINGERPRINT:08X}",
        "tool_fingerprint": f"{TOOL_FINGERPRINT:08X}",
        "verified_at": "2026-10-08T00:00:00Z",
    }
    return document


def _status(*, program_state=ProgramState.READY):
    control = ControlResult(
        capabilities=ALL_CAPABILITIES,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=55,
        session_id=77,
        completed_request_id=0,
        result=1,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=CALIBRATION_FINGERPRINT,
        tool_fingerprint=TOOL_FINGERPRINT,
        command_owner=0,
        lease_remaining_ms=1000,
        heartbeat_token=1,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=55,
        session_id=77,
        run_id=0,
        program_revision=0,
        image_crc32=0,
        program_state=int(program_state),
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
        calibration_fingerprint=CALIBRATION_FINGERPRINT,
        tool_fingerprint=TOOL_FINGERPRINT,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0,
        uptime_ms=1000,
    )
    return LiveStatus(control, runtime, NOW - 0.1, generation_changed_monotonic_s=NOW - 0.1)


def _evaluate(example, status=None, *, document=None, now=NOW):
    draft = analyze_live_draft(document if document is not None else _bound_document(example))
    return evaluate_live_eligibility(draft, status or _status(), now)


def test_live_precheck_passes_only_for_bound_fresh_idle_compatible_snapshot(example):
    report = _evaluate(example)

    assert report.eligible
    assert report.blockers == ()
    assert report.missing_capabilities == 0
    assert report.image_crc32 is not None
    assert report.instruction_count > 0


def test_simulation_only_draft_is_not_eligible_for_live_upload(example):
    report = _evaluate(example, document=copy.deepcopy(example))

    assert not report.eligible
    assert "draft_not_live_bound" in report.blockers


def test_missing_status_and_missing_capabilities_fail_closed(example):
    draft = analyze_live_draft(_bound_document(example))
    no_status = evaluate_live_eligibility(draft, None, NOW)
    no_capabilities = _evaluate(example, replace(_status(), control=replace(_status().control, capabilities=0)))

    assert no_status.blockers == ("status_missing",)
    assert not no_capabilities.eligible
    assert "capabilities_missing" in no_capabilities.blockers
    assert no_capabilities.missing_capabilities != 0


def test_status_read_cannot_hide_a_stale_plc_generation(example):
    status = replace(
        _status(),
        received_monotonic_s=NOW - 0.05,
        generation_changed_monotonic_s=NOW - 2.0,
    )

    report = _evaluate(example, status)

    assert not report.eligible
    assert "snapshot_stale" in report.blockers
    assert "status_stale" not in report.blockers


def test_incoherent_identity_and_machine_binding_are_rejected(example):
    base = _status()
    identity_mismatch = replace(base, runtime=replace(base.runtime, boot_id=56))
    binding_mismatch = replace(
        base,
        runtime=replace(base.runtime, tool_fingerprint=0xAABBCCDD),
    )

    assert "identity_mismatch" in _evaluate(example, identity_mismatch).blockers
    assert "binding_mismatch" in _evaluate(example, binding_mismatch).blockers
    assert "snapshot_incoherent" in _evaluate(
        example,
        replace(base, control=replace(base.control, snapshot_generation=None)),
    ).blockers


def test_active_program_owner_fault_and_inflight_upload_block_precheck(example):
    base = _status()
    cases = (
        (replace(base, runtime=replace(base.runtime, program_state=ProgramState.RUNNING)), "program_busy"),
        (replace(base, control=replace(base.control, command_owner=1)), "controller_owned"),
        (replace(base, runtime=replace(base.runtime, controller_fault_word=1)), "controller_fault"),
        (replace(base, control=replace(base.control, result=3)), "operation_pending"),
        (replace(base, control=replace(base.control, upload_state=1)), "upload_in_progress"),
        (replace(base, control=replace(base.control, session_id=0, lease_remaining_ms=0)), "session_inactive"),
    )

    for status, expected_blocker in cases:
        report = _evaluate(example, status)
        assert not report.eligible
        assert expected_blocker in report.blockers

