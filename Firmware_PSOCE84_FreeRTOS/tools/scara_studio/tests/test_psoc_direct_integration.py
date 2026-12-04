"""Studio mode exclusion without opening any controller connection."""

from scara_studio.app import MainWindow
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


def test_direct_connection_blocks_both_codesys_readers(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    monkeypatch.setattr(DirectPsocPanel, "is_connected", property(lambda self: True))
    window.connect_monitor()
    window.connect_legacy_telemetry()
    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    assert "Disconnect the active controller control panel" in window.statusBar().currentMessage()


def test_direct_panel_is_separate_from_program_execution(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    assert window.workspace_tabs.indexOf(window.direct_psoc_panel) == 4
    assert not window.direct_psoc_panel.is_connected
    assert all(not button.isEnabled() for button in window.physical_manual_buttons)
    assert window.direct_psoc_panel.shutdown()
