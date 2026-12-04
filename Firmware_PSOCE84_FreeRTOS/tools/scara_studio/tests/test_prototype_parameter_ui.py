from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QDoubleSpinBox, QGroupBox, QScrollArea, QSpinBox
from scara_studio.app import MainWindow
from scara_studio.parameters import SettingsSnapshot
from scara_studio.ui.controller_parameters import (
    ControllerParametersPage,
    settings_apply_blocker,
)
from scara_studio.ui_text import translate

ROOT = Path(__file__).resolve().parents[3]
SETTINGS_FIXTURE = (
    ROOT
    / "docs"
    / "scara_visual_programming"
    / "implementation"
    / "fixtures"
    / "retained_settings_v1.json"
)


def _prototype_snapshot(received: float | None = None) -> SettingsSnapshot:
    source = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    words = list(source["snapshot_words"])
    words[2:4] = [0, 0]
    return SettingsSnapshot.from_words(
        words,
        received_monotonic_s=time.monotonic() if received is None else received,
        prototype_read_only=True,
    )


def test_parameter_fields_are_grouped_in_keyboard_navigable_task_tabs(qtbot):
    page = ControllerParametersPage(language="en")
    qtbot.addWidget(page)

    tabs = page.settings_tabs
    assert tabs.count() == 3
    assert [tabs.tabText(index) for index in range(tabs.count())] == [
        translate("settings.group.motion", "en"),
        translate("settings.group.j1", "en"),
        translate("settings.group.home", "en"),
    ]
    assert not page.findChildren(QScrollArea)
    assert set(page._groups) == {"motion", "j1", "j2", "z", "home"}
    assert set(page._field_controls) == {
        "speed_rpm",
        "acceleration",
        "link1_cm",
        "motor_counts_per_rev",
        "gear_j1",
        "zero_j1_count",
        "j1_min_deg",
        "j1_max_deg",
        "j1_comp_reference_count",
        "j1_count_sign",
        "link2_cm",
        "gear_j2",
        "zero_j2_count",
        "j2_min_deg",
        "j2_max_deg",
        "j2_compensation_count",
        "j2_count_sign",
        "j2_comp_enabled",
        "z_pitch_mm",
        "z_gear",
        "z_zero_count",
        "z_min_count",
        "z_max_count",
        "z_count_sign",
        "home_offset_0",
        "home_offset_1",
        "home_offset_2",
        "synchronized_arrival",
    }

    motion_tab, calibration_tab, home_tab = (
        tabs.widget(index) for index in range(tabs.count())
    )
    assert page._groups["motion"].parentWidget() is motion_tab
    assert all(
        page._groups[key].parentWidget() is calibration_tab
        for key in ("j1", "j2", "z")
    )
    assert page._groups["home"].parentWidget() is home_tab
    assert all(isinstance(group, QGroupBox) for group in page._groups.values())
    assert motion_tab.findChild(QSpinBox, "settings_speed_rpm") is not None
    assert calibration_tab.findChild(QDoubleSpinBox, "settings_link1_cm") is not None
    assert calibration_tab.findChild(QSpinBox, "settings_z_zero_count") is not None
    assert home_tab.findChild(QSpinBox, "settings_home_offset_0") is not None
    assert home_tab.findChild(QSpinBox, "settings_speed_rpm") is None

    tabs.tabBar().setFocus()
    QTest.keyClick(tabs.tabBar(), Qt.Key.Key_Right)
    assert tabs.currentIndex() == 1
    QTest.keyClick(tabs.tabBar(), Qt.Key.Key_Right)
    assert tabs.currentIndex() == 2
    page.set_language("th")
    assert [tabs.tabText(index) for index in range(tabs.count())] == [
        translate("settings.group.motion", "th"),
        translate("settings.group.j1", "th"),
        translate("settings.group.home", "th"),
    ]


def test_prototype_parameter_values_are_visible_but_read_only_and_apply_stays_closed(qtbot):
    page = ControllerParametersPage(language="en")
    qtbot.addWidget(page)
    snapshot = _prototype_snapshot()
    page.set_snapshot(snapshot)

    assert not page.snapshot_notice_label.isHidden()
    assert page.snapshot_notice_label.text() == translate("settings.prototype_read_only", "en")
    assert page.snapshot_generation_label.text() == str(snapshot.generation)
    assert page.snapshot_boot_label.text() == translate(
        "settings.prototype_identity_unavailable", "en"
    )
    assert page.snapshot_crc_label.text() == f"0x{snapshot.settings_crc32:08X}"
    assert page.findChild(QSpinBox, "settings_speed_rpm").value() == (
        snapshot.parameters.speed_rpm
    )
    assert page.findChild(QSpinBox, "settings_acceleration").value() == (
        snapshot.parameters.acceleration
    )
    assert page.findChild(QDoubleSpinBox, "settings_link1_cm").value() == (
        float(snapshot.parameters.calibration["link1_cm"])
    )
    assert page.findChild(QSpinBox, "settings_home_offset_0").value() == (
        snapshot.parameters.calibration["home_offset_counts"][0]
    )
    assert page.findChild(QSpinBox, "settings_home_offset_1").value() == (
        snapshot.parameters.calibration["home_offset_counts"][1]
    )
    assert page.findChild(QSpinBox, "settings_home_offset_2").value() == (
        snapshot.parameters.calibration["home_offset_counts"][2]
    )
    assert all(not control.isEnabled() for control in page._field_controls.values())
    assert page.reset_button.isEnabled() is False
    assert page.apply_button.isEnabled() is False

    # A stale caller cannot open the GUI gate by passing None.
    page.set_apply_gate(None)
    assert page._gate_reason_key == "settings.gate.prototype_read_only"
    assert page.apply_button.isEnabled() is False
    assert settings_apply_blocker(None, snapshot, None, time.monotonic()) == (
        "settings.gate.prototype_read_only"
    )
    emitted = QSignalSpy(page.apply_requested)
    page.apply_button.click()
    assert emitted.count() == 0

    page.set_language("th")
    assert page.snapshot_notice_label.text() == translate(
        "settings.prototype_read_only", "th"
    )
    assert page.candidate_state_label.text() == translate(
        "settings.prototype_values_read_only", "th"
    )
    assert page.gate_reason_label.text() == translate("settings.gate.prototype_read_only", "th")
    assert page.apply_button.isEnabled() is False


def test_opcua_settings_read_is_denied_without_a_legacy_read(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._monitor_requested = True
    window._legacy_telemetry_requested = True
    window._monitor_connected = True

    class Worker:
        def __init__(self):
            self.settings_read_calls = 0
            self.running = True

        def isRunning(self):
            return self.running

        def read_settings_snapshot(self):
            self.settings_read_calls += 1
            return True

        def stop_monitor(self):
            self.running = False

        def wait(self, _timeout_ms):
            return True

    worker = Worker()
    window.monitor_worker = worker
    window.legacy_telemetry_worker = worker
    window._request_controller_settings()
    page = window.controller_parameters_page
    assert not window._settings_read_pending
    assert page.read_button.isEnabled()
    assert worker.settings_read_calls == 0
    assert window.monitor_worker is window.legacy_telemetry_worker
    assert window._monitor_requested
    assert window._legacy_telemetry_requested
    assert "OPC UA monitor transport does not expose controller settings" in (
        page.read_status_label.text()
    )
    assert not page.apply_button.isEnabled()
    assert not page.reset_button.isEnabled()
    window.close()
