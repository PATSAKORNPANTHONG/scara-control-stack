from __future__ import annotations

from scara_studio.app import MainWindow


def test_payload_tags_is_nested_under_monitor_data_collection(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "payload-nav.json")
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(20)

    shell = window.industrial_workspace
    payload = shell.payload_workspace
    payload_item = shell._page_items["nav_payload"]
    data_collection = shell._navigation_categories["data_collection"]
    monitor = shell._navigation_categories["monitor"]
    assert payload_item.parent() is data_collection
    assert data_collection.parent() is monitor
    assert payload_item.text(0) == "Payload capture"
    assert shell._navigation_destination(
        payload_item.data(0, shell.NAV_ROLE)
    )[0] is payload

    window._set_program_kind("sequence")
    shell.project_tree.setCurrentItem(payload_item)
    assert window.program_kind == "sequence"
    assert window.workspace_tabs.currentWidget() is payload
    assert payload.title_label.text() == "Payload capture setup"
    assert not window.direct_psoc_panel.is_connected
    assert not window.direct_psoc_panel.sequence_active
    assert window.monitor_worker is None
    assert not window._monitor_requested

    window._set_program_kind("sfc")
    shell.project_tree.setCurrentItem(payload_item)
    assert window.program_kind == "sfc"
    assert window.workspace_tabs.currentWidget() is payload
    assert not window.direct_psoc_panel.is_connected
    assert not window.direct_psoc_panel.sequence_active
    assert window.monitor_worker is None
    assert not window._monitor_requested

    window.language_combo.setCurrentIndex(window.language_combo.findData("th"))
    assert payload_item.text(0) == "บันทึกข้อมูล Payload"
    assert window.workspace_tabs.tabText(shell.payload_tab_index) == payload_item.text(0)
    assert "USB" in shell._context_labels["nav_payload"].text()
    window.language_combo.setCurrentIndex(window.language_combo.findData("en"))
    assert payload_item.text(0) == "Payload capture"
    assert window.workspace_tabs.tabText(shell.payload_tab_index) == "Payload capture"
    assert window.close()


def test_payload_workspace_close_hook_has_no_capture_worker(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "payload-close.json")
    qtbot.addWidget(window)
    payload = window.industrial_workspace.payload_workspace

    assert payload.shutdown(timeout_ms=0)
    assert not hasattr(payload, "_reader_thread")
    assert not hasattr(payload, "_recorder")
    assert window.close()
