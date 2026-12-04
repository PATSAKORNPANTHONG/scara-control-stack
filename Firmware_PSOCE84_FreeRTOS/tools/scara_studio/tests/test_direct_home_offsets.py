from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QAbstractScrollArea

from scara_studio.app import MainWindow
from scara_studio.ui.psoc_direct_panel import (
    DirectPsocPanel,
    _DirectPsocWorker,
)
from test_psoc_direct_panel import _axis_ready_snapshot, _offline_panel


def test_bundled_home_targets_and_per_axis_user_edits_are_retained(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    assert panel.home_target_spin.value() == -54_000
    assert panel.home_speed_spin.value() == 300
    assert panel.speed_spin.value() == 300

    panel.home_target_spin.setValue(-50_001)
    panel.home_speed_spin.setValue(24)
    panel.axis_combo.setCurrentIndex(panel.axis_combo.findData(1))
    assert panel.home_target_spin.value() == 187_000
    assert panel.home_speed_spin.value() == 300

    panel.home_target_spin.setValue(188_001)
    panel.home_speed_spin.setValue(25)
    panel.axis_combo.setCurrentIndex(panel.axis_combo.findData(2))
    assert panel.home_target_spin.value() == 650_000
    assert panel.home_speed_spin.value() == 300

    panel.home_target_spin.setValue(651_001)
    panel.home_speed_spin.setValue(26)
    panel.axis_combo.setCurrentIndex(panel.axis_combo.findData(0))
    assert panel.home_target_spin.value() == -50_001
    assert panel.home_speed_spin.value() == 24
    panel.axis_combo.setCurrentIndex(panel.axis_combo.findData(1))
    assert panel.home_target_spin.value() == 188_001
    assert panel.home_speed_spin.value() == 25
    panel.axis_combo.setCurrentIndex(panel.axis_combo.findData(2))
    assert panel.home_target_spin.value() == 651_001
    assert panel.home_speed_spin.value() == 26

    assert panel.shutdown()


def test_drives_calibration_summary_distinguishes_stored_homing_and_offset_speed(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    summary = panel.home_calibration_summary_label.text()
    assert summary == "Offsets J1 -54,000 · J2 187,000 · J3 650,000 counts"
    tooltip = panel.home_calibration_summary_label.toolTip()
    assert "tools/scara_kinematics.json" in tooltip
    assert "not loaded automatically" in tooltip
    assert "-54,000" in summary
    assert "J1 60, J2 60, J3 180 RPM" in tooltip
    assert "Local profile seek RPM" in tooltip
    assert "not read from the drive" in tooltip
    assert "leaves the drive's stored Home Speed unchanged" in tooltip
    assert "Offset RPM field applies only to the offset move" in tooltip
    assert "-21,000 J2 counts per -123,060 J1 counts" in tooltip
    assert panel.home_config_status_label.text() == "Home config: not read (automatic)"
    assert "reads it and waits for a matching DONE" in panel.home_config_status_label.toolTip()

    panel.set_language("th")
    thai_tooltip = panel.home_calibration_summary_label.toolTip()
    assert "tools/scara_kinematics.json" in thai_tooltip
    assert "ไม่ได้อ่านจากไดรฟ์" in thai_tooltip
    assert "ไม่เปลี่ยนค่า Home Speed ที่เก็บในไดรฟ์" in thai_tooltip
    assert panel.shutdown()


@pytest.mark.parametrize(("width", "height"), ((1280, 800), (853, 533)))
def test_home_controls_are_readable_and_reachable_in_the_direct_workspace(
    qtbot, width, height, tmp_path
):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    shell = window.industrial_workspace
    codesys_mode = window.editor.mode_combo.findData("codesys")
    direct_mode = window.editor.mode_combo.findData("direct_psoc")
    assert codesys_mode >= 0 and direct_mode >= 0
    window.editor.mode_combo.setCurrentIndex(codesys_mode)
    shell.project_tree.setCurrentItem(shell._page_items["nav_drives"])
    assert window.workspace_tabs.currentWidget() is window.direct_psoc_panel
    window.editor.mode_combo.setCurrentIndex(direct_mode)
    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    shell.project_tree.setCurrentItem(shell._page_items["nav_drives"])

    panel = window.direct_psoc_panel
    assert window.workspace_tabs.currentWidget() is panel
    assert panel.tabs.currentWidget() is panel.drives_page
    window.resize(width, height)
    window.show()
    qtbot.wait(50)

    assert shell.project_tree.isVisibleTo(window)
    assert panel.drives_scroll_area.isVisible()
    assert panel.drives_scroll_area.horizontalScrollBar().maximum() == 0
    if width < 1000:
        assert panel.drives_scroll_area.verticalScrollBar().maximum() > 0

    viewport = panel.drives_scroll_area.viewport()
    panel.drives_scroll_area.ensureWidgetVisible(panel.home_form_container)
    qtbot.wait(10)
    assert panel.home_form_container.isVisible()
    form_rect = QRect(
        panel.home_form_container.mapTo(viewport, QPoint(0, 0)),
        panel.home_form_container.size(),
    )
    assert viewport.rect().contains(form_rect)

    home_fields = (
        panel._home_target_label,
        panel.home_target_spin,
        panel._home_speed_label,
        panel.home_speed_spin,
    )
    for widget in home_fields:
        assert widget.isVisible()
        assert widget.height() >= 28
        assert widget.fontMetrics().height() <= widget.height()
    for widget in (panel.home_target_spin, panel.home_speed_spin):
        line_edit = widget.lineEdit()
        assert line_edit is not None
        assert (
            line_edit.fontMetrics().horizontalAdvance(line_edit.displayText())
            <= line_edit.contentsRect().width()
        )
    assert panel.home_target_spin.text() == "-54000"

    def home_rect(widget):
        return QRect(widget.mapTo(panel.home_group, QPoint(0, 0)), widget.size())

    target_label_rect = home_rect(panel._home_target_label)
    target_input_rect = home_rect(panel.home_target_spin)
    speed_label_rect = home_rect(panel._home_speed_label)
    speed_input_rect = home_rect(panel.home_speed_spin)
    assert not target_label_rect.intersects(target_input_rect)
    assert not speed_label_rect.intersects(speed_input_rect)
    assert target_label_rect.bottom() < speed_label_rect.top()
    assert target_input_rect.bottom() < speed_input_rect.top()

    content_bottom = panel.home_group.contentsRect().bottom()
    for widget in (
        panel._home_target_label,
        panel.home_target_spin,
        panel._home_speed_label,
        panel.home_speed_spin,
        panel.read_home_config_button,
        panel.home_offset_button,
        panel.home_config_status_label,
        panel.home_calibration_summary_label,
        panel.home_reference_status_label,
    ):
        bottom = widget.mapTo(panel.home_group, QPoint(0, widget.height())).y()
        assert bottom <= content_bottom + 1
    for mask in (0, 0b011, 0b111):
        panel._on_reference_state_changed(mask)
        reference_label = panel.home_reference_status_label
        assert reference_label.minimumSizeHint().height() <= reference_label.height()
        assert "21,000 J2 counts per -123,060 J1 counts" in reference_label.toolTip()

    scroll_ancestors = []
    ancestor = panel.home_group.parentWidget()
    while ancestor is not None:
        if isinstance(ancestor, QAbstractScrollArea):
            scroll_ancestors.append(ancestor)
        ancestor = ancestor.parentWidget()
    assert scroll_ancestors == [panel.drives_scroll_area]

    for widget in (
        panel.read_home_config_button,
        panel.home_offset_button,
        panel.home_offset_all_button,
        panel.home_config_status_label,
        panel.home_calibration_summary_label,
        panel.home_reference_status_label,
    ):
        panel.drives_scroll_area.ensureWidgetVisible(widget)
        qtbot.wait(10)
        item_rect = QRect(widget.mapTo(viewport, QPoint(0, 0)), widget.size())
        assert viewport.rect().contains(item_rect)
    assert panel.shutdown()
    window.close()


def test_reference_status_only_reports_j2_compensation_after_both_references(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel._on_reference_state_changed(0b001)
    assert panel._t("coupling_waiting") in panel.home_reference_status_label.text()
    assert panel._t("coupling_active") not in panel.home_reference_status_label.text()
    assert "21,000 J2 counts per -123,060 J1 counts" in panel.home_reference_status_label.toolTip()

    panel._on_reference_state_changed(0b011)
    assert panel._t("coupling_active") in panel.home_reference_status_label.text()

    panel._on_reference_state_changed(None)
    assert panel._t("reference_state_unknown") in panel.home_reference_status_label.text()
    assert panel.shutdown()


def test_worker_publishes_reference_mask_changes_without_poll_spam(qtbot):
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    published = []
    worker.reference_state_changed.connect(published.append)
    service = SimpleNamespace(referenced_axis_mask=0b001)

    last = worker._publish_reference_state(service, object())
    assert published == [0b001]
    assert worker._publish_reference_state(service, last) == last
    assert published == [0b001]

    service.referenced_axis_mask = 0b011
    last = worker._publish_reference_state(service, last)
    assert last == 0b011
    assert published == [0b001, 0b011]


def test_stop_cancels_pending_home_offset_before_any_cmd10_dispatch(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    event_log = []
    panel.status_changed.connect(event_log.append)

    panel.home_offset_button.click()
    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_hold"
    assert worker.actions[0][:2] == ("teach_drive_state", (True, 0x0007))

    panel._send_stop()

    assert panel._home_offset_flow is None
    assert worker.actions[-1][0] == "stop"
    assert not any(
        action[0] == "submit" and action[1][0] == "home_offset"
        for action in worker.actions
    )
    assert any(
        "stage=cancel" in message and "reason=stop_requested" in message
        for message in event_log
    )
    assert panel.shutdown()
