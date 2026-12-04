from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from scara_studio.app import MainWindow


def _track_controller_refreshes(monkeypatch, shell):
    refreshes = {"count": 0}
    original_refresh = shell.refresh_controller_controls

    def tracked_refresh():
        refreshes["count"] += 1
        original_refresh()

    monkeypatch.setattr(shell, "refresh_controller_controls", tracked_refresh)
    return refreshes


@pytest.mark.parametrize(
    ("tab_index", "start_key", "expected_key"),
    [
        (0, "nav_io", "nav_digital_io"),
        (0, "nav_analog_io", "nav_digital_io"),
        (1, "nav_digital_io", "nav_analog_io"),
        (2, "nav_digital_io", "nav_drives"),
        (3, "nav_digital_io", "nav_diagnostics"),
    ],
)
def test_direct_local_tabs_update_project_tree_and_survive_refresh(
    qtbot, monkeypatch, tab_index, start_key, expected_key
):
    window = MainWindow()
    qtbot.addWidget(window)
    mode_index = window.editor.mode_combo.findData("direct_psoc")
    assert mode_index >= 0
    window.editor.mode_combo.setCurrentIndex(mode_index)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    panel = window.direct_psoc_panel
    refreshes = _track_controller_refreshes(monkeypatch, shell)
    shell.project_tree.setCurrentItem(shell._page_items[start_key])

    tab_bar = panel.tabs.tabBar()
    QTest.mouseClick(
        tab_bar,
        Qt.MouseButton.LeftButton,
        pos=tab_bar.tabRect(tab_index).center(),
    )

    assert shell._selected_navigation_key == expected_key
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    before_timer_refreshes = refreshes["count"]
    qtbot.waitUntil(
        lambda: refreshes["count"] >= before_timer_refreshes + 2,
        timeout=500,
    )
    assert panel.tabs.currentIndex() == tab_index
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    for _ in range(2):
        shell.refresh_controller_controls()
        window._tick()
        assert panel.tabs.currentIndex() == tab_index
        assert shell.project_tree.currentItem() is shell._page_items[expected_key]

    assert not panel.is_connected
    assert panel._worker is None
    assert window.legacy_telemetry_worker is None
    window.close()


@pytest.mark.parametrize(
    ("tab_index", "start_key", "expected_key"),
    [
        (0, "nav_io", "nav_digital_io"),
        (0, "nav_analog_io", "nav_digital_io"),
        (1, "nav_digital_io", "nav_analog_io"),
        (2, "nav_digital_io", "nav_drives"),
        (3, "nav_digital_io", "nav_diagnostics"),
        (4, "nav_digital_io", "nav_trends"),
    ],
)
def test_codesys_control_tabs_update_project_tree_and_survive_refresh(
    qtbot, monkeypatch, tab_index, start_key, expected_key
):
    window = MainWindow()
    qtbot.addWidget(window)
    mode_index = window.editor.mode_combo.findData("codesys")
    assert mode_index >= 0
    window.editor.mode_combo.setCurrentIndex(mode_index)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    panel = window.direct_psoc_panel
    tabs = panel.tabs
    refreshes = _track_controller_refreshes(monkeypatch, shell)
    shell.project_tree.setCurrentItem(shell._page_items[start_key])
    assert window.workspace_tabs.currentWidget() is panel

    tab_bar = tabs.tabBar()
    QTest.mouseClick(
        tab_bar,
        Qt.MouseButton.LeftButton,
        pos=tab_bar.tabRect(tab_index).center(),
    )

    assert shell._selected_navigation_key == expected_key
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    before_timer_refreshes = refreshes["count"]
    qtbot.waitUntil(
        lambda: refreshes["count"] >= before_timer_refreshes + 2,
        timeout=500,
    )
    assert tabs.currentIndex() == tab_index
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    for _ in range(2):
        shell.refresh_controller_controls()
        window._tick()
        assert tabs.currentIndex() == tab_index
        assert shell.project_tree.currentItem() is shell._page_items[expected_key]

    assert not panel.is_connected
    assert panel._worker is None
    assert window.legacy_telemetry_worker is None
    window.close()


@pytest.mark.parametrize(
    ("tab_index", "start_key", "expected_key"),
    [
        (0, "nav_profile", "nav_monitor"),
        (2, "nav_monitor", "nav_profile"),
    ],
)
def test_monitor_local_tabs_update_project_tree_and_survive_refresh(
    qtbot, monkeypatch, tab_index, start_key, expected_key
):
    window = MainWindow()
    qtbot.addWidget(window)
    mode_index = window.editor.mode_combo.findData("codesys")
    assert mode_index >= 0
    window.editor.mode_combo.setCurrentIndex(mode_index)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    tabs = window.monitor_tabs
    refreshes = _track_controller_refreshes(monkeypatch, shell)
    shell.project_tree.setCurrentItem(shell._page_items[start_key])
    assert window.workspace_tabs.currentWidget() is window.monitor_workspace

    tab_bar = tabs.tabBar()
    QTest.mouseClick(
        tab_bar,
        Qt.MouseButton.LeftButton,
        pos=tab_bar.tabRect(tab_index).center(),
    )

    assert shell._selected_navigation_key == expected_key
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    before_timer_refreshes = refreshes["count"]
    qtbot.waitUntil(
        lambda: refreshes["count"] >= before_timer_refreshes + 2,
        timeout=500,
    )
    assert tabs.currentIndex() == tab_index
    assert shell.project_tree.currentItem() is shell._page_items[expected_key]
    for _ in range(2):
        shell.refresh_controller_controls()
        window._tick()
        assert tabs.currentIndex() == tab_index
        assert shell.project_tree.currentItem() is shell._page_items[expected_key]

    assert not window.direct_psoc_panel.is_connected
    assert window.direct_psoc_panel._worker is None
    assert window.legacy_telemetry_worker is None
    window.close()


def test_properties_program_inspector_expands_while_other_contexts_stay_top_aligned(
    qtbot,
):
    window = MainWindow()
    window._set_program_kind("sequence")
    qtbot.addWidget(window)
    window.resize(1280, 900)
    window.show()
    qtbot.wait(60)

    shell = window.industrial_workspace
    shell.properties_dock.show()
    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    qtbot.wait(30)

    inspector = shell.sequence_inspector
    content_height = shell.properties_dock.widget().contentsRect().height()
    bottom_stretch = shell.properties_layout.itemAt(
        shell.properties_layout.count() - 1
    )
    assert inspector is not None and inspector.isVisibleTo(shell.properties_dock)
    assert inspector.height() > content_height * 0.6
    assert bottom_stretch.geometry().height() <= 4

    shell.project_tree.setCurrentItem(shell._page_items["nav_teach"])
    qtbot.wait(30)
    assert not inspector.isVisibleTo(shell.properties_dock)
    assert bottom_stretch.geometry().height() > content_height * 0.5
    window.close()
