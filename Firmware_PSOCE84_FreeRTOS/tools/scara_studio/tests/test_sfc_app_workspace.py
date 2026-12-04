from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox
from shiboken6 import isValid

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.sfc.contract import loads_chart


def _window(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    return window


def test_startup_picker_selects_embedded_sfc_and_sequence_context(qtbot, tmp_path):
    window = _window(qtbot, tmp_path)
    window.show()

    assert window.program_kind == "welcome"
    assert window.program_stack.currentWidget() is window.project_type_picker
    window.project_type_picker.sfc_button.click()

    workbench = window._sfc_workbench
    assert window.program_kind == "sfc"
    assert window.program_stack.currentWidget() is workbench
    assert workbench.parentWidget() is window.program_stack
    assert not workbench.isWindow()
    assert window.sequence_execute_button.text() == "Run SFC"
    assert window.industrial_workspace._sfc_workbench is workbench

    window._switch_to_sequence_context()
    assert window.program_kind == "sequence"
    assert window.program_stack.currentWidget() is window.sequence_workspace
    assert window._sfc_workbench is workbench

    window.close()


def test_new_dialog_and_typed_sfc_save_use_chart_serializer(qtbot, tmp_path, monkeypatch):
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    workbench.editor.add_step()
    destination = tmp_path / "saved.sfc.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(destination), ""))

    assert window.save_project() is True
    assert workbench.path == destination
    assert window.file_path == destination
    assert not workbench.is_dirty
    payload = json.loads(destination.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 3
    assert payload["program_kind"] == "sfc"
    assert len(loads_chart(destination.read_bytes()).steps) == 2
    window.close()


def test_open_detects_sfc_and_does_not_load_sequence_document(qtbot, tmp_path, monkeypatch):
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sequence_button.click()
    destination = tmp_path / "open.sfc.json"
    window.project_type_picker.sfc_button.click()
    window._sfc_workbench.save_project(destination)
    window._switch_to_sequence_context()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(destination), ""))

    window.open_project()

    assert window.program_kind == "sfc"
    assert window.file_path == destination
    assert window._sfc_workbench.path == destination
    assert window.document["blocks"] == [
        {"id": "wait_initial", "type": "wait_time", "duration_ms": 100}
    ]
    window.close()


def test_type_switch_respects_dirty_sfc_cancel_and_active_simulation(qtbot, tmp_path, monkeypatch):
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    workbench.editor.add_step()
    before = workbench.editor.chart()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel
    )

    window._create_project_of_kind("sequence")
    assert window.program_kind == "sfc"
    assert workbench.editor.chart() == before

    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args: (_ for _ in ()).throw(AssertionError("busy SFC must not prompt")),
    )
    workbench._set_running(True)
    window._create_project_of_kind("sequence")
    assert window.program_kind == "sfc"
    assert workbench._simulation_running
    workbench._set_running(False)
    workbench._dirty = False
    window.close()


def test_global_run_and_stop_route_to_sfc_host_controller(qtbot, tmp_path, monkeypatch):
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    calls = []
    monkeypatch.setattr(workbench.host_controller, "_run", lambda: calls.append("run"))
    monkeypatch.setattr(workbench.host_controller.stop_button, "click", lambda: calls.append("stop"))

    window.sequence_execute_button.click()
    assert calls == ["run"]

    monkeypatch.setattr(
        type(workbench.host_controller), "active", property(lambda _self: True)
    )
    window.stop_sequence()
    assert calls == ["run", "stop"]
    window.close()


def test_close_checks_hidden_sfc_lifecycle_without_closing_workbench(qtbot, tmp_path):
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    window._switch_to_sequence_context()
    window.close()

    assert window._sfc_workbench is workbench
    assert not workbench.host_controller._detached


def test_destroying_main_window_disconnects_history_callbacks(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "destroy-preferences.json")
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    workbench.editor.add_step()
    workbench._dirty = False

    window.close()
    window.deleteLater()
    qtbot.waitUntil(lambda: not isValid(window), timeout=1000)


def test_new_button_ignores_qt_checked_payload_and_opens_type_dialog(
    qtbot, tmp_path, monkeypatch
):
    calls = []

    class SignalStub:
        def connect(self, _slot):
            pass

    class DialogStub:
        DialogCode = QDialog.DialogCode

        def __init__(self, parent, *, language):
            calls.append(("init", parent, language))
            self.chosen_kind = "sfc"
            self.open_requested = SignalStub()

        def exec(self):
            calls.append(("exec",))
            return self.DialogCode.Accepted

    window = _window(qtbot, tmp_path)
    monkeypatch.setattr(app_module, "NewProjectDialog", DialogStub)
    monkeypatch.setattr(window, "_create_project_of_kind", lambda kind: calls.append(("kind", kind)))

    window.buttons["new"].click()

    assert [call[0] for call in calls] == ["init", "exec", "kind"]
    assert calls[-1] == ("kind", "sfc")


def test_invalid_staged_sfc_form_survives_context_switch_and_return(
    qtbot, tmp_path, monkeypatch
):
    window = _window(qtbot, tmp_path)
    window.show()
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    inspector = workbench.editor.inspector
    workbench.editor._select("step", workbench.editor._chart.initial_step_id)
    qtbot.waitUntil(lambda: window.industrial_workspace.properties_dock.isVisible())

    inspector.step_name.selectAll()
    qtbot.keyClick(inspector.step_name, Qt.Key.Key_Backspace)
    assert inspector.dirty
    assert inspector.step_name.text() == ""
    committed_chart = workbench.editor._chart

    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    window._switch_to_sequence_context()
    assert window.program_kind == "sequence"
    window._open_sfc_designer()

    assert window.program_kind == "sfc"
    assert workbench.editor._chart is committed_chart
    assert inspector.dirty
    assert inspector.step_name.text() == ""
    assert workbench.is_dirty

    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    window.close()


def test_teach_points_and_tools_remain_owned_by_each_project(
    qtbot, tmp_path, monkeypatch
):
    sequence_point = {
        "id": "sequence_teach_point",
        "name": "Sequence point",
        "pose_mm": {"x": 1.25, "y": 2.5, "z": 3.75},
        "provenance": {"source": "simulation", "calibration_fingerprint": None},
    }
    sfc_point = {
        "id": "sfc_teach_point",
        "name": "SFC point",
        "pose_mm": {"x": -4.0, "y": 5.0, "z": 6.0},
        "provenance": {"source": "simulation", "calibration_fingerprint": None},
    }
    sequence_tool = {
        "id": "sequence_vacuum",
        "name": "Sequence vacuum",
        "do_channel": 1,
        "on_level": True,
        "vacuum_ok_di": None,
        "vacuum_ok_level": True,
        "fault_output_policy": "hold_last",
    }
    sfc_tool = {
        "id": "sfc_vacuum",
        "name": "SFC vacuum",
        "do_channel": 2,
        "on_level": True,
        "vacuum_ok_di": None,
        "vacuum_ok_level": True,
        "fault_output_policy": "set_off",
    }
    window = _window(qtbot, tmp_path)
    window.project_type_picker.sequence_button.click()
    window.editor.add_taught_point(sequence_point)
    window.document["tools"].append(sequence_tool)
    sequence_document = window._sequence_document

    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes
    )
    window._open_sfc_designer()
    workbench = window._sfc_workbench
    assert workbench.new_chart()
    assert window._update_sfc_teach_references(points=[sfc_point], tools=[sfc_tool])

    sfc_mapping = workbench.editor.chart().to_mapping()
    assert [point["id"] for point in sfc_mapping["points"]] == ["sfc_teach_point"]
    assert [tool["id"] for tool in sfc_mapping["tools"]] == ["sfc_vacuum"]
    assert [point["id"] for point in sequence_document["points"]] == [
        "sequence_teach_point"
    ]
    assert [tool["id"] for tool in sequence_document["tools"]] == [
        "sequence_vacuum"
    ]

    window._switch_to_sequence_context()
    assert window.document is sequence_document
    assert [point["id"] for point in window.document["points"]] == [
        "sequence_teach_point"
    ]
    assert [tool["id"] for tool in window.document["tools"]] == [
        "sequence_vacuum"
    ]
    window._open_sfc_designer()
    sfc_mapping = workbench.editor.chart().to_mapping()
    assert [point["id"] for point in sfc_mapping["points"]] == ["sfc_teach_point"]
    assert [tool["id"] for tool in sfc_mapping["tools"]] == ["sfc_vacuum"]

    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    window.close()


def test_close_from_sfc_prompts_for_retained_sequence_inspector_edits(
    qtbot, tmp_path, monkeypatch
):
    window = _window(qtbot, tmp_path)
    window.show()
    window.project_type_picker.sequence_button.click()
    sequence_step = window.editor.tree.topLevelItem(0)
    window.editor.tree.setCurrentItem(sequence_step)
    inspector = window.editor.inspector
    assert inspector._dialog is not None
    duration = inspector._dialog.fields["duration_ms"]
    duration.setValue(duration.value() + 10)
    assert inspector.dirty
    assert window._sequence_document["blocks"][0]["duration_ms"] == 100

    answers = [QMessageBox.StandardButton.Yes]
    prompts = []

    def answer_question(_parent, title, *_args):
        prompts.append(title)
        return answers.pop(0) if answers else QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", answer_question)
    window._open_sfc_designer()
    assert window.program_kind == "sfc"
    assert inspector.dirty

    shutdown_calls = []
    monkeypatch.setattr(
        window.direct_psoc_panel,
        "shutdown",
        lambda: shutdown_calls.append("shutdown") or True,
    )
    window.close()

    assert prompts == ["Unsaved Sequence", "Unsaved Sequence"]
    assert window.isVisible()
    assert inspector.dirty
    assert duration.value() == 110
    assert window._sequence_document["blocks"][0]["duration_ms"] == 100
    assert shutdown_calls == []

    # Leave the Qt fixture clean so its teardown can close without a modal.
    inspector.revert_changes()
    window.close()
