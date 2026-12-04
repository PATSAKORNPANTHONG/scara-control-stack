from PySide6.QtTest import QSignalSpy
from scara_studio.ui.teach_drive_controls import TeachDriveControls


def _ready_controls(qtbot):
    controls = TeachDriveControls(language="en")
    qtbot.addWidget(controls)
    controls.set_controller_state(
        can_release=True,
        can_hold=True,
        reason="",
        axis_states=("Stopped", "Stopped", "Offline"),
    )
    controls.show()
    return controls


def test_release_requires_two_presses_within_five_seconds(qtbot):
    controls = _ready_controls(qtbot)
    released = QSignalSpy(controls.release_requested)

    assert controls.selected_mask == 0x03
    assert not controls.axis_checkboxes[2].isChecked()
    controls.release_button.click()
    assert released.count() == 0
    qtbot.wait(2900)
    controls.set_controller_state(
        can_release=True,
        can_hold=True,
        reason="",
        axis_states=("Stopped", "Stopped", "Offline"),
    )
    qtbot.wait(2300)
    assert controls.release_button.toolTip() == ""
    controls.release_button.click()
    assert released.count() == 0
    controls.release_button.click()
    assert released.count() == 1
    assert released.at(0)[0] == 0x03


def test_selection_change_cancels_release_confirmation_and_emits_mask(qtbot):
    controls = _ready_controls(qtbot)
    released = QSignalSpy(controls.release_requested)
    selection = QSignalSpy(controls.selection_changed)

    controls.release_button.click()
    controls.axis_checkboxes[2].click()
    assert controls.selected_mask == 0x07
    assert selection.count() == 1
    assert selection.at(0)[0] == 0x07

    controls.release_button.click()
    assert released.count() == 0
    controls.release_button.click()
    assert released.count() == 1
    assert released.at(0)[0] == 0x07


def test_blocked_controller_state_cancels_release_confirmation(qtbot):
    controls = _ready_controls(qtbot)
    released = QSignalSpy(controls.release_requested)

    controls.release_button.click()
    controls.set_controller_state(
        can_release=False,
        can_hold=False,
        reason="Controller disconnected",
        axis_states=("Unknown", "Unknown", "Unknown"),
    )
    assert not controls.release_button.isEnabled()
    controls.set_controller_state(
        can_release=True,
        can_hold=True,
        reason="",
        axis_states=("Stopped", "Stopped", "Offline"),
    )
    controls.release_button.click()
    assert released.count() == 0
    controls.release_button.click()
    assert released.count() == 1


def test_hold_all_emits_all_axes_without_emitting_release(qtbot):
    controls = _ready_controls(qtbot)
    held = QSignalSpy(controls.hold_requested)
    released = QSignalSpy(controls.release_requested)

    controls.hold_selected_button.click()
    assert held.count() == 1
    assert held.at(0)[0] == 0x03

    controls.hold_all_button.click()

    assert held.count() == 2
    assert held.at(1)[0] == 0x07
    assert released.count() == 0


def test_disabled_actions_do_not_dispatch_and_mask_zero_blocks_selected(qtbot):
    controls = TeachDriveControls(language="en")
    qtbot.addWidget(controls)
    released = QSignalSpy(controls.release_requested)
    held = QSignalSpy(controls.hold_requested)

    assert not controls.release_button.isEnabled()
    assert not controls.hold_selected_button.isEnabled()
    assert not controls.hold_all_button.isEnabled()
    controls.release_button.click()
    controls.hold_selected_button.click()
    assert released.count() == 0
    assert held.count() == 0

    controls.set_controller_state(
        can_release=True,
        can_hold=True,
        reason="",
        axis_states=("Stopped", "Stopped", "Stopped"),
    )
    for checkbox in controls.axis_checkboxes:
        checkbox.setChecked(False)
    assert controls.selected_mask == 0
    assert not controls.release_button.isEnabled()
    assert not controls.hold_selected_button.isEnabled()
    assert controls.hold_all_button.isEnabled()

    controls.release_button.click()
    controls.hold_selected_button.click()
    assert released.count() == 0
    assert held.count() == 0
    controls.hold_all_button.click()
    assert held.count() == 1
    assert held.at(0)[0] == 0x07


def test_state_refresh_only_updates_labels_and_bilingual_layout_resizes(qtbot):
    controls = _ready_controls(qtbot)
    released = QSignalSpy(controls.release_requested)
    held = QSignalSpy(controls.hold_requested)
    selection = QSignalSpy(controls.selection_changed)

    controls.set_controller_state(
        can_release=True,
        can_hold=True,
        reason="Fresh controller sample",
        axis_states=("Stopped", "Moving", "Offline"),
    )
    assert [label.text() for label in controls.axis_state_labels] == [
        "Stopped", "Moving", "Offline"
    ]
    assert controls.reason_label.text() == "Fresh controller sample"
    assert released.count() == held.count() == selection.count() == 0

    for language, expected_release in (("en", "Release selected"), ("th", "คลายแกนที่เลือก")):
        controls.set_language(language)
        controls.resize(620, 150)
        qtbot.wait(10)
        assert controls.release_button.text() == expected_release
        assert controls.release_button.height() <= 32
        assert controls.hold_all_button.height() <= 32
        assert controls.hold_all_button.geometry().right() < controls.width()
        controls.resize(900, 150)
        qtbot.wait(10)
        assert controls.release_button.text() == expected_release
        assert controls.reason_label.text() == "Fresh controller sample"

    controls = TeachDriveControls(language="en")
    qtbot.addWidget(controls)
    assert [label.text() for label in controls.axis_state_labels] == ["Unknown"] * 3
    controls.set_language("th")
    assert [label.text() for label in controls.axis_state_labels] == ["ไม่ทราบ"] * 3
