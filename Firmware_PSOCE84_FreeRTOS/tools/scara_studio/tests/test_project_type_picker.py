from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QDialog

from scara_studio.ui.project_type_picker import NewProjectDialog, ProjectTypePicker


def test_picker_does_not_choose_a_type_until_requested(qtbot):
    picker = ProjectTypePicker()
    qtbot.addWidget(picker)
    sequence_spy = QSignalSpy(picker.kind_selected)
    open_spy = QSignalSpy(picker.open_requested)

    assert picker.chosen_kind is None
    assert sequence_spy.count() == 0
    assert open_spy.count() == 0

    picker.sequence_button.click()
    assert sequence_spy.count() == 1
    assert sequence_spy.at(0) == ["sequence"]


def test_picker_emits_sfc_and_open_existing_requests(qtbot):
    picker = ProjectTypePicker()
    qtbot.addWidget(picker)
    kind_spy = QSignalSpy(picker.kind_selected)
    open_spy = QSignalSpy(picker.open_requested)

    picker.sfc_button.click()
    picker.open_existing_button.click()

    assert kind_spy.count() == 1
    assert kind_spy.at(0) == ["sfc"]
    assert open_spy.count() == 1
    assert picker.chosen_kind == "sfc"


def test_picker_cards_are_keyboard_activatable(qtbot):
    picker = ProjectTypePicker()
    qtbot.addWidget(picker)
    picker.show()
    spy = QSignalSpy(picker.kind_selected)

    picker.sfc_button.setFocus()
    qtbot.keyClick(picker.sfc_button, Qt.Key.Key_Space)

    assert spy.count() == 1
    assert spy.at(0) == ["sfc"]


def test_picker_labels_follow_english_and_thai_language(qtbot):
    picker = ProjectTypePicker(language="en")
    qtbot.addWidget(picker)

    assert picker.sequence_title.text() == "Sequence"
    assert picker.sequence_subtitle.text() == "Linear blocks"
    assert picker.sfc_subtitle.text() == "Steps and conditions"
    assert picker.open_existing_button.text() == "Open an existing project"
    assert picker.sequence_button.accessibleName()
    assert picker.sfc_button.accessibleName()

    picker.set_language("th")
    assert "ลำดับ" in picker.sequence_description.text()
    assert "ขั้นตอน" in picker.sfc_subtitle.text()
    assert "เปิดโปรเจกต์" in picker.open_existing_button.text()


def test_new_project_dialog_keeps_kind_none_on_cancel(qtbot):
    dialog = NewProjectDialog()
    qtbot.addWidget(dialog)

    assert dialog.chosen_kind is None
    dialog.cancel_button.click()

    assert dialog.chosen_kind is None
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_new_project_dialog_accepts_selected_kind(qtbot):
    dialog = NewProjectDialog(language="th")
    qtbot.addWidget(dialog)

    dialog.picker.sequence_button.click()

    assert dialog.chosen_kind == "sequence"
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_new_project_dialog_forwards_open_existing_and_dismisses(qtbot):
    dialog = NewProjectDialog()
    qtbot.addWidget(dialog)
    spy = QSignalSpy(dialog.open_requested)

    dialog.picker.open_existing_button.click()

    assert spy.count() == 1
    assert dialog.chosen_kind is None
    assert dialog.result() == QDialog.DialogCode.Rejected


def test_ask_returns_selected_kind(monkeypatch):
    def choose_sfc(dialog):
        assert dialog.picker.language == "th"
        dialog.picker.sfc_button.click()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(NewProjectDialog, "exec", choose_sfc)

    assert NewProjectDialog.ask(language="th") == "sfc"


@pytest.mark.parametrize("language", ["en", "th"])
@pytest.mark.parametrize("size", [(800, 500), (1280, 900)])
def test_dialog_layout_fits_supported_window_sizes(qtbot, language, size):
    dialog = NewProjectDialog(language=language)
    qtbot.addWidget(dialog)
    dialog.resize(*size)
    dialog.show()
    qtbot.wait(20)

    picker = dialog.picker
    assert dialog.size().width() == size[0]
    assert dialog.size().height() == size[1]
    assert picker.sequence_button.geometry().right() < picker.sfc_button.geometry().left()
    assert picker.sequence_button.geometry().height() >= 176
    assert picker.sequence_button.geometry().bottom() < picker.open_existing_button.geometry().top()
    assert dialog.cancel_button.isVisible()
    for button, labels in (
        (
            picker.sequence_button,
            (picker.sequence_title, picker.sequence_subtitle, picker.sequence_description),
        ),
        (picker.sfc_button, (picker.sfc_title, picker.sfc_subtitle, picker.sfc_description)),
    ):
        assert button.isVisible()
        for label in labels:
            assert label.height() > 0
            assert label.geometry().bottom() < button.height()

