from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, QPoint, QRect, Qt
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import (
    QApplication,
    QAbstractScrollArea,
    QDoubleSpinBox,
    QLabel,
    QPushButton,
)

from scara_studio.app import MainWindow
from scara_studio.live_monitor import LiveStatus
from scara_studio.protocol import ControlResult, RuntimeSnapshot
from scara_studio.ui.industrial_theme import COLORS
from scara_studio.psoc_direct import (
    DISABLED_DO_CHANNELS,
    DIRECT_MAP_VERSION,
    DO_RELAY_SYNC_READY,
    DirectPsocSnapshot,
)


ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def _load_example(window: MainWindow) -> None:
    window._set_program_kind("sequence")
    window.editor.set_document(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    window._document_changed()
    window._load_draft_for_simulation()
    window._tick()


def _node(window: MainWindow, node_id: str) -> dict:
    return window.editor._by_id[node_id]


def _main_window_for_logical_screen(settings_path, monkeypatch, size) -> MainWindow:
    class SimulatedScreen:
        def availableGeometry(self):
            return QRect(0, 0, *size)

    with monkeypatch.context() as screen_patch:
        screen_patch.setattr(QApplication, "primaryScreen", lambda: SimulatedScreen())
        window = MainWindow(settings_path=settings_path)
        # These legacy geometry cases exercise the Sequence workspace. Startup
        # project choice is covered separately by the SFC workspace tests.
        window._set_program_kind("sequence")
        return window


def _assert_visible_rows(view, count: int) -> None:
    assert view.verticalScrollBar().maximum() == 0
    for row in range(count):
        item = view.topLevelItem(row) if hasattr(view, "topLevelItem") else None
        if item is not None:
            rect = view.visualItemRect(item)
        else:
            rect = view.visualRect(view.model().index(row, 0))
        assert rect.isValid()
        assert view.viewport().visibleRegion().contains(rect)


def _assert_bounded_table_rows(table, count: int, visible_count: int, qtbot) -> None:
    assert table.rowCount() == count
    assert table.horizontalScrollBar().maximum() == 0
    scroll = table.verticalScrollBar()
    assert scroll.maximum() > 0

    def visible_rows() -> list[int]:
        return [
            row
            for row in range(count)
            if table.viewport().visibleRegion().contains(
                table.visualRect(table.model().index(row, 0))
            )
        ]

    scroll.setValue(scroll.minimum())
    qtbot.wait(0)
    assert visible_rows() == list(range(visible_count))

    scroll.setValue(scroll.maximum())
    qtbot.wait(0)
    assert visible_rows() == list(range(count - visible_count, count))


def _assert_no_scroll_area_ancestor(view) -> None:
    parent = view.parentWidget()
    while parent is not None:
        assert not isinstance(parent, QAbstractScrollArea), (
            f"unexpected nested scroll area: {parent.objectName() or parent.metaObject().className()}"
        )
        parent = parent.parentWidget()


def _valid_live_status(received_monotonic_s: float) -> LiveStatus:
    fingerprint = 0x1234ABCD
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=42,
        session_id=7,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=3,
        active_crc32=0x9876,
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0x5678,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
        snapshot_generation=2,
    )
    runtime = RuntimeSnapshot(
        generation=2,
        boot_id=42,
        session_id=7,
        run_id=0,
        program_revision=3,
        image_crc32=0x9876,
        program_state=1,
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
        pose_um=(12500, -23750, 81000),
        calibration_fingerprint=fingerprint,
        tool_fingerprint=0x5678,
        completed_source_ordinal=0,
        completed_occurrence_ordinal=0,
        flags=0b11,
        feedback_age_ms=80,
        uptime_ms=1000,
    )
    return LiveStatus(control, runtime, received_monotonic_s)


def test_direct_output_display_defaults_preserve_project_aliases(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel

    assert [panel.digital_table.item(channel, 0).text() for channel in range(4)] == [
        "DO1 · Conveyor",
        "DO2 · Vacuum pump",
        "DO3 · Sucking solenoid",
        "DO4 · Release solenoid",
    ]
    assert "do_names" not in window.document

    window.document["do_names"] = {"2": "Custom vacuum", "4": "Custom release"}
    window._sync_direct_do_names()

    assert [panel.digital_table.item(channel, 0).text() for channel in range(4)] == [
        "DO1 · Conveyor",
        "DO2 · Custom vacuum",
        "DO3 · Sucking solenoid",
        "DO4 · Custom release",
    ]
    assert window.document["do_names"] == {
        "2": "Custom vacuum",
        "4": "Custom release",
    }
    window.close()


def _contrast_ratio(foreground: str, background: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
                  for value in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_industrial_theme_normal_text_and_status_states_meet_contrast_target():
    light_surfaces = (
        COLORS["background"], COLORS["surface"], COLORS["panel_header"],
        COLORS["selection"], COLORS["running"],
    )
    for foreground in (
        COLORS["text"], COLORS["secondary_text"], COLORS["accent"],
        COLORS["fault"], COLORS["warning"], COLORS["good"], COLORS["disabled"],
    ):
        for background in light_surfaces:
            assert _contrast_ratio(foreground, background) >= 4.5, (
                f"{foreground} on {background} does not meet 4.5:1"
            )
    assert _contrast_ratio("#FFFFFF", COLORS["fault"]) >= 4.5
    assert _contrast_ratio("#FFFFFF", COLORS["accent"]) >= 4.5


def test_navigation_and_backend_switching_do_not_start_controller_work(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(20)

    requests: list[tuple] = []
    monkeypatch.setattr(
        window.direct_psoc_panel,
        "_request_action",
        lambda kind, *args, **kwargs: requests.append((kind, args, kwargs)) or True,
    )
    simulation_snapshot = window.simulation.snapshot()
    simulation_events = window.simulation.events()

    navigation = window.industrial_workspace
    for key in ("nav_monitor", "nav_trends", "nav_analog_io", "nav_drives", "nav_program"):
        navigation.project_tree.setCurrentItem(navigation._page_items[key])
        qtbot.wait(0)

    mode_index = window.editor.mode_combo.findData("direct_psoc")
    assert mode_index >= 0
    window.editor.mode_combo.setCurrentIndex(mode_index)
    navigation.refresh_controller_controls()

    assert window.editor.execution_mode == "direct_psoc"
    assert window.direct_psoc_panel._worker is None
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    assert requests == []
    assert window.simulation.snapshot() == simulation_snapshot
    assert window.simulation.events() == simulation_events
    window.close()


@pytest.mark.parametrize("size", [(1280, 800), (1366, 768), (1280, 720)])
def test_controller_stop_stays_inside_the_fixed_top_bar(qtbot, tmp_path, monkeypatch, size):
    window = _main_window_for_logical_screen(tmp_path / "preferences.json", monkeypatch, size)
    qtbot.addWidget(window)
    window.resize(*size)
    window.show()
    qtbot.wait(25)

    stop = window.industrial_workspace.stop_button
    bar = stop.parentWidget()
    assert stop.text() == "STOP ALL"
    assert stop.accessibleName() == "STOP ALL"
    assert stop.isVisibleTo(window)
    assert stop.height() >= 36
    assert stop.width() >= 64
    assert bar.rect().contains(stop.geometry())
    stop_in_window = QRect(stop.mapTo(window, QPoint(0, 0)), stop.size())
    assert window.rect().contains(stop_in_window)

    for language in ("en", "th"):
        window.language_combo.setCurrentIndex(window.language_combo.findData(language))
        qtbot.wait(0)
        assert stop.text() == "STOP ALL"
        assert stop.isVisibleTo(window)
        assert bar.rect().contains(stop.geometry())
        stop_in_window = QRect(stop.mapTo(window, QPoint(0, 0)), stop.size())
        assert window.rect().contains(stop_in_window)
    window.close()


def test_properties_dock_keeps_its_default_width_across_workspace_navigation(qtbot, tmp_path, monkeypatch):
    window = _main_window_for_logical_screen(
        tmp_path / "preferences.json", monkeypatch, (1280, 800)
    )
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(25)

    shell = window.industrial_workspace
    dock = shell.properties_dock
    assert dock.minimumWidth() >= 300
    code_sys_index = window.editor.mode_combo.findData("codesys")
    direct_index = window.editor.mode_combo.findData("direct_psoc")
    assert code_sys_index >= 0 and direct_index >= 0
    pages = (
        ("nav_program", code_sys_index),
        ("nav_digital_io", direct_index),
        ("nav_analog_io", direct_index),
        ("nav_drives", direct_index),
        ("nav_diagnostics", direct_index),
        ("nav_monitor", code_sys_index),
        ("nav_parameters", code_sys_index),
        ("nav_teach", code_sys_index),
    )
    for page, mode_index in pages:
        window.editor.mode_combo.setCurrentIndex(mode_index)
        shell.project_tree.setCurrentItem(shell._page_items[page])
        qtbot.wait(5)
        if dock.isVisibleTo(window):
            assert dock.width() >= 300, (page, dock.width())
            title_width = QFontMetricsF(dock.font()).horizontalAdvance(dock.windowTitle())
            assert title_width <= dock.width() - 32, (page, dock.windowTitle(), dock.width())

    assert window.direct_psoc_panel._worker is None
    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    window.close()


def test_properties_dock_auto_hides_narrow_and_preserves_explicit_hide(qtbot, tmp_path, monkeypatch):
    window = _main_window_for_logical_screen(
        tmp_path / "preferences.json", monkeypatch, (1100, 800)
    )
    qtbot.addWidget(window)
    window.resize(1100, 800)
    window.show()
    qtbot.wait(25)
    dock = window.industrial_workspace.properties_dock
    assert window.width() < 1200
    assert dock.isHidden()

    window.resize(1280, 800)
    qtbot.wait(25)
    assert window.width() >= 1200
    assert dock.isVisibleTo(window)
    assert dock.minimumWidth() >= 300
    assert dock.width() >= 300

    dock.hide()
    window.resize(1100, 800)
    qtbot.wait(25)
    window.resize(1280, 800)
    qtbot.wait(25)
    assert dock.isHidden()
    window.close()


@pytest.mark.parametrize("language", ("en", "th"))
def test_program_and_digital_io_rows_fit_1280x800_without_nested_scroll_or_horizontal_overflow(
    qtbot, tmp_path, monkeypatch, language
):
    window = _main_window_for_logical_screen(tmp_path / "preferences.json", monkeypatch, (1280, 800))
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    template = example["blocks"][0]["children"][8]
    example["blocks"] = [
        {**template, "id": f"viewport_wait_{index}", "duration_ms": 100 + index}
        for index in range(12)
    ]
    example["do_names"] = {"4": "Motor 1"}
    window.editor.set_document(example)
    window._document_changed()
    window._sync_direct_do_names()
    window._load_draft_for_simulation()
    window._tick()

    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(30)
    window.language_combo.setCurrentIndex(window.language_combo.findData(language))
    qtbot.wait(10)

    shell = window.industrial_workspace
    assert shell.messages_dock.isHidden()
    assert shell.project_dock.width() >= 200
    stop = shell.stop_button
    assert stop.text() == "STOP ALL"
    assert stop.isVisibleTo(window)
    assert stop.parentWidget().rect().contains(stop.geometry())
    assert window.rect().contains(QRect(stop.mapTo(window, QPoint(0, 0)), stop.size()))

    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    qtbot.wait(10)
    sequence = window.editor.tree
    assert sequence.topLevelItemCount() == 12
    _assert_no_scroll_area_ancestor(sequence)
    _assert_visible_rows(sequence, 12)
    assert sequence.horizontalScrollBar().maximum() == 0

    direct_index = window.editor.mode_combo.findData("direct_psoc")
    assert direct_index >= 0
    window.editor.mode_combo.setCurrentIndex(direct_index)
    assert window.editor.execution_mode == "direct_psoc"
    shell.refresh_controller_controls()
    shell.project_tree.setCurrentItem(shell._page_items["nav_digital_io"])
    qtbot.wait(10)
    assert window.workspace_tabs.currentWidget() is window.direct_psoc_panel
    panel = window.direct_psoc_panel
    di_table = panel.di_status_table
    assert di_table.rowCount() == 16
    _assert_no_scroll_area_ancestor(di_table)
    _assert_bounded_table_rows(di_table, 16, 6, qtbot)
    assert di_table.horizontalHeader().length() <= di_table.viewport().width()

    do_table = panel.digital_table
    assert do_table.rowCount() == 4
    _assert_no_scroll_area_ancestor(do_table)
    _assert_visible_rows(do_table, 4)
    assert do_table.horizontalScrollBar().maximum() == 0
    assert do_table.horizontalHeader().length() <= do_table.viewport().width()
    assert len(panel.do_on_buttons) == 4
    assert len(panel.do_off_buttons) == 4
    do_button_names = {
        button.accessibleName()
        for button in panel.findChildren(QPushButton)
        if button.accessibleName().startswith("DO")
        and button.accessibleName().endswith((" ON", " OFF"))
    }
    assert do_button_names == {
        f"DO{channel} {state}"
        for channel in range(1, 5)
        for state in ("ON", "OFF")
    }
    for channel, combo in window.direct_psoc_panel.hardware_status_combos.items():
        assert combo.isVisibleTo(window), f"DO{channel + 1} hardware status is clipped"
        assert combo.width() <= do_table.columnWidth(8)
        for index in range(combo.count()):
            label_width = QFontMetricsF(combo.font()).horizontalAdvance(combo.itemText(index))
            assert label_width + 28 <= combo.width(), (channel + 1, combo.itemText(index))
    do4_label = do_table.item(3, 0).text()
    assert do4_label == "DO4 · Motor 1"
    assert do_table.item(3, 0).data(Qt.ItemDataRole.AccessibleTextRole) == do4_label
    assert (
        QFontMetricsF(do_table.item(3, 0).font()).horizontalAdvance(do4_label)
        <= do_table.columnWidth(0) - 10
    )

    if language == "th":
        clipped_labels = [
            label.objectName() or label.text()
            for label in window.findChildren(QLabel)
            if label.isVisibleTo(window) and label.text().strip()
            and label.minimumSizeHint().height() > label.height()
        ]
        assert not clipped_labels, f"Thai labels below their font-metric minimum height: {clipped_labels}"
    window.close()


def test_active_direct_mode_keeps_stop_routed_to_direct_and_blocks_codesys_switch(
    qtbot, tmp_path, monkeypatch
):
    class BusyDirectWorker:
        _client_session = object()

        def __init__(self):
            self.actions = []
            self.running = True

        def isRunning(self):
            return self.running

        def request_disconnect(self):
            self.running = False

        def wait(self, _timeout):
            return not self.running

        def queue_action(self, kind, *args, **kwargs):
            self.actions.append((kind, args, kwargs))
            return True

    window = MainWindow(settings_path=tmp_path / "direct-active-preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    worker = BusyDirectWorker()
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    panel._busy = True
    monkeypatch.setattr(panel, "_snapshot_map_supported", lambda: True)

    direct_index = window.editor.mode_combo.findData("direct_psoc")
    codesys_index = window.editor.mode_combo.findData("codesys")
    assert direct_index >= 0 and codesys_index >= 0
    window.editor.mode_combo.setCurrentIndex(direct_index)
    panel._update_stop_button()
    window.industrial_workspace.refresh_controller_controls()
    assert panel.stop_button.isEnabled()

    # Try the CODESYS item through the combo's actual popup. A locked mode
    # selector or a disabled alternate item leaves the active Direct mode intact.
    mode_combo = window.editor.mode_combo
    if mode_combo.isEnabled():
        mode_combo.showPopup()
        qtbot.wait(10)
        item_rect = mode_combo.view().visualRect(mode_combo.model().index(codesys_index, 0))
        if mode_combo.view().isVisible() and item_rect.isValid():
            qtbot.mouseClick(mode_combo.view().viewport(), pos=item_rect.center())
        mode_combo.hidePopup()
    qtbot.wait(0)
    assert window.editor.execution_mode == "direct_psoc"

    shell_stop = window.industrial_workspace.stop_button
    assert shell_stop.isEnabled()
    qtbot.mouseClick(shell_stop, Qt.MouseButton.LeftButton)
    assert worker.actions == [("stop", (), {"token": "stop"})]

    panel._worker = None
    panel._connected = False
    panel._armed = False
    window.close()


def test_legacy_codesys_manual_controls_route_to_guarded_panel_without_actions(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "codesys-preferences.json")
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(10)

    legacy = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    window.editor.set_document(legacy)
    window._refresh_program_controls()
    assert window.editor.execution_mode == "codesys"
    assert window.editor.document.get("codesys_execution") is None
    assert window._selected_control_backend() == "codesys"
    panel = window.direct_psoc_panel
    assert panel._worker is None
    assert not panel.is_connected
    assert not panel._armed
    assert not panel._busy
    assert window.program_connect_button.isEnabled()
    assert not window.program_arm_button.isEnabled()
    assert len(panel.do_on_buttons) == 4
    assert len(panel.do_off_buttons) == 4
    assert all(
        not button.isEnabled()
        for button in panel.do_on_buttons + panel.do_off_buttons
    )
    assert not panel.jog_plus_button.isEnabled()

    shell = window.industrial_workspace
    direct_tab = {
        "nav_io": 0,
        "nav_digital_io": 0,
        "nav_analog_io": 1,
        "nav_drives": 2,
        "nav_diagnostics": 3,
        "nav_trends": 4,
    }
    for key, expected_tab in direct_tab.items():
        item = shell._page_items[key]
        shell.project_tree.setCurrentItem(item)
        qtbot.wait(0)
        assert item.flags() & Qt.ItemFlag.ItemIsEnabled
        assert window.workspace_tabs.currentWidget() is panel
        assert panel.tabs.currentIndex() == expected_tab
    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    assert panel._worker is None
    window.close()


def test_home_speed_tab_click_survives_controller_refresh_and_language_change(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "home-speed-navigation.json")
    qtbot.addWidget(window)
    window.show()
    shell = window.industrial_workspace
    panel = window.direct_psoc_panel
    shell.project_tree.setCurrentItem(shell._page_items["nav_drives"])
    home_index = panel.tabs.indexOf(panel.home_speed_page)
    qtbot.mouseClick(panel.tabs.tabBar(), Qt.MouseButton.LeftButton,
                     pos=panel.tabs.tabBar().tabRect(home_index).center())
    assert panel.tabs.currentWidget() is panel.home_speed_page
    assert shell._selected_navigation_key == "nav_home_speed"
    for language in ("th", "en"):
        window.language_combo.setCurrentIndex(window.language_combo.findData(language))
        for _ in range(3):
            shell.refresh_controller_controls()
            qtbot.wait(10)
            assert panel.tabs.currentWidget() is panel.home_speed_page
    shell.project_tree.setCurrentItem(shell._page_items["nav_drives"])
    assert panel.tabs.currentIndex() == 2
    shell.project_tree.setCurrentItem(shell._page_items["nav_home_speed"])
    assert panel.tabs.currentWidget() is panel.home_speed_page
    window.close()


def test_home_speed_navigation_is_hidden_for_codesys(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "home-speed-codesys-navigation.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    shell = window.industrial_workspace
    panel.configure_backend(
        "codesys", endpoint="opc.tcp://127.0.0.1:4840",
        client_factory=lambda: object(), service_factory=lambda _client: object(),
    )
    shell.refresh_controller_controls()
    assert shell._page_items["nav_home_speed"].isHidden()
    assert shell._navigation_destination({"key": "nav_home_speed", "direct_tab": 5})[0] is None
    window.close()


def test_layout_visibility_persists_and_reset_restores_shell_docks(qtbot, tmp_path):
    settings_path = tmp_path / "preferences.json"
    first = MainWindow(settings_path=settings_path)
    first._set_program_kind("sequence")
    qtbot.addWidget(first)
    first.resize(1366, 768)
    first.show()
    qtbot.wait(25)

    first.industrial_workspace.project_dock.hide()
    first.industrial_workspace.properties_dock.hide()
    first.industrial_workspace.messages_dock.hide()
    first.close()

    restored = MainWindow(settings_path=settings_path)
    restored._set_program_kind("sequence")
    qtbot.addWidget(restored)
    restored.resize(1366, 768)
    restored.show()
    qtbot.wait(25)
    assert restored.industrial_workspace.project_dock.isHidden()
    assert restored.industrial_workspace.properties_dock.isHidden()
    assert restored.industrial_workspace.messages_dock.isHidden()

    restored._menu_actions["reset_layout"].trigger()
    qtbot.wait(25)
    assert not restored.industrial_workspace.project_dock.isHidden()
    assert not restored.industrial_workspace.properties_dock.isHidden()
    assert not restored.industrial_workspace.messages_dock.isHidden()
    restored.close()


def test_properties_inspector_keeps_dirty_selection_safe_and_undoable(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    _load_example(window)
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(20)

    editor = window.editor
    shell = window.industrial_workspace
    inspector = shell.sequence_inspector
    assert inspector is editor.inspector
    assert shell.properties_dock.widget().isAncestorOf(inspector)

    original_z = float(_node(window, "lower_to_pick")["z_mm"])
    editor.tree.setCurrentItem(editor._items_by_id["lower_to_pick"])
    assert inspector.node_id == "lower_to_pick"
    staged_z = inspector._dialog.fields["z_mm"]
    assert isinstance(staged_z, QDoubleSpinBox)

    staged_z.setValue(original_z + 1.0)
    assert inspector.dirty
    inspector.revert_button.click()
    assert not inspector.dirty
    assert staged_z.value() == pytest.approx(original_z)
    assert _node(window, "lower_to_pick")["z_mm"] == original_z

    staged_z.setValue(original_z + 5.0)
    monkeypatch.setattr(editor, "_confirm_dirty_selection_change", lambda: "keep")
    editor.tree.setCurrentItem(editor._items_by_id["lift_after_pick"])
    assert editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == "lower_to_pick"
    assert inspector.node_id == "lower_to_pick"
    assert inspector.dirty

    inspector.apply_button.click()
    assert _node(window, "lower_to_pick")["z_mm"] == pytest.approx(original_z + 5.0)
    assert not inspector.dirty
    assert editor.undo_stack.canUndo()
    editor.undo_button.click()
    assert _node(window, "lower_to_pick")["z_mm"] == original_z

    staged_z = inspector._dialog.fields["z_mm"]
    staged_z.setValue(original_z + 7.0)
    monkeypatch.setattr(editor, "_confirm_dirty_selection_change", lambda: "apply")
    editor.tree.setCurrentItem(editor._items_by_id["lift_after_pick"])
    assert _node(window, "lower_to_pick")["z_mm"] == pytest.approx(original_z + 7.0)
    assert inspector.node_id == "lift_after_pick"
    assert not inspector.dirty
    editor.undo_stack.undo()
    assert _node(window, "lower_to_pick")["z_mm"] == original_z
    window.close()


def test_legacy_cartesian_teach_capture_requires_explicit_count_recipe(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    _load_example(window)
    qtbot.addWidget(window)
    window._monitor_connected = True
    window._live_status_received(_valid_live_status(time.monotonic()))
    qtbot.wait(0)

    assert window.editor.execution_mode == "codesys"
    assert window.document.get("codesys_execution") is None
    assert not window.capture_teach_button.isEnabled()
    assert "count recipe" in window.teach_capture_status.text().lower()
    original_points = json.loads(json.dumps(window.document["points"]))
    window.teach_point_name.setText("Must not become a Cartesian point")
    window._capture_live_pose()
    assert window.document["points"] == original_points
    assert "count recipe" in window.statusBar().currentMessage().lower()
    assert "12.500" not in window.teach_live_pose.text()
    assert window.direct_psoc_panel._worker is None
    assert window.monitor_worker is None
    window.close()


def test_damaged_do_channels_are_still_blocked_before_transport(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "damaged-do-preferences.json")
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(20)
    panel = window.direct_psoc_panel
    direct_index = window.editor.mode_combo.findData("direct_psoc")
    assert direct_index >= 0
    window.editor.mode_combo.setCurrentIndex(direct_index)
    window.industrial_workspace.project_tree.setCurrentItem(
        window.industrial_workspace._page_items["nav_digital_io"]
    )
    qtbot.wait(10)
    expected_damaged_channels = frozenset({1, 2, 3, 4})
    assert DISABLED_DO_CHANNELS == frozenset()
    assert panel.damaged_do_channels == frozenset()
    assert panel.set_damaged_do_channels(expected_damaged_channels)
    assert panel.damaged_do_channels == expected_damaged_channels
    assert panel.di_status_table.rowCount() == 16
    assert panel.digital_table.rowCount() == 4
    assert expected_damaged_channels == frozenset(
        range(1, panel.digital_table.rowCount() + 1)
    )

    class OfflineWorker(QObject):
        def isRunning(self) -> bool:
            return False

    worker = OfflineWorker(panel)
    panel._worker = worker
    panel._connected = True
    now = time.monotonic()
    words = [0] * 125
    words[80] = DIRECT_MAP_VERSION
    words[81] = DO_RELAY_SYNC_READY
    snapshot = DirectPsocSnapshot(
        words=tuple(words),
        ao_commands=(0, 0, 0, 0),
        received_monotonic_s=now,
        input_word_received_monotonic_s=(now,) * 125,
    )
    panel._on_snapshot(snapshot)
    assert not panel._armed
    assert panel._do_relay_sync_ready(snapshot, now)

    dispatches: list[tuple] = []

    def record_dispatch(kind, *args, **kwargs):
        dispatches.append((kind, args, kwargs))
        return True

    panel._request_action = record_dispatch
    panel.set_embedded_controls(False)
    panel._write_do(1, 0)
    expected_reason = panel.command_status_label.text()
    assert "DO1" in expected_reason
    assert "damaged" in expected_reason.lower()
    assert "blocked" in expected_reason.lower()
    panel.set_embedded_controls(True)
    assert panel._status_detail_row.isVisibleTo(window)
    assert panel.command_status_label.isVisibleTo(window)
    assert panel.command_status_label.text() == expected_reason
    assert panel.command_status_label.accessibleDescription() == expected_reason
    assert panel.command_status_label.toolTip() == expected_reason
    assert panel._connection_arm_status_row.isHidden()

    expected_damaged_indexes = {channel - 1 for channel in expected_damaged_channels}
    for channel_index in sorted(expected_damaged_indexes):
        panel._write_do(1, channel_index)
        message = panel.command_status_label.text()
        assert f"DO{channel_index + 1}" in message
        assert "damaged" in message.lower()
        assert "blocked" in message.lower()

    assert dispatches == []
    assert panel._worker is worker
    assert not worker.isRunning()
    window.close()
    assert panel._worker is None


def test_running_stale_and_fault_indicators_survive_shell_navigation(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    _load_example(window)
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    qtbot.wait(20)

    node_id = "lower_to_pick"
    window.editor.set_direct_active_node(node_id, occurrence=2)
    active = window.editor._items_by_id[node_id]
    active_background = active.background(0).color().name()
    assert "DIRECT" in active.text(0)
    window.industrial_workspace.project_tree.setCurrentItem(
        window.industrial_workspace._page_items["nav_program"]
    )
    assert "DIRECT" in active.text(0)
    assert active.background(0).color().name() == active_background

    window._monitor_connected = True
    window._last_live_received_monotonic = time.monotonic() - 2.0
    window._refresh_live_freshness()
    assert "STALE" in window.live_status_label.text()
    assert window.editor._live_node_id is None

    window._live_monitor_error("synthetic verification fault")
    assert "ERROR" in window.live_status_label.text()
    assert window.editor._live_node_id is None
    window.close()
