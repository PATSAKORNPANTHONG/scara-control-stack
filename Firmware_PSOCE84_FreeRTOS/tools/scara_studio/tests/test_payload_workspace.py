from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QComboBox, QDoubleSpinBox, QPushButton, QTableWidget

from scara_studio.ui.payload_workspace import PayloadWorkspace


class FakePanel(QObject):
    connection_changed = Signal(bool)
    backend_mode_changed = Signal(str)
    status_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.backend_mode = "direct_psoc"
        self.is_connected = False
        self._connected = False
        self.request_calls = 0

    def _request_action(self, *_args, **_kwargs):
        self.request_calls += 1
        return True


def _workspace(qtbot, panel=None):
    workspace = PayloadWorkspace(panel_provider=lambda: panel)
    qtbot.addWidget(workspace)
    workspace.show()
    return workspace


def test_page_guides_operator_to_per_move_z_properties(qtbot):
    panel = FakePanel()
    workspace = _workspace(qtbot, panel)

    assert workspace.title_label.text() == "Payload capture setup"
    guide = "\n".join(label.text() for label in workspace.step_labels)
    assert "Move Z" in guide
    assert "Properties" in guide
    assert "Capture payload" in guide
    assert "mass" in guide
    assert "accepts Move Z" in guide
    assert "DONE" in guide
    assert "Direct PSoC" in workspace.step_labels[0].text()
    assert "deepcraft owns the usb connection" in workspace.deepcraft_label.text().lower()
    assert "no global mass setting" in workspace.intro_label.text()
    assert workspace.findChildren(QComboBox) == []
    assert workspace.findChildren(QDoubleSpinBox) == []
    assert workspace.findChildren(QPushButton) == []
    assert workspace.findChildren(QTableWidget) == []
    assert not hasattr(workspace, "port_combo")
    assert not hasattr(workspace, "export_button")
    assert not hasattr(workspace, "_reader_thread")
    assert panel.request_calls == 0
    assert workspace.shutdown()


def test_backend_guide_requires_direct_psoc_first_without_connecting_or_queuing(qtbot):
    panel = FakePanel()
    workspace = _workspace(qtbot, panel)

    assert "Direct PSoC selected" in workspace.backend_status_label.text()
    assert "Connect it" in workspace.backend_status_label.text()

    panel.backend_mode = "codesys"
    panel.backend_mode_changed.emit("codesys")
    assert "Select Direct PSoC" in workspace.backend_status_label.text()

    panel.backend_mode = "direct_psoc"
    panel.is_connected = True
    panel._connected = False
    panel.backend_mode_changed.emit("direct_psoc")
    assert "Finish connecting" in workspace.backend_status_label.text()

    panel._connected = True
    panel.connection_changed.emit(True)
    assert "Direct PSoC connected" in workspace.backend_status_label.text()
    assert panel.request_calls == 0
    assert workspace.shutdown()


def test_guide_has_no_backend_or_usb_side_effects_on_construction(qtbot):
    workspace = _workspace(qtbot)

    assert "Select Direct PSoC" in workspace.backend_status_label.text()
    assert workspace.findChildren(QPushButton) == []
    assert workspace.findChildren(QComboBox) == []
    assert workspace.shutdown(timeout_ms=0)
