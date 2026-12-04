from __future__ import annotations

import copy
import json
import time
from dataclasses import replace

import pytest
from PySide6.QtWidgets import QGroupBox, QMessageBox

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.fingerprints import calibration_fingerprint, calibration_words
from scara_studio.installation_profile import build_installation_profile
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import (
    CAP_VERIFIED_BINDING,
    CalibrationProfileSnapshot,
    ControlResult,
    RuntimeSnapshot,
)


def _calibration_config():
    return {
        "link1_cm": 10.0,
        "link2_cm": 10.0,
        "motor_counts_per_rev": 1000,
        "gear_j1": 1.0,
        "gear_j2": 1.0,
        "zero_j1_count": 0,
        "zero_j2_count": 0,
        "j1_count_sign": 1,
        "j2_count_sign": 1,
        "j1_min_deg": -90.0,
        "j1_max_deg": 90.0,
        "j2_min_deg": -90.0,
        "j2_max_deg": 90.0,
        "j2_comp_enabled": False,
        "j1_comp_reference_count": 1,
        "j2_compensation_count": 0,
        "z_pitch_mm": 8.0,
        "z_gear": 1.0,
        "z_zero_count": 0,
        "z_count_sign": 1,
        "z_min_count": -1000,
        "z_max_count": 1000,
        "home_offset_counts": [0, 0, 0],
        "synchronized_arrival": False,
    }


def _profile():
    config = _calibration_config()
    fingerprint = calibration_fingerprint(config)
    snapshot = CalibrationProfileSnapshot(
        generation=2,
        boot_id=55,
        calibration_fingerprint=fingerprint,
        calibration_words=calibration_words(config),
    )
    return build_installation_profile(
        snapshot,
        machine_id="SCARA-LAB-01",
        captured_at_utc="2026-10-09T00:00:00Z",
    )


def _live_status(
    fingerprint: int,
    *,
    now: float | None = None,
    capabilities: int = 0,
    tool_fingerprint: int = 0,
    runtime_tool_fingerprint: int | None = None,
    boot_id: int = 55,
) -> LiveStatus:
    timestamp = time.monotonic() if now is None else now
    control = ControlResult(
        capabilities=capabilities,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=boot_id,
        session_id=7,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=fingerprint,
        tool_fingerprint=tool_fingerprint,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=boot_id,
        session_id=7,
        run_id=0,
        program_revision=0,
        image_crc32=0,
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
        tool_fingerprint=(
            tool_fingerprint if runtime_tool_fingerprint is None else runtime_tool_fingerprint
        ),
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0xFFFF_FFFF,
        uptime_ms=100,
    )
    return LiveStatus(
        control,
        runtime,
        timestamp,
        generation_changed_monotonic_s=timestamp,
        control_generation_changed_monotonic_s=timestamp,
    )


def _select_profile(monkeypatch, path):
    monkeypatch.setattr(
        app_module.QFileDialog,
        "getOpenFileName",
        lambda *_args, **_kwargs: (str(path), ""),
    )


def _bind_document_for_read_only_check(window, fingerprint: str):
    window.document["machine_binding"] = {
        "machine_id": "bound-for-profile-ui-test",
        "calibration_fingerprint": fingerprint,
        "tool_fingerprint": "00000000",
        "verified_at": "2026-10-09T00:00:00Z",
    }


def test_loading_profile_is_local_and_matching_preview_reports_failed_targets(qtbot, tmp_path, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    window.editor.set_document(app_module._load_bundled_example())
    window._document_changed()
    profile = _profile()
    _bind_document_for_read_only_check(window, profile["calibration"]["fingerprint"])
    initial_binding = copy.deepcopy(window.document["machine_binding"])
    profile_path = tmp_path / "lab.installation.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    _select_profile(monkeypatch, profile_path)

    window.load_profile_button.click()

    assert window._installation_profile == profile
    assert "PLC DISCONNECTED" in window.profile_preview_status.text()
    assert "No connected read-only PLC snapshot" in window.profile_preview_issues.text()
    assert window.monitor_worker is None
    assert window.document["machine_binding"] == initial_binding
    assert "tool map is uncommissioned" in window.profile_preview_advisory.text()
    assert "collisions" in window.profile_preview_advisory.text()
    assert "tool offsets" in window.profile_preview_advisory.text()
    assert "safe motion" in window.profile_preview_advisory.text()
    assert "MOTION AUTHORIZATION: NO" in window.profile_preview_status.text()
    assert window.profile_preview_group.title().endswith("read-only")
    assert any("VIRTUAL ONLY" in group.title() for group in window.findChildren(QGroupBox))
    assert "no IK" in window.manual_preview_status.text()

    window.language_combo.setCurrentIndex(window.language_combo.findData("th"))
    assert "ตัวอย่างโปรไฟล์ติดตั้ง" in window.profile_preview_group.title()
    assert "ไม่อนุญาตการเคลื่อนที่" in window.profile_preview_advisory.text()
    window.language_combo.setCurrentIndex(window.language_combo.findData("en"))

    # Make every referenced XY target unreachable so the matching profile's
    # local advisory has a concrete failure to summarize.
    for point in window.document["points"]:
        point["pose_mm"]["x"] = 500.0
    fingerprint = int(profile["calibration"]["fingerprint"], 16)
    window._monitor_connected = True
    window._latest_live_status = _live_status(fingerprint)
    window._refresh_profile_preview()

    report = window._profile_preview_report
    assert report.status == "ready"
    assert report.motion_authorized is False
    assert report.issues
    assert any(not check.within_limits for check in report.checks)
    assert "READY FOR LOCAL PREVIEW" in window.profile_preview_status.text()
    assert "Range issues" in window.profile_preview_issues.text()
    assert "outside the two-link workspace" in window.profile_preview_issues.text()
    assert window.document["machine_binding"] == initial_binding

    # Profile loading stays local: it creates neither a monitor connection nor
    # a writer, and it does not enable the inert physical control placeholders.
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    assert not any("writer" in name.lower() for name in vars(window))

    physical_group = window.findChild(QGroupBox, "physicalManualControls")
    assert physical_group is not None
    assert not physical_group.isHidden()
    expected_physical_controls = {
        "physicalHomeOffset",
        "physicalJ1JogMinus", "physicalJ1JogPlus",
        "physicalJ2JogMinus", "physicalJ2JogPlus",
        "physicalJ3JogMinus", "physicalJ3JogPlus",
        "physicalDriveEnable", "physicalDriveDisable",
    }
    assert {
        button.objectName() for button in window.physical_manual_buttons
    } == expected_physical_controls
    assert len(window.physical_manual_buttons) == 9
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    window.close()


def test_malformed_profile_displays_unavailable_reason_without_binding_document(qtbot, tmp_path, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    _bind_document_for_read_only_check(window, "1234ABCD")
    initial_binding = copy.deepcopy(window.document["machine_binding"])
    bad_profile = tmp_path / "broken.installation.json"
    bad_profile.write_text("{", encoding="utf-8")
    _select_profile(monkeypatch, bad_profile)

    window.load_profile_button.click()

    assert "UNAVAILABLE" in window.profile_preview_status.text()
    assert "INVALID PROFILE" in window.profile_preview_status.text()
    assert "could not be loaded or validated" in window.profile_preview_issues.text()
    assert "Expecting property name" in window.profile_preview_path.text()
    assert window.document["machine_binding"] == initial_binding
    assert window.monitor_worker is None
    window.close()


@pytest.mark.parametrize(
    ("status_kind", "expected_label"),
    [
        ("stale", "STATUS STALE"),
        ("identity_mismatch", "IDENTITY MISMATCH"),
        ("fingerprint_mismatch", "FINGERPRINT MISMATCH"),
    ],
)
def test_profile_preview_fails_closed_for_stale_or_mismatched_status(
    qtbot, tmp_path, monkeypatch, status_kind, expected_label
):
    window = MainWindow()
    qtbot.addWidget(window)
    profile = _profile()
    profile_path = tmp_path / "lab.installation.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    _select_profile(monkeypatch, profile_path)
    window.load_profile_button.click()

    fingerprint = int(profile["calibration"]["fingerprint"], 16)
    status = _live_status(fingerprint)
    now = time.monotonic()
    if status_kind == "stale":
        status = replace(
            status,
            received_monotonic_s=now - 3.0,
            generation_changed_monotonic_s=now - 3.0,
            control_generation_changed_monotonic_s=now - 3.0,
        )
    elif status_kind == "identity_mismatch":
        status = replace(status, runtime=replace(status.runtime, session_id=8))
    else:
        status = replace(
            status,
            control=replace(status.control, calibration_fingerprint=fingerprint ^ 1),
        )

    window._monitor_connected = True
    window._latest_live_status = status
    window._refresh_profile_preview()

    assert "UNAVAILABLE" in window.profile_preview_status.text()
    assert expected_label in window.profile_preview_status.text()
    assert window._profile_preview_report.checks == ()
    assert window._profile_preview_report.issues == ()
    assert window._profile_preview_report.motion_authorized is False
    window.close()


@pytest.mark.parametrize(
    "status_kind",
    [
        "unavailable",
        "stale",
        "wrong_boot",
        "zero_capability",
        "zero_tool_fingerprint",
        "mismatched_tool_fingerprint",
        "calibration_mismatch",
    ],
)
def test_profile_binding_stays_disabled_and_unchanged_without_all_live_gates(
    qtbot, tmp_path, monkeypatch, status_kind
):
    window = MainWindow()
    qtbot.addWidget(window)
    profile = _profile()
    profile_path = tmp_path / "lab.installation.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    _select_profile(monkeypatch, profile_path)
    window.load_profile_button.click()

    if status_kind != "unavailable":
        fingerprint = int(profile["calibration"]["fingerprint"], 16)
        tool_fingerprint = 0x1234ABCD
        capabilities = CAP_VERIFIED_BINDING
        boot_id = 55
        runtime_tool_fingerprint = None
        status = _live_status(
            fingerprint,
            capabilities=capabilities,
            tool_fingerprint=tool_fingerprint,
            runtime_tool_fingerprint=runtime_tool_fingerprint,
            boot_id=boot_id,
        )
        if status_kind == "stale":
            status = replace(
                status,
                received_monotonic_s=time.monotonic() - 3.0,
                generation_changed_monotonic_s=time.monotonic() - 3.0,
                control_generation_changed_monotonic_s=time.monotonic() - 3.0,
            )
        elif status_kind == "wrong_boot":
            status = _live_status(
                fingerprint,
                capabilities=CAP_VERIFIED_BINDING,
                tool_fingerprint=tool_fingerprint,
                boot_id=56,
            )
        elif status_kind == "zero_capability":
            status = _live_status(fingerprint, tool_fingerprint=tool_fingerprint)
        elif status_kind == "zero_tool_fingerprint":
            status = _live_status(fingerprint, capabilities=CAP_VERIFIED_BINDING)
        elif status_kind == "mismatched_tool_fingerprint":
            status = _live_status(
                fingerprint,
                capabilities=CAP_VERIFIED_BINDING,
                tool_fingerprint=tool_fingerprint,
                runtime_tool_fingerprint=tool_fingerprint ^ 1,
            )
        elif status_kind == "calibration_mismatch":
            status = replace(
                status,
                control=replace(
                    status.control,
                    calibration_fingerprint=fingerprint ^ 1,
                ),
            )
        window._monitor_connected = True
        window._latest_live_status = status
    window._refresh_profile_preview()

    before = copy.deepcopy(window.document)
    assert not window.bind_profile_button.isEnabled()
    assert window.editor.undo_stack.isClean()

    def unexpected_confirmation(*_args, **_kwargs):
        pytest.fail("binding prerequisites failed, so confirmation must not be shown")

    monkeypatch.setattr(app_module.QMessageBox, "question", unexpected_confirmation)
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.undo_stack.isClean()
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    window.close()


def test_profile_binding_requires_confirmation_and_edits_only_the_local_recipe(
    qtbot, tmp_path, monkeypatch
):
    window = MainWindow()
    qtbot.addWidget(window)
    profile = _profile()
    profile_path = tmp_path / "lab.installation.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    _select_profile(monkeypatch, profile_path)
    window.load_profile_button.click()

    fingerprint = int(profile["calibration"]["fingerprint"], 16)
    tool_fingerprint = 0xA1B2C3D4
    window._monitor_connected = True
    window._latest_live_status = _live_status(
        fingerprint,
        capabilities=CAP_VERIFIED_BINDING,
        tool_fingerprint=tool_fingerprint,
    )
    window._refresh_profile_preview()

    before = copy.deepcopy(window.document)
    assert window.bind_profile_button.isEnabled()
    assert window.editor.undo_stack.isClean()
    assert before["simulation_only"] is True
    window.language_combo.setCurrentIndex(window.language_combo.findData("th"))
    assert "ผูกโปรไฟล์กับสูตรนี้" in window.bind_profile_button.text()
    assert "พร้อมหลังยืนยัน" in window.profile_binding_status.text()
    confirmations = []
    answers = iter((
        QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    ))

    def answer_confirmation(_parent, title, text, *_args, **_kwargs):
        confirmations.append((title, text))
        return next(answers)

    monkeypatch.setattr(app_module.QMessageBox, "question", answer_confirmation)
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.undo_stack.isClean()
    assert "ผูกชื่อเครื่อง" in confirmations[0][1]
    assert "ไม่ส่งคำสั่งไปยังตัวควบคุม" in confirmations[0][1]

    window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.undo_stack.isClean()
    assert "local recipe" in confirmations[1][1]
    assert "sends no command to the controller" in confirmations[1][1]

    window.bind_profile_to_document()

    binding = window.document["machine_binding"]
    assert binding["machine_id"] == profile["machine_id"]
    assert binding["calibration_fingerprint"] == profile["calibration"]["fingerprint"]
    assert binding["tool_fingerprint"] == f"{tool_fingerprint:08X}"
    assert binding["verified_at"].endswith("Z")
    assert window.document["simulation_only"] is before["simulation_only"]
    assert window.editor.undo_stack.isClean() is False
    assert "UNSAVED" in window.draft_status.text()
    assert window.file_path is None
    assert profile["tool_configuration"] == {
        "status": "not_commissioned",
        "fingerprint": "00000000",
    }
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    assert window._monitor_requested is False
    assert not any("writer" in name.lower() for name in vars(window))
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    assert "BLOCKED" in window.live_precheck_label.text()
    assert window.profile_binding_status.text() == window._profile_preview_copy(
        "binding_unavailable"
    ).format(reason=window._profile_preview_copy("binding_reason_already_bound"))

    window.editor.undo_stack.undo()
    assert window.document["machine_binding"] is None
    assert window.document["simulation_only"] is before["simulation_only"]
    window.close()


def test_profile_binding_rechecks_freshness_after_confirmation(qtbot, tmp_path, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    profile = _profile()
    profile_path = tmp_path / "lab.installation.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    _select_profile(monkeypatch, profile_path)
    window.load_profile_button.click()

    fingerprint = int(profile["calibration"]["fingerprint"], 16)
    window._monitor_connected = True
    window._latest_live_status = _live_status(
        fingerprint,
        capabilities=CAP_VERIFIED_BINDING,
        tool_fingerprint=0xA1B2C3D4,
    )
    window._refresh_profile_preview()
    before = copy.deepcopy(window.document)
    assert window.bind_profile_button.isEnabled()

    def status_ages_during_confirmation(*_args, **_kwargs):
        stale_at = time.monotonic() - 3.0
        window._latest_live_status = replace(
            window._latest_live_status,
            received_monotonic_s=stale_at,
            generation_changed_monotonic_s=stale_at,
            control_generation_changed_monotonic_s=stale_at,
        )
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(app_module.QMessageBox, "question", status_ages_during_confirmation)
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.undo_stack.isClean()
    assert not window.bind_profile_button.isEnabled()
    assert "stale" in window.profile_binding_status.text().lower()
    window.close()
