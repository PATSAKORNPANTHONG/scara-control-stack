"""Offline SFC view boundaries; no controller/transport is constructed."""

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMessageBox
from shiboken6 import isValid

from scara_studio.sfc.hosted_adapter import HostedSfcState, HostedSfcStatus
from scara_studio.sfc.runtime import SfcRuntime
from scara_studio.ui.sfc_workbench import SFCWorkbench


class Panel(QObject):
    sfc_status_changed = Signal(object)
    backend_mode_changed = Signal(str)
    connection_changed = Signal(bool)
    status_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.sfc_active = False
        self.backend_mode = "direct_psoc"
        self.requests = []

    def start_sfc(self, *args, **kwargs):
        self.requests.append(("start", args, kwargs))
        return False

    def stop_sfc(self, reason):
        self.requests.append(("stop", reason))
        return False


@pytest.fixture
def view(qtbot, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard)
    widget = SFCWorkbench(host_panel=panel)
    qtbot.addWidget(widget)
    widget.show()
    yield widget, panel
    panel.sfc_active = False
    if isValid(widget):
        widget._dirty = False
        widget.editor.inspector._set_dirty(False)


def test_physical_gate_is_closed_even_with_valid_chart(view):
    widget, panel = view
    controller = widget.host_controller
    assert not controller.run_button.isEnabled()
    controller.run_button.click()
    controller._run()
    assert panel.requests == []


def test_idle_detach_is_idempotent_and_removes_panel_subscriptions(view):
    widget, panel = view
    controller = widget.host_controller
    assert controller.detach() is True
    assert controller.detach() is True
    assert controller._panel_refresh_signals == []
    before = controller.status.text()
    panel.status_changed.emit("disconnected")
    assert controller.status.text() == before


def test_direct_operator_confirmation_reaches_scoped_panel_start(qtbot, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
        commissioning_test=True,
    )
    qtbot.addWidget(widget)

    assert "Direct commissioning test" in widget.windowTitle()
    assert "not commissioned or target-verified" in widget.notice.text()
    assert "simulation only" in widget.virtual_inputs_notice.text()
    assert widget.host_controller.run_button.isEnabled()
    widget.host_controller._run()

    assert len(panel.requests) == 1
    _kind, (chart,), kwargs = panel.requests[0]
    assert chart.execution_owner == "studio_hosted"
    assert chart.chart_id == "direct-di-commissioning-test"
    assert all(not step.entry_actions for step in chart.steps)
    assert kwargs == {
        "confirmed_exclusive_control": True,
        "physical_dispatch_authorized": True,
        "authorized_backend": "direct_psoc",
    }
    widget._dirty = False
    widget.host_controller.detach()


def test_backend_switch_closes_direct_candidate_button_and_rejects_before_panel(qtbot, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *_args: (_ for _ in ()).throw(AssertionError("confirmation must not open")),
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
        commissioning_test=True,
    )
    qtbot.addWidget(widget)
    panel.backend_mode = "codesys"
    panel.backend_mode_changed.emit("codesys")

    assert not widget.host_controller.run_button.isEnabled()
    widget.host_controller._run()
    assert panel.requests == []
    widget._dirty = False
    widget.host_controller.detach()


def test_virtual_di_controls_only_update_simulation(qtbot, monkeypatch):
    panel = Panel()
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
        commissioning_test=True,
    )
    qtbot.addWidget(widget)
    widget._run()
    widget._inputs[0].setChecked(True)

    assert widget._simulation is not None
    assert widget._simulation.snapshot().digital_inputs[0] is True
    assert panel.requests == []
    widget._stop()
    widget._dirty = False
    widget.host_controller.detach()


def test_hosted_lease_locks_editor_and_simulation(view):
    widget, panel = view
    runtime = SfcRuntime(widget.editor.chart(), session_id="offline", expected_map_version=8)
    snapshot = runtime.start(0, "offline")
    panel.sfc_active = True
    panel.sfc_status_changed.emit(HostedSfcStatus(HostedSfcState.RUNNING, snapshot, None, "waiting DI"))
    assert not widget.editor.isEnabled()
    assert not widget.run_button.isEnabled()
    assert all(not item.isEnabled() for item in widget._edit_buttons)
    assert all(not item.isEnabled() for item in widget._inputs)
    widget._run()
    assert widget._simulation is None
    assert panel.requests == []


@pytest.mark.parametrize("state", [HostedSfcState.STOPPING, HostedSfcState.UNRESOLVED])
def test_stop_has_no_retry_button_in_unknown_or_pending_state(view, state):
    widget, panel = view
    panel.sfc_active = True
    panel.sfc_status_changed.emit(HostedSfcStatus(state, None, None, "terminal unknown"))
    assert not widget.host_controller.stop_button.isEnabled()
    widget.host_controller.stop_button.click()
    assert panel.requests == []


def test_escape_honors_dirty_cancel(view, monkeypatch):
    widget, panel = view
    widget._dirty = True
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Cancel)
    widget.reject()
    assert widget.isVisible()
    assert widget._dirty
    assert panel.requests == []


def test_close_retains_unresolved_host_supervision(view, monkeypatch):
    widget, panel = view
    panel.sfc_active = True
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    assert widget.close() is False
    assert widget.isVisible()
    assert panel.requests == []


def test_inactive_detach_removes_panel_callback(view):
    widget, panel = view
    assert widget.host_controller.detach()
    before = widget.host_controller.status.text()
    panel.sfc_status_changed.emit(HostedSfcStatus(HostedSfcState.FAILED, None, None, "late callback"))
    assert widget.host_controller.status.text() == before
    # Avoid a second disconnect in the normal close path.
    widget.host_controller = None


def test_main_close_checks_sfc_before_transport_shutdown(qapp):
    from scara_studio.app import MainWindow

    def forbidden():
        raise AssertionError("shutdown must not run while SFC holds its lease")

    messages = []
    shell = SimpleNamespace(
        direct_psoc_panel=SimpleNamespace(sfc_active=True, shutdown=forbidden),
        statusBar=lambda: SimpleNamespace(showMessage=lambda *args: messages.append(args)),
        _sfc_workbench=None,
    )
    event = QCloseEvent()
    MainWindow.closeEvent(shell, event)
    assert not event.isAccepted()
    assert messages
