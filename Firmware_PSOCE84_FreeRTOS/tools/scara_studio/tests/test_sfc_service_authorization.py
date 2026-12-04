"""Explicit operator-test backend selection for the hosted SFC UI."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from scara_studio.app import MainWindow
from scara_studio.build_channel import BUILD_CHANNEL_LABEL
from scara_studio.sfc.hosted_adapter import HostedSfcState, HostedSfcStatus
from scara_studio.ui.sfc_workbench import SFCWorkbench


ALLOWED_BACKENDS = frozenset({"direct_psoc", "codesys"})


class Panel(QObject):
    sfc_status_changed = Signal(object)
    backend_mode_changed = Signal(str)
    connection_changed = Signal(bool)
    status_changed = Signal(str)

    def __init__(self, backend_mode: str):
        super().__init__()
        self.sfc_active = False
        self.backend_mode = backend_mode
        self.requests = []

    def start_sfc(self, *args, **kwargs):
        self.requests.append((args, kwargs))
        return True

    def stop_sfc(self, reason):
        self.requests.append(("stop", reason))
        return True


@pytest.mark.parametrize("backend", sorted(ALLOWED_BACKENDS))
def test_operator_run_pins_selected_backend_after_explicit_confirmation(
    qtbot, monkeypatch, backend
):
    panel = Panel(backend)
    confirmations = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args: confirmations.append(args)
        or QMessageBox.StandardButton.Yes,
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    assert BUILD_CHANNEL_LABEL == "Studio-hosted SFC operator test"
    assert "Studio-hosted SFC operator test" in widget.windowTitle()
    assert "not target-verified" in widget.notice.text()
    assert "commissioning remain unverified" in widget.host_controller.notice.text()
    assert "commissioned" not in widget.host_controller.notice.text().lower()
    assert widget.host_controller.run_button.isEnabled()
    assert panel.requests == []  # Constructing the operator-test UI starts nothing.

    widget.host_controller.run_button.click()

    assert len(confirmations) == 1
    assert len(panel.requests) == 1
    chart, = panel.requests[0][0]
    kwargs = panel.requests[0][1]
    assert chart.execution_owner == "studio_hosted"
    assert kwargs == {
        "confirmed_exclusive_control": True,
        "physical_dispatch_authorized": True,
        "authorized_backend": backend,
    }
    widget.host_controller.detach()


def test_operator_test_requires_an_explicit_backend_allowlist(qtbot):
    panel = Panel("codesys")

    with pytest.raises(ValueError, match="explicit allowed_backends"):
        SFCWorkbench(
            host_panel=panel,
            physical_dispatch_authorized=True,
            operator_test=True,
        )


def test_declined_operator_confirmation_dispatches_nothing(qtbot, monkeypatch):
    panel = Panel("codesys")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.No,
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    widget.host_controller.run_button.click()

    assert panel.requests == []
    widget.host_controller.detach()


def test_rejected_host_start_keeps_admission_reason_visible_and_logs_it(
    qtbot, monkeypatch
):
    panel = Panel("codesys")
    admission_reason = "Start blocked: existing sequence runner is not at a safe child-action boundary"
    logged_messages = []
    panel.status_changed.connect(logged_messages.append)

    def reject_start(*args, **kwargs):
        panel.requests.append((args, kwargs))
        panel.sfc_status_changed.emit(
            HostedSfcStatus(
                HostedSfcState.IDLE,
                runtime_snapshot=None,
                child_status=None,
                message=admission_reason,
            )
        )
        return False

    panel.start_sfc = reject_start
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    widget.host_controller.run_button.click()

    assert admission_reason in widget.host_controller.status.text()
    assert admission_reason in widget.host_controller.status_line.text()
    assert admission_reason in widget.host_controller.log.toPlainText()
    assert logged_messages == [f"Studio-hosted SFC start blocked: {admission_reason}"]
    widget.host_controller.detach()


def test_panel_preflight_reason_remains_visible_without_duplicate_logging(
    qtbot, monkeypatch
):
    panel = Panel("codesys")
    admission_reason = "Studio-hosted SFC start blocked: fresh map-v8 DI evidence is unavailable."
    logged_messages = []
    panel.status_changed.connect(logged_messages.append)

    def reject_start(*args, **kwargs):
        panel.requests.append((args, kwargs))
        panel.status_changed.emit(admission_reason)
        return False

    panel.start_sfc = reject_start
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    widget.host_controller.run_button.click()

    assert admission_reason in widget.host_controller.status.text()
    assert admission_reason in widget.host_controller.status_line.text()
    assert admission_reason in widget.host_controller.log.toPlainText()
    assert logged_messages == [admission_reason]
    widget.host_controller.detach()


def test_backend_outside_operator_test_allowlist_is_disabled_and_refused(
    qtbot, monkeypatch
):
    panel = Panel("codesys")
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("an unauthorized backend must not reach confirmation")
        ),
    )
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    panel.backend_mode = "unapproved"
    panel.backend_mode_changed.emit("unapproved")
    assert not widget.host_controller.run_button.isEnabled()

    widget.host_controller._run()

    assert panel.requests == []
    widget.host_controller.detach()


def test_backend_change_while_confirmation_is_open_does_not_dispatch(
    qtbot, monkeypatch
):
    panel = Panel("direct_psoc")
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)

    def switch_backend_during_confirmation(*_args):
        panel.backend_mode = "codesys"
        panel.backend_mode_changed.emit("codesys")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", switch_backend_during_confirmation)

    widget.host_controller._run()

    assert panel.requests == []
    assert "backend changed" in widget.host_controller.status_line.text().lower()
    widget.host_controller.detach()


def test_plc_owned_chart_is_rejected_before_confirmation_or_panel_start(
    qtbot, monkeypatch
):
    panel = Panel("codesys")
    widget = SFCWorkbench(
        host_panel=panel,
        physical_dispatch_authorized=True,
        allowed_backends=ALLOWED_BACKENDS,
        operator_test=True,
    )
    qtbot.addWidget(widget)
    chart = widget.editor.chart()
    widget.host_controller._chart_supplier = lambda: replace(
        chart, execution_owner="plc"
    )
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: None)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("invalid chart must be rejected before confirmation")
        ),
    )

    widget.host_controller._run()

    assert panel.requests == []
    widget.host_controller.detach()


def test_main_window_wires_operator_test_allowlist_without_auto_connect(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)

    workbench = window._ensure_sfc_workbench()

    assert workbench.host_controller._allowed_backends == ALLOWED_BACKENDS
    assert workbench.host_controller._operator_test is True
    assert workbench.host_controller._commissioning_test is False
    assert "commissioned" not in workbench.host_controller.notice.text().lower()
    assert window.direct_psoc_panel._worker is None
    assert workbench.host_controller.run_button.isEnabled()
    window.close()
