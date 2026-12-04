from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QGroupBox, QLabel, QMessageBox, QPushButton, QSpinBox

from scara_studio import __version__
from scara_studio.app import MainWindow
from scara_studio.domain import ProgramValidationError, validate_execution_mode
from scara_studio.live_monitor import LiveStatus
from scara_studio.legacy_telemetry import (
    AxisTelemetry,
    ChannelQuality,
    InaTelemetry,
    LegacyTelemetrySnapshot,
)
from scara_studio.parameter_commit import SettingsCommitState
from scara_studio.parameters import SettingsCandidate, SettingsReadIdentity, SettingsSnapshot
from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.protocol import (
    ActionPhase,
    CAP_RETAINED_SETTINGS,
    ControlRequest,
    ControlResult,
    Operation,
    ProgramState as PlcProgramState,
    RuntimeSnapshot,
    crc32_words,
    split_u32,
)
from scara_studio.runtime_model import ActionResult
from scara_studio.simulation import ProgramState
from scara_studio.ui.controller_parameters import (
    ControllerParametersPage,
    NonZeroDIntSpinBox,
    settings_apply_blocker,
)
from scara_studio.ui.sequence_editor import (
    PointLibraryDialog,
    PropertyDialog,
    SequenceEditor,
)
from scara_studio.ui_text import LANGUAGES, block_type_label, catalog_keys, translate

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
SETTINGS_FIXTURE = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"


def _load_legacy_example(window):
    """Explicitly load the old sample for tests of retained legacy features."""
    window.editor.set_document(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    window._document_changed()
    window._load_draft_for_simulation()
    window._tick()


def _load_count_profile_teach_document(window):
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document.update({
        "execution_mode": "codesys",
        "codesys_execution": "encoder_counts",
        "simulation_only": False,
        "points": [],
        "blocks": [{"id": "idle", "type": "wait_time", "duration_ms": 1}],
    })
    window.editor.set_document(document)
    window._document_changed()
    return document


def _fresh_count_teach_snapshot(received: float) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[99] = 0b111
    words[106:109] = [1, 1, 1]
    words[120] = 0
    counts = (-1234, 76543, -90001)
    for offset, count in zip((100, 102, 104), counts, strict=True):
        value = count & 0xFFFF_FFFF
        words[offset] = (value >> 16) & 0xFFFF
        words[offset + 1] = value & 0xFFFF
    return DirectPsocSnapshot(
        tuple(words), (0, 0, 0, 0), received,
        input_word_received_monotonic_s=(received,) * 125,
    )


def _settings_snapshot(
    received=100.0,
    *,
    generation=None,
    control_generation=42,
    runtime_generation=42,
):
    source = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    if generation is not None:
        marker = split_u32(generation)
        source["snapshot_words"][:2] = marker
        source["snapshot_words"][-2:] = marker
    return SettingsSnapshot.from_words(
        source["snapshot_words"],
        received_monotonic_s=received,
        control_generation=control_generation,
        runtime_generation=runtime_generation,
        control_boot_id=source["boot_id"],
        runtime_boot_id=source["boot_id"],
        read_identity=SettingsReadIdentity(
            session_id=0,
            program_revision=0,
            program_crc32=0,
            calibration_fingerprint=source["base_calibration_crc32"],
            tool_fingerprint=0,
        ),
    )


def _settings_live_status(
    snapshot,
    received=100.0,
    *,
    capabilities=CAP_RETAINED_SETTINGS,
    control_generation=None,
    runtime_generation=None,
):
    cal_crc = crc32_words(snapshot.parameters.calibration_words)
    read_identity = snapshot.read_identity
    assert read_identity is not None
    if control_generation is None:
        control_generation = snapshot.generation
    if runtime_generation is None:
        runtime_generation = snapshot.generation
    control = ControlResult(
        capabilities=capabilities,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=snapshot.boot_id,
        session_id=read_identity.session_id,
        completed_request_id=1,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=read_identity.program_revision,
        active_crc32=read_identity.program_crc32,
        calibration_fingerprint=read_identity.calibration_fingerprint,
        tool_fingerprint=read_identity.tool_fingerprint,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=control_generation,
    )
    runtime = RuntimeSnapshot(
        generation=runtime_generation,
        boot_id=snapshot.boot_id,
        session_id=read_identity.session_id,
        run_id=0,
        program_revision=read_identity.program_revision,
        image_crc32=read_identity.program_crc32,
        program_state=int(PlcProgramState.EMPTY),
        action_phase=int(ActionPhase.IDLE),
        active_pc=0,
        instruction_count=0,
        source_ordinal=0,
        occurrence_ordinal=0,
        action_id=0,
        last_completed_pc=0,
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
        calibration_fingerprint=read_identity.calibration_fingerprint,
        tool_fingerprint=read_identity.tool_fingerprint,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0,
        feedback_age_ms=0,
        uptime_ms=100000,
    )
    return LiveStatus(
        control,
        runtime,
        received,
        generation_changed_monotonic_s=received,
        control_generation_changed_monotonic_s=received,
    )


def _legacy_idle_snapshot(received=100.0):
    axis = AxisTelemetry(actual_counts=0, target_counts=0, speed_rpm=0, drive_status=0)
    unavailable = ChannelQuality(status_word=0, sample_age_ms=None, available=False)
    ina = InaTelemetry(
        current_ma=0.0,
        bus_voltage_v=0.0,
        power_mw=0.0,
        quality=unavailable,
        conversion_mask=0,
    )
    return LegacyTelemetrySnapshot(
        received_monotonic_s=received,
        state=0,
        fault_word=0,
        online_mask=0,
        sequence=0,
        accepted_sequence=0,
        controller_reject_reason=0,
        axes=(axis, axis, axis),
        homed_mask=0,
        released_mask=0,
        home_phase=0,
        home_config_valid_mask=0,
        home_no_limit_mask=0,
        digital_inputs=0,
        digital_outputs=0,
        io_ready_mask=0,
        ai_raw=(0, 0, 0, 0),
        ai_engineering=(0.0, 0.0, 0.0, 0.0),
        ai_quality=(unavailable, unavailable, unavailable, unavailable),
        ao_command=(0, 0, 0, 0),
        ao_applied=(0, 0, 0, 0),
        ao_quality=(unavailable, unavailable, unavailable, unavailable),
        ina=(ina, ina, ina),
        gateway_map_version=0,
        gateway_status=0,
        plc_command_age_ms=0,
    )


def _prepare_settings_write_gate(window, snapshot, legacy, request):
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("codesys"))
    window._settings_transaction_active = True
    window._settings_expected_boot_id = snapshot.boot_id
    window._controller_settings_snapshot = snapshot
    window._legacy_telemetry_requested = True
    window._latest_legacy_telemetry = legacy
    window._settings_authorized_requests = {request}


@pytest.fixture
def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def test_sequence_editor_adds_root_and_nested_blocks(qtbot, example):
    editor = SequenceEditor(example)
    qtbot.addWidget(editor)
    editor._insert_type("wait_time", None, 1)
    assert len(editor.document["blocks"]) == 2
    repeat = editor.document["blocks"][0]
    editor._insert_type("wait_di", repeat["id"], len(repeat["children"]))
    assert repeat["children"][-1]["type"] == "wait_di"
    assert editor.document["revision"] == 3


def test_sequence_editor_undo_redo_restores_content_and_keeps_revision_monotonic(qtbot, example):
    initial_blocks = len(example["blocks"])
    editor = SequenceEditor(example)
    qtbot.addWidget(editor)

    editor._insert_type("wait_time", None, len(editor.document["blocks"]))
    editor._insert_type("set_do", None, len(editor.document["blocks"]))
    assert len(editor.document["blocks"]) == initial_blocks + 2
    assert editor.undo_stack.canUndo()

    editor.undo_stack.undo()
    assert len(editor.document["blocks"]) == initial_blocks + 1
    undo_revision = editor.document["revision"]
    editor.undo_stack.redo()
    assert len(editor.document["blocks"]) == initial_blocks + 2
    assert editor.document["revision"] > undo_revision

    editor.undo_stack.undo()
    editor._insert_type("wait_time", None, len(editor.document["blocks"]))
    assert not editor.undo_stack.canRedo()


def test_sequence_editor_execution_mode_is_persisted_and_undoable(qtbot, example):
    document = json.loads(json.dumps(example))
    document.pop("execution_mode", None)
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    changed = QSignalSpy(editor.documentChanged)

    assert editor.execution_mode == "codesys"
    assert editor.mode_combo.currentData() == "codesys"
    assert "execution_mode" not in editor.document
    assert changed.count() == 0

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("direct_psoc"))

    assert editor.execution_mode == "direct_psoc"
    assert editor.document["execution_mode"] == "direct_psoc"
    assert editor.document["simulation_only"] is True
    assert changed.count() == 1
    assert "motion/sequence mapping is unavailable" in editor.validation.toolTip()
    assert "marked simulation-only" not in editor.validation.text()
    direct_revision = editor.document["revision"]

    editor.undo_stack.undo()

    assert "execution_mode" not in editor.document
    assert editor.execution_mode == "codesys"
    assert editor.mode_combo.currentData() == "codesys"
    assert editor.document["revision"] > direct_revision

    editor.undo_stack.redo()

    assert editor.document["execution_mode"] == "direct_psoc"
    assert editor.execution_mode == "direct_psoc"
    assert editor.mode_combo.currentData() == "direct_psoc"
    assert changed.count() == 3


def test_sequence_editor_hidden_legacy_checkbox_cannot_enable_physical_execution(qtbot, example):
    document = json.loads(json.dumps(example))
    document["machine_binding"] = None
    document["blocks"] = [
        {"id": "set_do", "type": "set_do", "channel": 9, "value": True, "timeout_ms": 1000}
    ]
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("direct_psoc"))

    assert editor.direct_physical_checkbox.isHidden()
    assert not editor.direct_physical_checkbox.isChecked()
    assert editor.document["simulation_only"] is True

    editor.direct_physical_checkbox.setChecked(True)

    assert editor.document["simulation_only"] is True
    assert any("simulation-only" in error for error in validate_execution_mode(editor.document, "direct_psoc"))


def test_sequence_editor_highlights_compiler_source_node_and_occurrence(qtbot, example):
    editor = SequenceEditor(example)
    qtbot.addWidget(editor)

    editor.set_active_node("lower_to_pick", 3)
    active = editor._items_by_id["lower_to_pick"]
    assert active.text(0).startswith("▶")
    assert "occurrence 3" in active.text(0)
    assert active.background(0).color().name() == "#d7e4ec"

    editor.set_active_node(None)
    assert not editor._items_by_id["lower_to_pick"].text(0).startswith("▶")
    assert editor.document["revision"] == example["revision"]


def test_dragged_point_inserts_referenced_move_block_at_root_or_repeat(qtbot, example):
    editor = SequenceEditor(example)
    qtbot.addWidget(editor)
    initial_revision = editor.document["revision"]
    assert editor.point_palette.count() == len(editor.document["points"])
    assert editor.point_palette.item(0).data(Qt.ItemDataRole.UserRole) == "point_above_pick"

    editor._insert_point("point_above_pick", None, 0)
    root_move = editor.document["blocks"][0]
    assert root_move["type"] == "move_point"
    assert root_move["point_id"] == "point_above_pick"

    repeat = next(node for node in editor.document["blocks"] if node["type"] == "repeat")
    editor._insert_point("point_above_place", repeat["id"], len(repeat["children"]))
    nested_move = repeat["children"][-1]
    assert nested_move["type"] == "move_point"
    assert nested_move["point_id"] == "point_above_place"
    assert editor.document["revision"] == initial_revision + 2

    editor.undo_stack.undo()
    repeat_after_undo = next(node for node in editor.document["blocks"] if node["type"] == "repeat")
    assert all(node["id"] != nested_move["id"] for node in repeat_after_undo["children"])
    editor.undo_stack.redo()
    repeat_after_redo = next(node for node in editor.document["blocks"] if node["type"] == "repeat")
    assert repeat_after_redo["children"][-1]["point_id"] == "point_above_place"


def test_main_window_starts_with_minimal_direct_draft_and_no_simulation(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(80)
    assert window.snapshot.state == ProgramState.EMPTY
    assert window.snapshot.instruction_count == 0
    assert window.document["execution_mode"] == "direct_psoc"
    assert window.document["points"] == []
    assert "UNBOUND" in window.binding_status.text()
    assert "SIMULATION" not in window.mode_label.text()
    assert window.draft_status.text() == "DRAFT · NOT SAVED"
    assert window.editor.isEnabled()
    assert window.monitor_worker is None
    assert window.connect_monitor_button.isEnabled()
    assert not window.disconnect_monitor_button.isEnabled()
    assert "no connection until clicked" in window.live_status_label.text()
    assert "PRECHECK" in window.live_precheck_label.text()
    assert "BLOCKED" in window.live_precheck_label.text()
    assert "nothing has been sent" in window.live_precheck_label.text()
    assert "does not upload" in window.live_precheck_label.toolTip()
    window.close()


def test_controller_parameters_page_shows_snapshot_and_edits_bound_candidate(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    page = window.controller_parameters_page
    snapshot = _settings_snapshot(time.monotonic())
    page.set_snapshot(snapshot)

    assert page.snapshot_generation_label.text() == str(snapshot.generation)
    assert page.snapshot_boot_label.text() == f"0x{snapshot.boot_id:08X}"
    assert page.snapshot_crc_label.text() == f"0x{snapshot.settings_crc32:08X}"
    assert page.findChild(QSpinBox, "settings_speed_rpm").minimum() == 1
    assert page.findChild(QSpinBox, "settings_speed_rpm").maximum() == 3000
    assert page.findChild(QSpinBox, "settings_acceleration").minimum() == 1
    assert page.findChild(QSpinBox, "settings_acceleration").maximum() == 255
    for index, offset in enumerate(snapshot.parameters.calibration["home_offset_counts"]):
        assert page.findChild(QSpinBox, f"settings_home_offset_{index}").value() == offset
    assert isinstance(page.findChild(QDoubleSpinBox, "settings_link1_cm"), QDoubleSpinBox)
    assert page.apply_button.isEnabled() is False

    speed = page.findChild(QSpinBox, "settings_speed_rpm")
    original_speed = snapshot.parameters.speed_rpm
    speed.setValue(original_speed + 1)
    assert page.candidate.speed_rpm == original_speed + 1
    assert page.candidate.base_settings_crc32 == snapshot.settings_crc32
    assert page._candidate_dirty
    assert "edited values" in page.candidate_state_label.text().lower()
    page.reset_button.click()
    assert speed.value() == original_speed
    assert not page._candidate_dirty

    page.set_apply_gate("settings.gate.capability_missing")
    assert "bit 6" in page.gate_reason_label.text()
    page.set_language("th")
    assert "bit 6" in page.gate_reason_label.text()
    assert "ปิดการใช้ค่า" in page.gate_reason_label.text()
    assert page.apply_button.text() == translate("settings.apply", "th")
    assert page.reset_button.text() == translate("settings.reset", "th")
    assert page.apply_button.isEnabled() is False
    assert window.monitor_worker is None
    window.close()


def test_j1_comp_reference_ui_excludes_zero_in_english_and_thai(qtbot):
    page = ControllerParametersPage(language="en")
    qtbot.addWidget(page)
    snapshot = _settings_snapshot(time.monotonic())
    page.set_snapshot(snapshot)
    reference = page.findChild(QSpinBox, "settings_j1_comp_reference_count")

    assert isinstance(reference, NonZeroDIntSpinBox)
    assert reference.minimum() == -2_147_483_648
    assert reference.maximum() == 2_147_483_647
    assert snapshot.parameters.calibration["j1_comp_reference_count"] != 0

    # Both signs remain available across the established signed-DINT domain.
    reference.setValue(-1234)
    assert reference.value() == -1234
    reference.setValue(1234)
    assert reference.value() == 1234

    # Programmatic assignment and keyboard entry cannot leave the widget or
    # canonical candidate at zero.
    reference.setValue(0)
    assert reference.value() != 0
    assert reference.lineEdit().text() not in {"0", "-0"}
    assert page.candidate.calibration["j1_comp_reference_count"] != 0
    reference.setFocus()
    reference.lineEdit().selectAll()
    QTest.keyClicks(reference.lineEdit(), "0")
    QTest.keyClick(reference.lineEdit(), Qt.Key.Key_Enter)
    assert reference.value() != 0
    assert reference.lineEdit().text() not in {"0", "-0"}
    assert page.candidate.calibration["j1_comp_reference_count"] != 0

    page.set_language("th")
    assert page.findChild(QLabel, "settingsLabel_j1_comp_reference_count").text() == translate(
        "settings.field.j1_comp_reference_count", "th"
    )
    reference.setValue(0)
    assert reference.value() != 0
    assert page.candidate.calibration["j1_comp_reference_count"] != 0
    page.set_language("en")
    assert page.findChild(QLabel, "settingsLabel_j1_comp_reference_count").text() == translate(
        "settings.field.j1_comp_reference_count", "en"
    )

    # Other editable parameters still flow through the same canonical codec.
    speed = page.findChild(QSpinBox, "settings_speed_rpm")
    speed.setValue(speed.value() + 1)
    assert page.candidate.speed_rpm == snapshot.parameters.speed_rpm + 1
    assert page.candidate.calibration["j1_comp_reference_count"] != 0


def test_controller_parameters_closed_capability_gate_never_emits_apply(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    page = window.controller_parameters_page
    page.set_snapshot(_settings_snapshot(time.monotonic()))
    speed = page.findChild(QSpinBox, "settings_speed_rpm")
    speed.setValue(speed.value() + 1)
    page.set_apply_gate("settings.gate.capability_missing")
    emitted = QSignalSpy(page.apply_requested)

    # The button is disabled by the absent v55 capability, so the click has no
    # dialog, signal, worker connection, or Modbus path to activate.
    page.apply_button.click()

    assert emitted.count() == 0
    assert page.apply_button.isEnabled() is False
    assert window.monitor_worker is None
    assert not window._settings_authorized_requests
    window.close()


def test_direct_backend_blocks_retained_settings_apply_and_publication(qtbot):
    now = time.monotonic()
    snapshot = _settings_snapshot(now)
    status = _settings_live_status(snapshot, now)
    legacy = _legacy_idle_snapshot(now)

    window = MainWindow()
    qtbot.addWidget(window)
    page = window.controller_parameters_page
    page.set_snapshot(snapshot)
    speed = page.findChild(QSpinBox, "settings_speed_rpm")
    speed.setValue(speed.value() + 1)

    window._monitor_connected = True
    window._latest_live_status = status
    window._controller_settings_snapshot = snapshot
    window._legacy_telemetry_requested = True
    window._latest_legacy_telemetry = legacy
    window._refresh_settings_apply_gate()

    assert window.editor.execution_mode == "direct_psoc"
    assert settings_apply_blocker(
        _settings_live_status(snapshot, now), snapshot, legacy, now
    ) is None
    assert window._current_settings_apply_blocker(now) is not None
    assert not page.apply_button.isEnabled()
    page.apply_button.click()
    assert not window._settings_authorized_requests
    assert window._settings_coordinator is None

    # Even a manually authorized request stays unavailable in the OPC UA only UI.
    request = ControlRequest(Operation.HELLO, 1, session_id=7, commit_token=1)
    window._settings_transaction_active = True
    window._settings_expected_boot_id = snapshot.boot_id
    window._settings_authorized_requests = {request}
    assert not window._settings_write_gate(request, status)
    window.close()


def test_controller_parameters_confirmation_reviews_changed_home_offset_and_scope(qtbot, monkeypatch):
    page = ControllerParametersPage(language="en")
    qtbot.addWidget(page)
    snapshot = _settings_snapshot(time.monotonic())
    page.set_snapshot(snapshot)
    offset = page.findChild(QSpinBox, "settings_home_offset_1")
    offset.setValue(offset.value() + 25)
    page.set_apply_gate(None)
    page.set_apply_gate_provider(lambda: None)

    dialogs = []

    def accept_review(box):
        dialogs.append((box.windowTitle(), box.text()))
        return QMessageBox.StandardButton.Apply

    monkeypatch.setattr(QMessageBox, "exec", accept_review)
    emitted = QSignalSpy(page.apply_requested)
    page.apply_button.click()

    assert emitted.count() == 1
    assert emitted.at(0)[0].calibration["home_offset_counts"][1] == snapshot.parameters.calibration["home_offset_counts"][1] + 25
    assert len(dialogs) == 1
    assert dialogs[0][0] == translate("settings.confirm_title", "en")
    assert "j2 home offset count" in dialogs[0][1].lower()
    assert f"{snapshot.settings_crc32:08X}" in dialogs[0][1]
    assert "58-WORD" in dialogs[0][1]
    assert "VAR RETAIN" in dialogs[0][1]
    assert "no motion" in dialogs[0][1]
    assert "unverified" in dialogs[0][1]


def test_settings_apply_gate_fails_closed_for_v55_stale_owner_fault_busy_and_pending(qtbot):
    snapshot = _settings_snapshot(100.0)
    legacy = _legacy_idle_snapshot(100.0)
    status = _settings_live_status(snapshot, 100.0)
    assert settings_apply_blocker(status, snapshot, legacy, 100.0) is None

    raw_fixture = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    unbracketed_snapshot = SettingsSnapshot.from_words(
        raw_fixture["snapshot_words"], received_monotonic_s=100.0
    )
    assert settings_apply_blocker(
        status, unbracketed_snapshot, legacy, 100.0
    ) == "settings.gate.snapshot_incoherent"
    assert settings_apply_blocker(
        replace(status, runtime=replace(status.runtime, tool_fingerprint=status.runtime.tool_fingerprint ^ 1)),
        snapshot,
        legacy,
        100.0,
    ) == "settings.gate.snapshot_incoherent"

    assert settings_apply_blocker(
        _settings_live_status(snapshot, 100.0, capabilities=0), snapshot, legacy, 100.0
    ) == "settings.gate.capability_missing"
    assert settings_apply_blocker(status, None, legacy, 100.0) == "settings.gate.settings_missing"
    assert settings_apply_blocker(status, snapshot, legacy, 101.6) == "settings.gate.telemetry_stale"

    active_owner = replace(
        status,
        control=replace(status.control, command_owner=1),
        runtime=replace(status.runtime, command_owner=1),
    )
    assert settings_apply_blocker(active_owner, snapshot, legacy, 100.0) == "settings.gate.owner_active"

    faulted = replace(status, runtime=replace(status.runtime, controller_fault_word=1))
    assert settings_apply_blocker(faulted, snapshot, legacy, 100.0) == "settings.gate.fault_active"

    busy = replace(status, runtime=replace(status.runtime, program_state=int(PlcProgramState.RUNNING)))
    assert settings_apply_blocker(busy, snapshot, legacy, 100.0) == "settings.gate.program_busy"

    stop_pending = replace(status, control=replace(status.control, result=3))
    assert settings_apply_blocker(stop_pending, snapshot, legacy, 100.0) == "settings.gate.request_pending"

    pending_legacy = replace(legacy, sequence=1)
    assert settings_apply_blocker(status, snapshot, pending_legacy, 100.0) == "settings.gate.legacy_command_pending"

    home_active = replace(legacy, home_phase=1)
    assert settings_apply_blocker(status, snapshot, home_active, 100.0) == "settings.gate.home_active"


def test_opcua_only_ui_keeps_settings_write_gate_closed_with_coherent_snapshots(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    now = time.monotonic()
    snapshot = _settings_snapshot(
        now,
        generation=80,
        control_generation=82,
        runtime_generation=84,
    )
    status = _settings_live_status(
        snapshot,
        now,
        control_generation=86,
        runtime_generation=88,
    )
    legacy = _legacy_idle_snapshot(now)
    local_generations = {
        snapshot.generation,
        snapshot.control_generation,
        snapshot.runtime_generation,
        status.control.snapshot_generation,
        status.runtime.generation,
    }

    assert len(local_generations) == 5
    assert settings_apply_blocker(
        _settings_live_status(snapshot, now), snapshot, legacy, now
    ) is None

    request = ControlRequest(Operation.HELLO, 1, session_id=7, commit_token=1)
    _prepare_settings_write_gate(window, snapshot, legacy, request)
    assert window._using_opcua_transport()
    assert not window._settings_write_gate(request, status)
    window.close()


def test_settings_apply_gate_rejects_invalid_local_generations_and_settings_age():
    now = 100.0
    snapshot = _settings_snapshot(now, generation=80, control_generation=82, runtime_generation=84)
    status = _settings_live_status(snapshot, now, control_generation=86, runtime_generation=88)
    legacy = _legacy_idle_snapshot(now)

    assert settings_apply_blocker(
        replace(status, control=replace(status.control, snapshot_generation=0)),
        snapshot,
        legacy,
        now,
    ) == "settings.gate.snapshot_incoherent"
    assert settings_apply_blocker(
        replace(status, control=replace(status.control, snapshot_generation=87)),
        snapshot,
        legacy,
        now,
    ) == "settings.gate.snapshot_incoherent"
    assert settings_apply_blocker(
        replace(status, runtime=replace(status.runtime, generation=0)),
        snapshot,
        legacy,
        now,
    ) == "settings.gate.snapshot_incoherent"
    assert settings_apply_blocker(
        replace(status, runtime=replace(status.runtime, generation=89)),
        snapshot,
        legacy,
        now,
    ) == "settings.gate.snapshot_incoherent"
    assert settings_apply_blocker(
        status,
        replace(snapshot, received_monotonic_s=now - 1.501),
        legacy,
        now,
    ) == "settings.gate.settings_stale"
    assert settings_apply_blocker(
        replace(status, control=replace(status.control, boot_id=snapshot.boot_id + 1)),
        snapshot,
        legacy,
        now,
    ) == "settings.gate.snapshot_incoherent"


def test_settings_apply_rejects_both_live_windows_with_new_tool_identity(qtbot):
    now = time.monotonic()
    snapshot = _settings_snapshot(now)
    status = _settings_live_status(snapshot, now)
    changed_tool = snapshot.read_identity.tool_fingerprint ^ 1
    status = replace(
        status,
        control=replace(status.control, tool_fingerprint=changed_tool),
        runtime=replace(status.runtime, tool_fingerprint=changed_tool),
    )
    legacy = _legacy_idle_snapshot(now)
    queued = []

    class Worker:
        def isRunning(self):
            return True

        def queue_settings_request(self, request):
            queued.append(request)
            return True

        def stop_monitor(self):
            pass

        def wait(self, timeout):
            return True

    window = MainWindow()
    qtbot.addWidget(window)
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("codesys"))
    window.monitor_worker = Worker()
    window._monitor_connected = True
    window._latest_live_status = status
    window._legacy_telemetry_requested = True
    window._latest_legacy_telemetry = legacy
    window._controller_settings_snapshot = snapshot

    assert settings_apply_blocker(
        status, snapshot, legacy, now
    ) == "settings.gate.snapshot_incoherent"
    window._begin_settings_apply(SettingsCandidate.from_snapshot(snapshot))

    assert queued == []
    assert window._settings_coordinator is None
    window.close()


def test_opcua_only_ui_does_not_start_a_retained_settings_transaction(qtbot, tmp_path):
    queued = []

    class Worker:
        def isRunning(self):
            return True

        def queue_settings_request(self, request):
            queued.append(request)
            return True

        def stop_monitor(self):
            pass

        def wait(self, timeout):
            return True

    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("codesys"))
    now = time.monotonic()
    snapshot = _settings_snapshot(now)
    status = _settings_live_status(snapshot, now)
    window.monitor_worker = Worker()
    window._monitor_connected = True
    window._latest_live_status = status
    window._legacy_telemetry_requested = True
    window._latest_legacy_telemetry = _legacy_idle_snapshot(now)
    window._controller_settings_snapshot = snapshot

    assert window._current_settings_apply_blocker(now) is not None
    window._begin_settings_apply(SettingsCandidate.from_snapshot(snapshot))
    assert not window._settings_transaction_active
    assert queued == []
    assert window.editor.mode_combo.isEnabled()
    assert "read-only" in window.statusBar().currentMessage().lower()
    assert window.editor.execution_mode == "codesys"
    window.close()


def test_settings_snapshot_rejects_zero_or_odd_local_generations():
    source = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    for generation in (0, 3):
        words = list(source["snapshot_words"])
        marker = split_u32(generation)
        words[:2] = marker
        words[-2:] = marker
        with pytest.raises(ValueError, match="generation"):
            SettingsSnapshot.from_words(
                words,
                received_monotonic_s=100.0,
                control_generation=82,
                runtime_generation=84,
                control_boot_id=source["boot_id"],
                runtime_boot_id=source["boot_id"],
                read_identity=_settings_snapshot(100.0).read_identity,
            )

    for control_generation, runtime_generation in ((0, 84), (82, 85)):
        with pytest.raises(ValueError, match="generation"):
            _settings_snapshot(
                100.0,
                generation=80,
                control_generation=control_generation,
                runtime_generation=runtime_generation,
            )


def test_settings_write_gate_fails_closed_when_any_window_or_safety_input_is_bad(qtbot):
    now = time.monotonic()
    snapshot = _settings_snapshot(now, generation=80, control_generation=82, runtime_generation=84)
    status = _settings_live_status(snapshot, now, control_generation=86, runtime_generation=88)
    legacy = _legacy_idle_snapshot(now)
    request = ControlRequest(Operation.HELLO, 1, session_id=7, commit_token=1)
    window = MainWindow()
    qtbot.addWidget(window)
    _prepare_settings_write_gate(window, snapshot, legacy, request)

    invalid_cases = [
        (replace(status, control=replace(status.control, snapshot_generation=0)), snapshot, legacy),
        (replace(status, control=replace(status.control, snapshot_generation=87)), snapshot, legacy),
        (replace(status, runtime=replace(status.runtime, generation=0)), snapshot, legacy),
        (replace(status, runtime=replace(status.runtime, generation=89)), snapshot, legacy),
        (_settings_live_status(snapshot, now - 1.501, control_generation=86, runtime_generation=88), snapshot, legacy),
        (status, replace(snapshot, received_monotonic_s=now - 1.501), legacy),
        (replace(status, control=replace(status.control, boot_id=snapshot.boot_id + 1)), snapshot, legacy),
        (replace(status, control=replace(status.control, boot_id=0), runtime=replace(status.runtime, boot_id=0)), snapshot, legacy),
        (_settings_live_status(snapshot, now, capabilities=0, control_generation=86, runtime_generation=88), snapshot, legacy),
        (replace(status, control=replace(status.control, calibration_fingerprint=status.control.calibration_fingerprint ^ 1)), snapshot, legacy),
        (replace(status, runtime=replace(status.runtime, tool_fingerprint=status.runtime.tool_fingerprint ^ 1)), snapshot, legacy),
        (replace(status, control=replace(status.control, session_id=1)), snapshot, legacy),
        (replace(status, control=replace(status.control, active_revision=1)), snapshot, legacy),
        (replace(status, runtime=replace(status.runtime, error=1)), snapshot, legacy),
        (replace(status, control=replace(status.control, command_owner=1), runtime=replace(status.runtime, command_owner=1)), snapshot, legacy),
        (status, snapshot, replace(legacy, state=1)),
        (status, snapshot, replace(legacy, fault_word=1)),
    ]
    for bad_status, bad_snapshot, bad_legacy in invalid_cases:
        window._controller_settings_snapshot = bad_snapshot
        window._latest_legacy_telemetry = bad_legacy
        assert not window._settings_write_gate(request, bad_status)

    window.close()


def test_opcua_ui_keeps_prepare_request_closed_with_a_coherent_read_identity(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    now = time.monotonic()
    snapshot = _settings_snapshot(now)
    legacy = _legacy_idle_snapshot(now)
    candidate = SettingsCandidate.from_snapshot(snapshot)
    prepare = ControlRequest(
        Operation.PREPARE_SETTINGS,
        2,
        session_id=7,
        boot_id=snapshot.boot_id,
        upload_id=9,
        program_revision=snapshot.settings_crc32,
        total_image_words=58,
        image_crc32=crc32_words(candidate.to_words()),
        parameter=1,
        commit_token=2,
        settings_words=candidate.to_words(),
    )
    status = _settings_live_status(snapshot, now)
    status = replace(
        status,
        control=replace(status.control, session_id=7, lease_remaining_ms=1000),
        runtime=replace(status.runtime, session_id=7),
    )
    _prepare_settings_write_gate(window, snapshot, legacy, prepare)

    assert settings_apply_blocker(
        _settings_live_status(snapshot, now), snapshot, legacy, now
    ) is None
    assert not window._settings_write_gate(prepare, status)
    changed_tool = snapshot.read_identity.tool_fingerprint ^ 1
    stale_status = replace(
        status,
        control=replace(status.control, tool_fingerprint=changed_tool),
        runtime=replace(status.runtime, tool_fingerprint=changed_tool),
    )
    assert not snapshot.matches_live_identity(stale_status.control, stale_status.runtime)
    assert not window._settings_write_gate(prepare, stale_status)
    window.close()


def test_opcua_ui_keeps_commit_request_closed_with_a_coherent_read_identity(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    now = time.monotonic()
    snapshot = _settings_snapshot(now)
    legacy = _legacy_idle_snapshot(now)
    candidate = SettingsCandidate.from_snapshot(snapshot)
    commit = ControlRequest(
        Operation.COMMIT_SETTINGS,
        3,
        session_id=7,
        boot_id=snapshot.boot_id,
        upload_id=9,
        program_revision=snapshot.settings_crc32,
        image_crc32=crc32_words(candidate.to_words()),
        parameter=1,
        commit_token=3,
    )
    status = _settings_live_status(snapshot, now)
    status = replace(
        status,
        control=replace(
            status.control,
            session_id=7,
            lease_remaining_ms=900,
            staging_upload_id=9,
        ),
        runtime=replace(status.runtime, session_id=7),
    )
    _prepare_settings_write_gate(window, snapshot, legacy, commit)

    # This request is authorized by the fixture, but OPC UA mode cannot publish it.
    assert settings_apply_blocker(
        _settings_live_status(snapshot, now), snapshot, legacy, now
    ) is None
    assert not window._settings_write_gate(commit, status)
    changed_tool = snapshot.read_identity.tool_fingerprint ^ 1
    stale_status = replace(
        status,
        control=replace(status.control, tool_fingerprint=changed_tool),
        runtime=replace(status.runtime, tool_fingerprint=changed_tool),
    )
    assert not snapshot.matches_live_identity(stale_status.control, stale_status.runtime)
    assert not window._settings_write_gate(commit, stale_status)
    window.close()


def test_settings_legacy_idle_requires_an_active_fresh_read_only_stream(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    now = time.monotonic()
    window._latest_legacy_telemetry = _legacy_idle_snapshot(now)

    assert not window._legacy_idle_for_settings(now)
    window._legacy_telemetry_requested = True
    assert window._legacy_idle_for_settings(now)
    assert not window._legacy_idle_for_settings(now + 0.501)
    window._last_legacy_telemetry_error = "read failed"
    assert not window._legacy_idle_for_settings(now)
    window.close()


def test_main_window_exposes_one_opcua_monitor_endpoint(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)

    assert window.opcua_endpoint_edit.text() == "opc.tcp://127.0.0.1:4840"
    assert window.connect_monitor_button.isEnabled()
    assert not window.disconnect_monitor_button.isEnabled()
    for removed_modbus_control in (
        "codesys_transport_combo",
        "monitor_host_edit",
        "monitor_port_spin",
        "monitor_unit_spin",
    ):
        assert not hasattr(window, removed_modbus_control)
    window.close()


def test_opcua_monitor_rejects_settings_requests_without_publication(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    worker = window._opcua_monitor_worker()
    rejected = []
    published = []
    worker.settings_request_rejected.connect(
        lambda request, reason: rejected.append((request, reason))
    )
    worker.settings_request_published.connect(published.append)
    request = object()

    assert not window._queue_settings_request(request)
    assert not window._settings_authorized_requests
    assert not worker.queue_settings_request(request)
    assert rejected == [(request, "OPC UA monitor is read-only")]
    assert published == []
    assert not worker.isRunning()
    window.close()


def test_main_window_keeps_readback_wait_after_heartbeat_rejection(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    base = _settings_snapshot(time.monotonic())
    raw_fixture = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    edited = raw_fixture["edited_candidate"]
    candidate = SettingsCandidate.from_snapshot(
        base,
        calibration=edited["calibration"],
        speed_rpm=edited["speed_rpm"],
        acceleration=edited["acceleration"],
    )
    generation = base.generation + 8
    candidate_crc = crc32_words(candidate.to_words())
    readback_raw = (
        *split_u32(generation),
        *split_u32(base.boot_id),
        *split_u32(candidate_crc),
        *candidate.to_words(),
        *split_u32(generation),
    )
    exact_snapshot = SettingsSnapshot.from_words(
        readback_raw,
        received_monotonic_s=time.monotonic(),
        control_generation=generation,
        runtime_generation=generation,
        control_boot_id=base.boot_id,
        runtime_boot_id=base.boot_id,
        read_identity=SettingsReadIdentity(
            session_id=0,
            program_revision=0,
            program_crc32=0,
            calibration_fingerprint=crc32_words(candidate.calibration_words),
            tool_fingerprint=0,
        ),
    )

    class ReadbackCoordinatorAtSignalBoundary:
        def __init__(self):
            self.state = SettingsCommitState.WAITING_FOR_READBACK
            self.error = None
            self.rejected = []
            self.readbacks = []

        def tick(self):
            pass

        def request_rejected(self, request, reason):
            self.rejected.append((request, reason))
            # Match the coordinator's intended prepublication heartbeat
            # behavior: preserve readback wait and its candidate identity.
            assert request.operation == Operation.HEARTBEAT
            assert self.state == SettingsCommitState.WAITING_FOR_READBACK

        def settings_snapshot_received(self, snapshot):
            self.readbacks.append(snapshot)
            assert self.state == SettingsCommitState.WAITING_FOR_READBACK
            if (
                snapshot.is_control_runtime_coherent
                and snapshot.parameters.to_words() == candidate.to_words()
            ):
                self.state = SettingsCommitState.COMPLETE
                return True
            self.state = SettingsCommitState.UNCERTAIN
            self.error = "readback did not match exact candidate"
            return False

    coordinator = ReadbackCoordinatorAtSignalBoundary()
    window._settings_coordinator = coordinator
    window._settings_transaction_active = True
    window._settings_reconciliation_required = False
    window._settings_transaction_candidate = candidate
    window.controller_parameters_page.set_snapshot(base)
    speed = window.controller_parameters_page.findChild(QSpinBox, "settings_speed_rpm")
    speed.setValue(speed.value() + 1)
    assert window.controller_parameters_page._candidate_dirty

    window._settings_read_pending = True
    window._settings_readback_pending = True
    window.controller_parameters_page.set_read_pending(True)
    @dataclass(frozen=True)
    class HeartbeatRequest:
        operation: Operation
        request_id: int

    heartbeat = HeartbeatRequest(Operation.HEARTBEAT, 77)

    window._settings_request_rejected(
        heartbeat, "heartbeat expired before publication"
    )

    assert coordinator.rejected == [(heartbeat, "heartbeat expired before publication")]
    assert coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert window._settings_transaction_active
    assert not window._settings_reconciliation_required
    rejected_status = window.controller_parameters_page.transaction_status_label.text().lower()
    assert "failed" not in rejected_status
    assert "uncertain" not in rejected_status
    assert "reconciled" not in rejected_status

    window._settings_snapshot_received(exact_snapshot)

    assert coordinator.readbacks == [exact_snapshot]
    assert coordinator.state == SettingsCommitState.COMPLETE
    assert not window._settings_transaction_active
    assert not window._settings_reconciliation_required
    assert window._controller_settings_snapshot is exact_snapshot
    assert window.controller_parameters_page.candidate.to_words() == exact_snapshot.parameters.to_words()
    assert not window.controller_parameters_page._candidate_dirty
    assert window.controller_parameters_page.transaction_status_label.text() == translate(
        "settings.transaction.complete", window.language
    )
    assert window.monitor_worker is None
    window.close()


def test_project_navigation_and_action_handlers_use_the_industrial_shell(qtbot, monkeypatch):
    calls = []

    def record_call(name):
        def handler(_window, *_args):
            calls.append(name)
        return handler

    slot_names = {
        "new": "new_project",
        "open": "open_project",
        "save": "save_project",
        "validate": "validate",
        "compile": "compile_preview",
        "run": "run_simulation",
        "step": "step_simulation",
        "pause": "toggle_pause",
        "stop": "stop_simulation",
        "reset": "reset_simulation",
    }
    for button_key, slot_name in slot_names.items():
        monkeypatch.setattr(MainWindow, slot_name, record_call(button_key))

    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(80)

    shell = window.industrial_workspace
    assert window.workspace_tabs.tabBar().isHidden()
    assert shell.project_dock.isVisible()
    assert shell.project_tree.isVisible()
    for key in ("nav_program", "nav_teach", "nav_monitor", "nav_drives", "nav_digital_io"):
        assert key in shell._page_items
        assert shell._page_items[key].data(0, shell.NAV_ROLE)["key"] == key
    assert (
        shell._page_items["nav_program"].data(0, shell.NAV_ROLE)["workspace"]
        is window.program_workspace
    )
    assert (
        shell._page_items["nav_teach"].data(0, shell.NAV_ROLE)["workspace"]
        is window.teach_workspace
    )
    assert (
        shell._page_items["nav_drives"].data(0, shell.NAV_ROLE)["workspace"]
        is window.direct_psoc_panel
    )

    def is_descendant(widget, ancestor):
        current = widget
        while current is not None:
            if current is ancestor:
                return True
            current = current.parentWidget()
        return False

    assert is_descendant(window.editor, window.program_workspace)
    assert is_descendant(window.right_tabs, window.simulation_workspace)
    assert window.right_tabs.tabText(0) == translate("tab.virtual_cell", "en")
    assert is_descendant(window.connect_monitor_button, window.monitor_workspace)
    assert is_descendant(window.legacy_telemetry_view, window.monitor_workspace)
    assert is_descendant(window.capture_teach_button, window.teach_workspace)
    assert is_descendant(window.insert_teach_move_button, window.teach_workspace)
    physical_group = window.findChild(QGroupBox, "physicalManualControls")
    assert physical_group is not None
    assert is_descendant(physical_group, window.physical_workspace)

    assert window.file_toolbar.isVisible()
    assert all(
        window.buttons[key] in window.file_toolbar.findChildren(QPushButton)
        for key in ("new", "open", "save")
    )
    assert window.program_toolbar.isHidden()
    assert window.simulation_toolbar.isHidden()
    controller_bar = shell.controller_dock.widget()
    for control in (
        *shell._controller_actions,
        shell._run_toolbar_button,
        shell._properties_toolbar_button,
        shell.stop_button,
    ):
        assert is_descendant(control, controller_bar)
        assert control.isVisibleTo(window)
    for control in shell._controller_actions:
        if control in (window.program_connect_button, window.program_arm_button):
            assert control.height() >= 32
        else:
            assert control.height() >= 28
    assert shell._run_toolbar_button.height() >= 32
    assert shell._properties_toolbar_button.height() >= 28
    assert shell.stop_button.height() >= 36

    # Put the virtual simulator in a state where Pause and Stop are enabled.
    # This exercises the toolbar wiring without opening a controller connection.
    _load_legacy_example(window)
    window.simulation.run()
    window._tick()
    for button_key in slot_names:
        button = window.buttons[button_key]
        assert button.isEnabled(), f"{button_key} should be available for this wiring check"
        button.click()
    assert calls == list(slot_names)
    window.close()


@pytest.mark.parametrize("size", [(1280, 800), (1920, 1080)])
def test_workspace_layout_keeps_project_navigation_and_controller_toolbar_visible(qtbot, size):
    width, height = size
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    window.resize(width, height)
    window.show()
    qtbot.wait(100)

    assert window.workspace_tabs.isVisible()
    shell = window.industrial_workspace
    assert window.workspace_tabs.tabBar().isHidden()
    assert shell.project_dock.isVisible()
    assert shell.project_tree.isVisible()
    assert shell.project_dock.width() >= 180
    assert shell.properties_dock.isVisible()
    assert shell.properties_dock.width() >= 240
    assert window.workspace_tabs.width() > 400
    assert window.workspace_tabs.height() > 0
    assert window.editor.isVisible()
    assert window.editor.width() >= 320
    for status in (window.program_status, window.binding_status, window.draft_status):
        assert status.isVisible()
        assert status.width() > 0
        assert status.height() > 0
    assert window.buttons["new"].isVisible()
    assert window.program_toolbar.isHidden()
    assert window.simulation_toolbar.isHidden()
    assert window.program_connect_button.isVisibleTo(window)
    assert window.program_arm_button.isVisibleTo(window)
    assert window.sequence_execute_button.isVisibleTo(window)
    assert window.program_connect_button.height() >= 32
    assert window.program_arm_button.height() >= 32
    assert window.sequence_execute_button.height() >= 32
    assert shell.stop_button.isVisibleTo(window)
    assert shell.stop_button.height() >= 36
    assert shell.messages_dock.isHidden()
    window.close()


@pytest.mark.parametrize("size", [(1280, 800), (1920, 1080)])
def test_direct_psoc_workspace_uses_shared_safety_controls_and_keeps_do_table_visible(
    qtbot, tmp_path, size
):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.resize(*size)
    direct_mode = window.editor.mode_combo.findData("direct_psoc")
    assert direct_mode >= 0
    window.editor.mode_combo.setCurrentIndex(direct_mode)
    window.show()
    shell = window.industrial_workspace
    shell.project_tree.setCurrentItem(shell._page_items["nav_digital_io"])
    qtbot.wait(50)

    panel = window.direct_psoc_panel
    assert window.workspace_tabs.currentWidget() is panel
    assert panel.isVisible()
    assert panel.tabs.isVisible()
    assert panel.digital_table.isVisible()
    assert panel.digital_table.rowCount() == 4
    assert panel.digital_table.viewport().height() >= sum(
        panel.digital_table.rowHeight(row)
        for row in range(panel.digital_table.rowCount())
    )
    assert panel._connection_actions_row.isHidden()
    assert panel._safety_actions_row.isHidden()
    assert all(not button.isVisibleTo(window) for button in panel.embedded_action_buttons().values())
    for control in (
        window.program_connect_button,
        window.program_disconnect_button,
        window.program_arm_button,
        window.program_disarm_button,
        window.program_reset_fault_button,
    ):
        assert control.isVisibleTo(window)
        if control in (window.program_connect_button, window.program_arm_button):
            assert control.height() >= 32
        else:
            assert control.height() >= 28
        assert control.fontMetrics().height() <= control.height()
    assert window.sequence_execute_button.height() >= 32
    assert shell.stop_button.isVisibleTo(window)
    assert shell.stop_button.height() >= 36
    window.close()


def test_draft_status_tracks_edit_save_and_undo_to_saved_state(qtbot, tmp_path):
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    window.editor._insert_type("wait_time", None, len(window.document["blocks"]))
    assert window.draft_status.text() == "DRAFT · UNSAVED CHANGES"

    path = tmp_path / "scara-program.scara.json"
    window.file_path = path
    window.save_project()
    assert path.is_file()
    assert window.draft_status.text() == "DRAFT · SAVED"

    window.editor._insert_type("set_do", None, len(window.document["blocks"]))
    assert window.draft_status.text() == "DRAFT · UNSAVED CHANGES"
    window.editor.undo_stack.undo()
    assert window.draft_status.text() == "DRAFT · SAVED"
    window.close()


def test_run_button_flow_stays_with_simulation_backend(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    window.run_simulation()
    assert window.snapshot.state == ProgramState.RUNNING
    window.stop_simulation()
    assert window.snapshot.state == ProgramState.ABORTED
    window.close()


def test_virtual_di_and_one_shot_fault_controls_drive_only_the_simulator(qtbot):
    class ManualClock:
        now = time.monotonic()

        def __call__(self):
            return self.now

    clock = ManualClock()
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    window.simulation._clock = clock

    assert len(window.di_checkboxes) == 16
    window.di_checkboxes[2].setChecked(True)
    assert window.simulation.status().digital_inputs[2] is True

    node_index = window.fault_node_combo.findData("move_above_pick")
    assert node_index >= 0
    window.fault_node_combo.setCurrentIndex(node_index)
    fault_index = window.fault_type_combo.findData("reject")
    assert fault_index >= 0
    window.fault_type_combo.setCurrentIndex(fault_index)
    window.inject_fault_button.click()
    assert "Queued virtual reject injection" in window.log.toPlainText()

    window.run_simulation()
    clock.now += 0.02
    window._tick()
    assert window.snapshot.state == ProgramState.FAULT
    assert window.snapshot.action_result == ActionResult.REJECTED
    assert "FAILURE · REJECTED" in window.action_status.text()
    assert "move_above_pick" in window.log.toPlainText()
    window.close()


def test_manual_preview_jog_and_do_are_virtual_and_lock_during_simulation(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    virtual_manual_group = next(
        group for group in window.findChildren(QGroupBox)
        if group.title() == translate("manual.title", "en")
    )
    assert "VIRTUAL CELL XYZ JOG" in virtual_manual_group.title()
    window.manual_jog_step.setValue(7.5)
    window.findChild(QPushButton, "manualJogYPlus").click()
    assert window.simulation.snapshot().pose_mm == (0.0, 7.5, 0.0)
    assert "not joint jog" in window.manual_preview_status.text()

    do3 = window.findChild(QCheckBox, "virtualDO3")
    do3.setChecked(True)
    assert window.simulation.snapshot().digital_outputs[2] is True

    window.run_simulation()
    assert all(not button.isEnabled() for button in window.manual_jog_buttons)
    assert not window.set_preview_origin_button.isEnabled()
    assert not do3.isEnabled()
    assert "Locked while simulation is RUNNING" in window.manual_preview_status.text()

    window.stop_simulation()
    assert window.findChild(QPushButton, "manualJogYPlus").isEnabled()
    window.close()


def test_physical_manual_controls_are_disabled_inert_and_bilingual(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    physical_group = window.findChild(QGroupBox, "physicalManualControls")
    disabled_reason = window.findChild(QLabel, "physicalControlsDisabledReason")

    assert physical_group is not None
    current = physical_group
    while current is not None and current is not window.physical_workspace:
        current = current.parentWidget()
    assert current is window.physical_workspace
    assert physical_group.title() == translate("physical.title", "en")
    assert "commissioning" in disabled_reason.text()
    assert "live command gate" in disabled_reason.text()
    assert "approved machine safety controls" in disabled_reason.text()

    expected_names = {
        "physicalHomeOffset",
        "physicalJ1JogMinus", "physicalJ1JogPlus",
        "physicalJ2JogMinus", "physicalJ2JogPlus",
        "physicalJ3JogMinus", "physicalJ3JogPlus",
        "physicalDriveEnable", "physicalDriveDisable",
    }
    assert {button.objectName() for button in window.physical_manual_buttons} == expected_names
    assert len(window.physical_manual_buttons) == 9
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)

    before_snapshot = window.simulation.snapshot()
    before_events = window.simulation.events()
    before_log = window.log.toPlainText()
    spies = [QSignalSpy(button.clicked) for button in window.physical_manual_buttons]
    for button, spy in zip(window.physical_manual_buttons, spies, strict=True):
        button.click()
        assert spy.count() == 0
    assert window.simulation.snapshot() == before_snapshot
    assert window.simulation.events() == before_events
    assert window.log.toPlainText() == before_log

    window.language_combo.setCurrentIndex(1)
    assert physical_group.title() == translate("physical.title", "th")
    assert "เกตคำสั่งจริง" in disabled_reason.text()
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    window.language_combo.setCurrentIndex(0)
    assert physical_group.title() == translate("physical.title", "en")
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    window.close()


def test_main_window_highlights_active_simulation_instruction(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    window.simulation.step()
    window._tick()
    active_id = window.snapshot.active_node_id
    assert active_id is not None
    assert window.editor._items_by_id[active_id].text(0).startswith("▶")

    window.stop_simulation()
    window._tick()
    assert not window.editor._items_by_id[active_id].text(0).startswith("▶")
    window.close()


def test_sequence_zoom_controls_scale_the_editor_tree(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    original = window.editor.tree.font().pointSizeF()

    window.editor.zoom_in_button.click()

    assert window.editor.zoom_label.text() == "110%"
    assert "font-size: 11.0pt" in window.editor.tree.styleSheet()
    assert original > 0


def test_validation_navigation_selects_the_affected_nested_block(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    window.editor.set_validation_error(
        ProgramValidationError("Missing point reference", "blocks[0].children[0].point_id")
    )

    assert not window.editor.go_to_validation_button.isHidden()
    window.editor.go_to_validation_button.click()

    current = window.editor.tree.currentItem()
    assert current.data(0, Qt.ItemDataRole.UserRole) == "move_above_pick"
    window.close()


def test_sequence_editor_distinguishes_live_plc_highlight_from_simulation(qtbot, example):
    editor = SequenceEditor(example)
    qtbot.addWidget(editor)
    node_id = "lower_to_pick"
    editor.set_live_active_node(node_id, occurrence=2, run_id=41)
    item = editor._items_by_id[node_id]
    assert item.text(0).startswith("● PLC")
    assert "run 41" in item.text(0)
    assert "PLC occurrence 2" in item.text(0)
    assert item.background(0).color().name() == "#d7e4ec"

    editor.set_live_active_node(node_id, occurrence=2, run_id=41, completed=True)
    assert item.text(0).startswith("✓ PLC DONE")
    assert "completed run 41" in item.text(0)
    assert item.background(0).color().name() == "#eaf2ec"

    editor.set_active_node(node_id, occurrence=1)
    assert item.text(0).startswith("▶ SIM / ✓ PLC DONE")
    assert item.background(0).color().name() == "#eaf2ec"

    editor.set_live_active_node(None)
    assert item.text(0).startswith("▶ SIM")
    assert item.background(0).color().name() == "#d7e4ec"


def test_main_window_clears_live_source_highlight_on_stale_disconnect_and_error(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    node_id = "move_above_pick"

    window.editor.set_live_active_node(node_id, occurrence=1, run_id=11)
    window.editor._insert_type("wait_time", None, len(window.document["blocks"]))
    assert window.editor._live_node_id is None

    window.editor.set_live_active_node(node_id, occurrence=1, run_id=12)
    window._monitor_connected = True
    window._last_live_received_monotonic = time.monotonic() - 2.0
    window._refresh_live_freshness()
    assert window.editor._live_node_id is None
    assert "STALE" in window.live_status_label.text()

    window.editor.set_live_active_node(node_id, occurrence=1, run_id=13)
    window._live_connection_state("disconnected")
    assert window.editor._live_node_id is None

    window.editor.set_live_active_node(node_id, occurrence=1, run_id=14)
    window._live_monitor_error("test transport loss")
    assert window.editor._live_node_id is None
    assert "ERROR" in window.live_status_label.text()
    window.close()


def _valid_teach_status(received_monotonic_s: float) -> LiveStatus:
    fingerprint = 0x1234ABCD
    control = ControlResult(
        capabilities=0, max_instructions=256, instruction_words=24, max_chunk_words=120,
        boot_id=42, session_id=7, completed_request_id=0, result=0, reason=0,
        staging_upload_id=0, next_chunk_index=0, received_words=0,
        active_revision=3, active_crc32=0x9876,
        calibration_fingerprint=fingerprint, tool_fingerprint=0x5678,
        command_owner=0, lease_remaining_ms=0, heartbeat_token=0, upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2, boot_id=42, session_id=7, run_id=0,
        program_revision=3, image_crc32=0x9876, program_state=1, action_phase=0,
        active_pc=0xFFFF, instruction_count=0, source_ordinal=0,
        occurrence_ordinal=0, action_id=0, last_completed_pc=0xFFFF,
        last_action_result=0, completed_action_id=0, error=0,
        controller_reject_reason=0, controller_fault_word=0, command_owner=0,
        elapsed_run_ms=0, elapsed_action_ms=0, heartbeat_age_ms=0,
        pose_um=(12500, -23750, 81000), calibration_fingerprint=fingerprint,
        tool_fingerprint=0x5678, completed_source_ordinal=0,
        completed_occurrence_ordinal=0, flags=0b11,
        feedback_age_ms=80, uptime_ms=1000,
    )
    return LiveStatus(control, runtime, received_monotonic_s)


def test_legacy_cartesian_codesys_recipe_does_not_capture_monitor_pose_as_a_point(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    window._monitor_connected = True
    assert window.editor.execution_mode == "codesys"
    assert window.document.get("codesys_execution") is None
    assert not window.capture_teach_button.isEnabled()
    assert not window.insert_teach_move_button.isEnabled()

    window._live_status_received(_valid_teach_status(time.monotonic() - 2.0))
    assert not window.capture_teach_button.isEnabled()
    assert translate("teach.pose_unavailable", "en") == window.teach_live_pose.text()

    window._live_status_received(_valid_teach_status(time.monotonic()))

    assert not window.capture_teach_button.isEnabled()
    assert "count recipe" in window.teach_capture_status.text().lower()
    assert "12.500" not in window.teach_live_pose.text()
    window.teach_point_name.setText("Live pick")
    original_points = json.loads(json.dumps(window.document["points"]))
    original_blocks = json.loads(json.dumps(window.document["blocks"]))
    window._capture_live_pose()
    assert window.document["points"] == original_points
    assert window.document["blocks"] == original_blocks
    assert "count recipe" in window.statusBar().currentMessage().lower()
    assert not window.insert_teach_move_button.isEnabled()
    assert window.direct_psoc_panel._worker is None

    window._monitor_connected = False
    window._refresh_teach_capture_controls()
    assert not window.capture_teach_button.isEnabled()
    assert not window.insert_teach_move_button.isEnabled()
    window.close()


def test_count_teach_capture_does_not_fall_back_to_unsequenced_monitor_status(qtbot):
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    _load_count_profile_teach_document(window)
    window._monitor_connected = True
    status = _valid_teach_status(time.monotonic())
    status = replace(status, control=replace(status.control, snapshot_generation=None))

    window._live_status_received(status)

    assert not window.capture_teach_button.isEnabled()
    point_count = len(window.document["points"])
    window.teach_point_name.setText("Pick")
    window._capture_live_pose()
    assert len(window.document["points"]) == point_count
    assert "Direct PSoC connection is required" in window.statusBar().currentMessage()
    window.close()


def test_fresh_codesys_count_profile_captures_direct_encoder_counts(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "count-teach-preferences.json")
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    _load_count_profile_teach_document(window)
    panel = window.direct_psoc_panel
    panel.configure_backend(
        "codesys",
        client_factory=lambda: object(),
        service_factory=lambda _client: object(),
        endpoint="opc.tcp://127.0.0.1:4840",
    )

    class ExistingWorker:
        commands = []

        def isRunning(self):
            return True

        def queue_action(self, *args, **kwargs):
            self.commands.append((args, kwargs))
            return True

    worker = ExistingWorker()
    panel._worker = worker
    panel._connected = True
    panel._last_snapshot = _fresh_count_teach_snapshot(time.monotonic())
    window._refresh_teach_capture_controls()

    assert window.capture_teach_button.isEnabled()
    window.teach_point_name.setText("Fresh count pick")
    window.capture_teach_button.click()

    point = window.document["points"][-1]
    assert point["name"] == "Fresh count pick"
    assert point["encoder_counts"] == [-1234, 76543, -90001]
    assert "pose_mm" not in point
    assert window.teach_points_table.item(0, 1).text() == "-1234 counts"
    assert worker.commands == []

    panel._worker = None
    panel._connected = False
    window.close()


def test_teach_workspace_drive_controls_are_gated_and_bilingual(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    controls = window.teach_drive_controls
    assert not controls.release_button.isEnabled()
    assert not controls.hold_all_button.isEnabled()
    assert controls.reason_label.text()
    physical_reason = window.findChild(QLabel, "physicalControlsDisabledReason")
    assert "only disables the drives" in physical_reason.text()
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    hand_guiding_spy = QSignalSpy(controls.release_requested)
    controls.release_button.click()
    assert hand_guiding_spy.count() == 0

    window.language_combo.setCurrentIndex(1)
    assert window.workspace_tabs.tabText(window.workspace_tabs.indexOf(window.teach_workspace)) == "สอนจุด"
    assert window.capture_teach_button.text() == translate("button.teach_capture", "th")
    assert window.insert_teach_move_button.text() == translate("teach.insert_move", "th")
    assert not controls.release_button.isEnabled()
    assert controls.hold_all_button.text() == "ยึดทุกแกน"
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    window.close()


def test_teach_drive_intents_use_existing_panel_and_refresh_is_read_only(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.document["execution_mode"] = "direct_psoc"
    requests = []
    monkeypatch.setattr(window.direct_psoc_panel, "teach_drive_control_state", lambda mask: {
        "can_release": True, "can_hold": True, "reason": "Ready",
        "axis_states": ("Hold confirmed", "Hold confirmed", "Unknown"),
    })
    monkeypatch.setattr(window.direct_psoc_panel, "request_teach_drive_state",
                        lambda enabled, mask: requests.append((enabled, mask)) or True)
    window._refresh_teach_capture_controls()
    window._refresh_teach_workspace_live_status()
    assert requests == []
    controls = window.teach_drive_controls
    controls.release_button.click()
    assert requests == []
    controls.release_button.click()
    assert requests == [(False, 3)]
    controls.hold_all_button.click()
    assert requests[-1] == (True, 7)
    window._sequence_document_locked = True
    window._refresh_teach_drive_controls()
    controls.release_button.click()
    controls.hold_all_button.click()
    assert len(requests) == 2
    window._sequence_document_locked = False
    window.close()


def test_teach_workspace_lists_draft_points_and_selection_is_read_only(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)

    assert window.teach_points_table.rowCount() == len(window.document["points"])
    assert window.teach_points_table.item(0, 0).text() == window.document["points"][0]["name"]
    assert not window.teach_points_table.editTriggers()

    point = {
        "id": "test_teach_table_point",
        "name": "Local draft point",
        "pose_mm": {"x": 1.25, "y": 2.5, "z": 3.75},
        "provenance": {"source": "simulation", "calibration_fingerprint": None},
    }
    window.editor.add_taught_point(point)

    assert window.teach_points_table.rowCount() == len(window.document["points"])
    assert window.teach_points_table.item(2, 0).text() == "Local draft point"
    assert window.teach_points_table.item(2, 1).text() == "1.250"
    assert window.teach_points_table.horizontalHeaderItem(4).text() == "Saved"
    assert window.teach_points_table.item(2, 4).text() == "Unsaved"
    assert window.teach_points_table.item(2, 4).toolTip() == "Source: simulation"

    window.file_path = tmp_path / "teach-points.scara.json"
    window.save_project()
    assert window.teach_points_table.item(2, 4).text() == "Saved"
    assert window.teach_points_table.item(2, 4).toolTip() == "Source: simulation"

    captured_id = window._last_captured_teach_point_id
    window.teach_points_table.selectRow(2)
    assert window._last_captured_teach_point_id == captured_id
    assert not window.insert_teach_move_button.isEnabled()
    window.close()


def test_window_layout_persists_and_reset_layout_restores_defaults(qtbot, tmp_path):
    settings_path = tmp_path / "preferences.json"
    first = MainWindow(settings_path=settings_path)
    qtbot.addWidget(first)
    first.resize(1280, 800)
    first.industrial_workspace.project_tree.setCurrentItem(
        first.industrial_workspace._page_items["nav_teach"]
    )
    first.show()
    qtbot.wait(20)
    first.teach_splitter.setSizes([650, 650])
    qtbot.wait(10)
    first_splitter_ratio = first.teach_splitter.sizes()[0] / sum(first.teach_splitter.sizes())
    first.log_dock.hide()
    first.close()

    restored = MainWindow(settings_path=settings_path)
    qtbot.addWidget(restored)
    restored.industrial_workspace.project_tree.setCurrentItem(
        restored.industrial_workspace._page_items["nav_teach"]
    )
    restored.show()
    restored.resize(1280, 800)
    qtbot.wait(30)
    # Geometry is clamped to the offscreen virtual screen, but the persisted
    # splitter ratio and dock visibility should survive that clamp.
    assert restored._layout_settings.value("window/geometry")
    assert not restored.log_dock.isVisible()
    restored_splitter_ratio = restored.teach_splitter.sizes()[0] / sum(restored.teach_splitter.sizes())
    assert restored_splitter_ratio == pytest.approx(first_splitter_ratio, abs=0.08)

    restored._menu_actions["reset_layout"].trigger()
    qtbot.wait(20)
    assert restored.log_dock.isVisible()
    reset_ratio = restored.teach_splitter.sizes()[0] / sum(restored.teach_splitter.sizes())
    assert reset_ratio < restored_splitter_ratio
    restored.close()


def test_point_editor_preserves_teach_provenance_until_coordinates_change(qtbot):
    point = {
        "id": "live_point",
        "name": "Live point",
        "pose_mm": {"x": 1.0, "y": 2.0, "z": 3.0},
        "provenance": {
            "source": "teach",
            "calibration_fingerprint": "1234ABCD",
            "captured_at": "2026-10-08T08:00:00Z",
        },
    }
    dialog = PointLibraryDialog([point], [])
    qtbot.addWidget(dialog)
    dialog.name.setText("Renamed live point")
    dialog._save_current()
    assert dialog.points[0]["provenance"] == point["provenance"]

    dialog.x.setValue(1.25)
    dialog._save_current()
    assert dialog.points[0]["provenance"] == {
        "source": "manual",
        "calibration_fingerprint": None,
    }


def test_editor_dialog_labels_localize_without_changing_values(qtbot, example):
    node = {
        "id": "move_test",
        "type": "move_point",
        "point_id": example["points"][0]["id"],
        "axes": "xy",
        "speed_rpm": 60,
        "acceleration": 100,
        "elbow": "auto",
        "timeout_ms": 60000,
    }
    properties = PropertyDialog(node, example, language="th")
    qtbot.addWidget(properties)
    labels = {label.text() for label in properties.findChildren(QLabel)}
    assert "จำกัดความเร็ว (RPM)" in labels
    assert properties.fields["axes"].currentData() == "xy"
    assert properties.fields["elbow"].currentData() == "auto"
    assert properties.fields["elbow"].currentText() == "อัตโนมัติ"

    points = PointLibraryDialog(example["points"], [], language="th")
    qtbot.addWidget(points)
    assert points.windowTitle() == translate("dialog.point_title", "th")
    point_notes = [
        label.text()
        for label in points.findChildren(QLabel)
        if label.text().startswith("กำหนดพิกัดเป็นมิลลิเมตร")
    ]
    assert point_notes == [translate("dialog.point_note", "th")]


def test_compile_preview_displays_protocol_requirements_without_upload(qtbot, monkeypatch):
    window = MainWindow()
    window._set_program_kind("sequence")
    _load_legacy_example(window)
    qtbot.addWidget(window)
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: shown.append(args[2]))
    window.compile_preview()
    assert "Required PLC capabilities: 0x003F" in shown[0]
    assert "This image is not uploaded" in shown[0]
    assert "MACHINE · UNBOUND" in window.binding_status.text()
    window.close()


def test_ui_text_catalog_covers_english_and_thai_without_changing_block_ids():
    assert LANGUAGES == ("en", "th")
    for key in catalog_keys():
        assert translate(key, "en")
        assert translate(key, "th")
    assert translate("button.run", "xx") == translate("button.run", "en")
    assert block_type_label("move_point", "th") == "เคลื่อนที่ไปยังจุด"


def test_main_window_switches_display_language_but_keeps_program_semantics(qtbot):
    window = MainWindow()
    _load_legacy_example(window)
    qtbot.addWidget(window)
    first_item = window.editor.palette.item(0)
    block_id = first_item.data(Qt.ItemDataRole.UserRole)

    window.language_combo.setCurrentIndex(1)
    assert window.buttons["run"].text() == translate("button.run", "th")
    shell = window.industrial_workspace
    assert window.workspace_tabs.tabBar().isHidden()
    assert shell._page_items["nav_teach"].text(0) == window._workspace_copy("nav_teach", "th")
    assert shell._page_items["nav_drives"].text(0) == window._workspace_copy("nav_drives", "th")
    assert shell.project_dock.windowTitle() == window._workspace_copy("project_title", "th")
    assert shell.controller_dock.windowTitle() == window._workspace_copy("controller_title", "th")
    assert window.file_toolbar.windowTitle() == "ไฟล์"
    assert window.program_toolbar.isHidden()
    assert window.simulation_toolbar.isHidden()
    assert window.sequence_execute_button.text() == window._workspace_copy("controller_run_sequence", "th")
    assert window.editor.undo_button.text() == translate("button.undo", "th")
    assert window.right_tabs.tabText(0) == translate("tab.virtual_cell", "th")
    assert window.editor.tree.columnCount() == 4
    assert [window.editor.tree.headerItem().text(column) for column in range(4)] == [
        translate(key, "th")
        for key in (
            "editor.step_column",
            "editor.instruction_column",
            "editor.target_value_column",
            "editor.status_column",
        )
    ]
    assert window.connect_monitor_button.text() == translate("button.monitor_connect", "th")
    assert window.insert_teach_move_button.text() == translate("teach.insert_move", "th")
    assert window.fault_type_combo.currentText() == translate("fault.reject", "th")
    assert any(box.title() == translate("simulation.inputs", "th") for box in window.findChildren(QGroupBox))
    assert "ฉบับร่าง" in window.draft_status.text()
    assert window.binding_status.text() == translate("status.binding_unbound", "th")
    assert first_item.text() == translate("palette.set_do_on", "th")
    assert first_item.data(Qt.ItemDataRole.UserRole) == block_id
    assert "เคลื่อนที่ไปยังจุด" in window.editor._items_by_id["move_above_pick"].text(1)
    assert "พร้อม" in window.program_status.text()

    window.language_combo.setCurrentIndex(0)
    assert window.buttons["run"].text() == translate("button.run", "en")
    assert shell._page_items["nav_teach"].text(0) == window._workspace_copy("nav_teach", "en")
    assert shell._page_items["nav_drives"].text(0) == window._workspace_copy("nav_drives", "en")
    assert shell.project_dock.windowTitle() == window._workspace_copy("project_title", "en")
    assert shell.controller_dock.windowTitle() == window._workspace_copy("controller_title", "en")
    assert window.file_toolbar.windowTitle() == "File"
    assert window.program_toolbar.isHidden()
    assert window.simulation_toolbar.isHidden()
    assert window.sequence_execute_button.text() == window._workspace_copy("controller_run_sequence", "en")
    assert window.connect_monitor_button.text() == translate("button.monitor_connect", "en")
    assert window.insert_teach_move_button.text() == translate("teach.insert_move", "en")
    assert window.editor.palette.item(0).data(Qt.ItemDataRole.UserRole) == block_id
    window.close()


def test_about_dialog_shows_runtime_version_in_english_and_thai(qtbot, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: shown.append(args))
    window = MainWindow()
    qtbot.addWidget(window)

    window._menu_actions["about"].trigger()
    window.language_combo.setCurrentIndex(1)
    window._menu_actions["about"].trigger()

    assert len(shown) == 2
    assert shown[0][2].startswith("SCARA Studio · offline-first visual program editor")
    assert f"Version: {__version__}" in shown[0][2]
    assert shown[1][2].startswith("SCARA Studio · โปรแกรมภาพแบบทำงานในเครื่อง")
    assert f"เวอร์ชัน: {__version__}" in shown[1][2]
    window.close()
