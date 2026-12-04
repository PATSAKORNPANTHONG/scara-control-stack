from __future__ import annotations

import pytest
from types import SimpleNamespace

from scara_studio.ui.execution_status_panel import ExecutionStatusPanel


def test_panel_starts_idle_with_stop_disabled(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)

    assert "Idle" in panel.state_label.text()
    assert "unavailable" in panel.mode_label.text().lower()
    assert not panel.stop_button.isEnabled()


def test_active_status_shows_mode_block_occurrence_progress_and_emits_stop(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({
        "mode": "simulation",
        "state": "running",
        "current_block_id": "move-4",
        "current_occurrence": 2,
        "completed_blocks": 2,
        "total_blocks": 5,
        "message": "Executing block",
    })

    assert "Simulation" in panel.mode_label.text()
    assert "Running" in panel.state_label.text()
    assert "move-4" in panel.block_label.text()
    assert "2" in panel.block_label.text()
    assert panel.progress_bar.value() == 40
    assert "2/5" in panel.progress_bar.text()
    assert panel.message_label.text() == "Executing block"
    assert panel.stop_button.isEnabled()

    with qtbot.waitSignal(panel.stop_requested, timeout=1000):
        panel.stop_button.click()


def test_acknowledgement_is_presented_as_acceptance_not_completion(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status(SimpleNamespace(mode="direct_psoc", state="acknowledged"))

    assert "accepted" in panel.state_label.text().lower()
    assert "complete" not in panel.state_label.text().lower()
    assert panel.property("statusTone") == "accepted"
    assert panel.stop_button.isEnabled()


def test_fault_and_unknown_states_have_distinct_visible_tones(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)

    panel.set_status({"state": "fault", "message": "Drive fault"})
    assert panel.property("statusTone") == "fault"
    assert "Fault" in panel.state_label.text()

    panel.set_status({"state": "unrecognized-state"})
    assert panel.property("statusTone") == "unknown"
    assert "Unknown" in panel.state_label.text()


def test_unresolved_outcome_is_visible_as_fault_and_cannot_be_stopped_again(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({"state": "unresolved", "stop_enabled": False})

    assert panel.property("statusTone") == "fault"
    assert "unresolved" in panel.state_label.text().lower()
    assert not panel.stop_button.isEnabled()


def test_thai_labels_and_stop_accessibility(qtbot):
    panel = ExecutionStatusPanel(language="th")
    qtbot.addWidget(panel)
    panel.set_status({"mode": "simulation", "state": "running"})

    assert "โหมด" in panel.mode_label.text()
    assert "กำลังทำงาน" in panel.state_label.text()
    assert panel.stop_button.text() == "หยุดทั้งหมด"
    assert panel.stop_button.accessibleName() == "หยุดทั้งหมด"
    assert panel.stop_button.focusPolicy().value != 0


def test_missing_status_fields_are_unavailable_and_do_not_look_successful(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({"message": "Status received"})

    assert "unknown" in panel.state_label.text().lower()
    assert "unavailable" in panel.mode_label.text().lower()
    assert "unavailable" in panel.block_label.text().lower()
    assert "unavailable" in panel.progress_bar.text().lower()
    assert panel.property("statusTone") == "unknown"
    assert panel.stop_button.isEnabled()


@pytest.mark.parametrize(("state", "enabled"), [("running", False), ("fault", False), ("running", True)])
def test_explicit_stop_availability_overrides_generic_state_inference(qtbot, state, enabled):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)

    panel.set_status({"mode": "CODESYS", "state": state, "stop_enabled": enabled})

    assert panel.stop_button.isEnabled() is enabled


def test_fractional_mode_specific_progress_takes_precedence_over_block_counts(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({
        "progress_value": 0.35,
        "progress_label": "Instructions",
        "completed_blocks": 1,
        "total_blocks": 2,
    })

    assert panel.progress_bar.value() == 35
    assert panel.progress_bar.text() == "Instructions: 35%"


@pytest.mark.parametrize(
    "progress_value",
    [None, False, "0.5", -0.01, 1.01, float("nan"), float("inf")],
)
def test_invalid_fractional_progress_is_unavailable(qtbot, progress_value):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({"progress_value": progress_value, "progress_label": "Upload"})

    assert panel.progress_bar.value() == 0
    assert panel.progress_bar.text() == "Upload: Unavailable"


def test_missing_fractional_progress_uses_block_counts_or_unavailable(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)

    panel.set_status({"progress_label": "Blocks"})
    assert panel.progress_bar.text() == "Blocks: Unavailable"

    panel.set_status({"completed_blocks": 3, "total_blocks": 8})
    assert panel.progress_bar.value() == 38
    assert panel.progress_bar.text() == "Progress: 3/8"


@pytest.mark.parametrize(("progress_value", "expected"), [(0, 0), (1, 100)])
def test_fractional_progress_includes_zero_and_one(qtbot, progress_value, expected):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({"progress_value": progress_value, "progress_label": "Upload"})

    assert panel.progress_bar.value() == expected
    assert panel.progress_bar.text() == f"Upload: {expected}%"


def test_plc_pc_label_without_fraction_is_not_treated_as_block_progress(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({"progress_label": "PLC PC"})

    assert panel.progress_bar.value() == 0
    assert panel.progress_bar.text() == "PLC PC: Unavailable"
