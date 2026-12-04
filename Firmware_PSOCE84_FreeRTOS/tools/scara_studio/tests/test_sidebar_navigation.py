from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from scara_studio.app import MainWindow


def test_workspace_sidebar_uses_menu_rows_and_hides_project_root(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "sidebar-preferences.json")
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    tree = shell.project_tree
    root = tree.topLevelItem(0)
    sections = {
        (root.child(index).data(0, shell.NAV_ROLE) or {}).get("section"): root.child(index)
        for index in range(root.childCount())
    }
    program_section = sections["program"]
    controller = sections["controller"]
    monitor = shell._page_items["nav_monitor"]
    settings = sections["settings"]
    program = shell._page_items["nav_program"]

    assert tree.rootIndex() == tree.indexFromItem(root)
    assert not tree.visualItemRect(root).isValid()
    assert tree.visualItemRect(program).height() >= 44
    assert 224 <= shell.project_dock.width() <= 248
    assert tree.accessibleName() == "Workspace navigation"
    assert tree.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert tree.selectionBehavior().name == "SelectRows"
    assert [sections[key].text(0) for key in ("program", "controller", "monitor", "settings")] == [
        "Program", "Controller", "Monitor", "Settings"
    ]
    for section in sections.values():
        assert section.data(0, shell.NAV_ROLE)["category"] is True
        assert section.isExpanded()
        assert not (section.flags() & Qt.ItemFlag.ItemIsSelectable)
    assert shell._page_items["nav_program"].parent() is program_section
    assert shell._page_items["nav_teach"].parent() is program_section
    assert shell._page_items["nav_monitor"].parent() is sections["monitor"]
    assert shell._page_items["nav_trends"].parent() is sections["monitor"]
    assert shell._page_items["nav_diagnostics"].parent() is sections["monitor"]
    assert shell._page_items["nav_profile"].parent() is settings
    assert shell._page_items["nav_parameters"].parent() is settings
    assert shell._page_items["nav_io"].parent() is controller
    assert shell._page_items["nav_profile"].text(0) == "Install Profile"
    assert tree.visualItemRect(monitor).isValid()

    io_item = shell._page_items["nav_io"]
    io_item.setExpanded(True)
    row = tree.visualItemRect(io_item)
    chevron = QPoint(tree.viewport().width() - 18, row.center().y())
    QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=chevron)
    assert not io_item.isExpanded()
    assert shell._selected_navigation_key == "nav_program"

    window.close()


def test_sidebar_keeps_keyboard_navigation_and_route_synchronization(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "sidebar-keyboard.json")
    qtbot.addWidget(window)
    window.resize(1440, 900)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    shell.project_tree.setFocus()
    QTest.keyClick(shell.project_tree, Qt.Key.Key_Down)

    assert shell._selected_navigation_key == "nav_teach"
    assert window.workspace_tabs.currentWidget() is window.teach_workspace

    monitor_section = shell._navigation_categories["monitor"]
    direct_tabs = window.direct_psoc_panel.tabs
    shell.project_tree.setCurrentItem(shell._page_items["nav_digital_io"])
    assert window.workspace_tabs.currentWidget() is window.direct_psoc_panel
    assert direct_tabs.currentIndex() == 0
    monitor_section.setExpanded(False)
    direct_tabs.setCurrentIndex(3)
    qtbot.wait(0)

    assert shell._selected_navigation_key == "nav_diagnostics"
    assert shell.project_tree.visualItemRect(shell._page_items["nav_diagnostics"]).isValid()
    assert monitor_section.isExpanded()

    window.close()
