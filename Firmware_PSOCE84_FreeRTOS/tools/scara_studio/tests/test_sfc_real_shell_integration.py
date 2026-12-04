"""Actual embedded editor/dock integration, without controller operations."""
from PySide6.QtGui import QCloseEvent

from scara_studio.app import MainWindow


def test_actual_sfc_inspector_attaches_and_tracks_navigation(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.resize(1440, 900)
    window.show()
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    shell = window.industrial_workspace
    inspector = workbench.editor.inspector
    chart = workbench.editor.chart()

    assert not workbench.isWindow()
    assert shell.properties_dock.isAncestorOf(inspector)
    assert shell.properties_dock.isHidden()
    workbench.editor._select("step", chart.initial_step_id)
    assert inspector.isVisibleTo(window)
    assert shell.properties_dock.isVisibleTo(window)

    shell.project_tree.setCurrentItem(shell._page_items["nav_teach"])
    assert not inspector.isVisibleTo(window)
    shell.project_tree.setCurrentItem(shell._page_items["nav_program"])
    assert window.program_stack.currentWidget() is workbench
    assert workbench.editor.chart() == chart
    assert inspector.isVisibleTo(window)
    assert window.direct_psoc_panel._worker is None
    window.close()


def test_hidden_active_sfc_refuses_close_before_transport_shutdown(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.show()
    window.project_type_picker.sfc_button.click()
    workbench = window._sfc_workbench
    shell = window.industrial_workspace
    shell.project_tree.setCurrentItem(shell._page_items["nav_teach"])
    assert not workbench.isVisibleTo(window)

    def forbidden_shutdown():
        raise AssertionError("transport shutdown must not detach an active SFC owner")

    with monkeypatch.context() as patch:
        patch.setattr(type(window.direct_psoc_panel), "sfc_active", property(lambda _self: True))
        patch.setattr(window.direct_psoc_panel, "shutdown", forbidden_shutdown)
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted()
        assert not workbench.host_controller._detached
    window.close()
