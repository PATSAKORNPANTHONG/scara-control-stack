from __future__ import annotations

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QMessageBox, QWidget

from scara_studio.sfc.contract import SFCChart
from scara_studio.ui.sequence_editor import SequenceEditor
from scara_studio.ui.sfc_editor import SFCEditor


def _chart(*, payload_estimate: bool | None = None) -> SFCChart:
    action = {
        "id": "lift",
        "type": "move_z_counts",
        "point_id": "lift_point",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 5000,
    }
    if payload_estimate is not None:
        action["payload_estimate"] = payload_estimate
    return SFCChart.from_mapping({
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "chart1",
        "name": "Lift chart",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "step1",
        "points": [{
            "id": "lift_point",
            "name": "Lift point",
            "encoder_counts": [100, 200, 300],
            "provenance": {"source": "manual", "calibration_fingerprint": None},
        }],
        "tools": [],
        "steps": [{
            "id": "step1",
            "name": "Lift",
            "entry_actions": [action],
            "step_timeout_ms": 600000,
        }],
        "transitions": [],
    })


class _Workbench(QWidget):
    def __init__(self, backend_mode: str):
        super().__init__()
        self.host_controller = type("HostController", (), {
            "_panel": type("Panel", (), {"backend_mode": backend_mode})(),
        })()


def _save_button(dialog: QDialog):
    buttons = dialog.findChild(QDialogButtonBox)
    assert buttons is not None
    button = buttons.button(QDialogButtonBox.StandardButton.Save)
    assert button is not None
    return button


def test_direct_psoc_selection_exposes_and_persists_payload_estimate(qtbot, monkeypatch):
    workbench = _Workbench("direct_psoc")
    editor = SFCEditor(_chart(), parent=workbench)
    qtbot.addWidget(workbench)
    qtbot.addWidget(editor)

    def enable_estimate_and_save(dialog):
        sequence_editor = dialog.findChild(SequenceEditor)
        assert sequence_editor is not None
        assert sequence_editor.document["execution_mode"] == "direct_psoc"
        assert "codesys_execution" not in sequence_editor.document
        sequence_editor.tree.setCurrentItem(sequence_editor.tree.topLevelItem(0))
        properties = sequence_editor.inspector._dialog
        assert properties is not None
        assert hasattr(properties, "payload_estimate_enabled")
        properties.payload_estimate_enabled.setChecked(True)
        _save_button(dialog).click()
        assert dialog.result() == QDialog.DialogCode.Accepted
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", enable_estimate_and_save)
    editor._edit_step_actions("step1")

    saved_action = editor.chart().steps[0].entry_actions[0]
    assert saved_action.payload_estimate is True


def test_codesys_selection_allows_hosted_estimate_and_saves(qtbot, monkeypatch):
    workbench = _Workbench("codesys")
    editor = SFCEditor(_chart(), parent=workbench)
    qtbot.addWidget(workbench)
    qtbot.addWidget(editor)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))

    def attempt_save(dialog):
        sequence_editor = dialog.findChild(SequenceEditor)
        assert sequence_editor is not None
        assert sequence_editor.document["execution_mode"] == "codesys"
        assert sequence_editor.document["codesys_execution"] == "encoder_counts"
        sequence_editor.tree.setCurrentItem(sequence_editor.tree.topLevelItem(0))
        properties = sequence_editor.inspector._dialog
        assert properties is not None
        assert not hasattr(properties, "payload_capture_enabled")
        properties.payload_estimate_enabled.setChecked(True)
        _save_button(dialog).click()
        assert dialog.result() == QDialog.DialogCode.Accepted
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", attempt_save)
    editor._edit_step_actions("step1")

    assert not warnings
    assert editor.chart().steps[0].entry_actions[0].payload_estimate is True


def test_backend_change_during_edit_does_not_persist_stale_direct_actions(qtbot, monkeypatch):
    workbench = _Workbench("direct_psoc")
    editor = SFCEditor(_chart(), parent=workbench)
    qtbot.addWidget(workbench)
    qtbot.addWidget(editor)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))

    def switch_backend_and_save(dialog):
        sequence_editor = dialog.findChild(SequenceEditor)
        assert sequence_editor is not None
        sequence_editor.tree.setCurrentItem(sequence_editor.tree.topLevelItem(0))
        properties = sequence_editor.inspector._dialog
        assert properties is not None
        properties.payload_estimate_enabled.setChecked(True)
        workbench.host_controller._panel.backend_mode = "codesys"
        _save_button(dialog).click()
        assert dialog.result() == QDialog.DialogCode.Rejected
        return dialog.result()

    monkeypatch.setattr(QDialog, "exec", switch_backend_and_save)
    editor._edit_step_actions("step1")

    assert len(warnings) == 1
    assert "backend changed" in warnings[0]
    assert editor.chart().steps[0].entry_actions[0].payload_estimate is None
