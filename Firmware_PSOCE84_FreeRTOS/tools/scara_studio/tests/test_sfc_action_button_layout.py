"""Entry-action editing stays discoverable inside the embedded Properties dock."""
import pytest
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QDialog

from scara_studio.app import MainWindow
from scara_studio.ui.sequence_editor import SequenceEditor


@pytest.mark.parametrize("size", [(1280, 800), (1440, 900)])
def test_action_button_visible_above_list_and_opens_editor(qtbot, tmp_path, monkeypatch, size):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    window.project_type_picker.sfc_button.click()
    editor = window._sfc_workbench.editor
    chart = editor.chart()
    editor._select("step", chart.initial_step_id)
    qtbot.wait(30)
    inspector = editor.inspector
    button = inspector.edit_actions_button
    viewport = inspector.form_scroll.viewport()
    assert button.isVisibleTo(window)
    assert viewport.rect().contains(button.mapTo(viewport, button.rect().center()))
    assert button.mapTo(inspector.step_page, QPoint(0, 0)).y() < inspector.actions.y()
    opened = []

    def cancel_dialog(dialog):
        opened.append(dialog.windowTitle())
        action_editor = dialog.findChild(SequenceEditor)
        assert action_editor is not None and action_editor.isEnabled()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", cancel_dialog)
    button.click()
    assert opened == [f"Entry actions · {chart.steps[0].name}"]
    assert editor.chart() == chart
    window.close()
