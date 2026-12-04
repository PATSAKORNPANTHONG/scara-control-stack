"""Visible supervision for the existing Studio-hosted SFC command lease."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
)

from ..sfc.hosted_adapter import HostedSfcState, HostedSfcStatus
from .sfc_diagnostics import runtime_diagnostic_lines

_SUPPORTED_BACKENDS = frozenset({"direct_psoc", "codesys"})


def _normalize_allowed_backends(allowed_backends, authorized_backend):
    if authorized_backend is not None and (
        type(authorized_backend) is not str
        or authorized_backend not in _SUPPORTED_BACKENDS
    ):
        raise ValueError("authorized_backend must be None, 'direct_psoc', or 'codesys'")
    if allowed_backends is None:
        candidates = (
            frozenset({authorized_backend})
            if authorized_backend is not None
            else _SUPPORTED_BACKENDS
        )
    else:
        if isinstance(allowed_backends, (str, bytes)):
            raise TypeError("allowed_backends must be an explicit iterable of backend names")
        try:
            candidates = frozenset(allowed_backends)
        except TypeError as exc:
            raise TypeError(
                "allowed_backends must be an explicit iterable of backend names"
            ) from exc
        if not candidates:
            raise ValueError("allowed_backends must contain at least one supported backend")
        if any(type(backend) is not str or backend not in _SUPPORTED_BACKENDS for backend in candidates):
            raise ValueError("allowed_backends may contain only 'direct_psoc' and 'codesys'")
    if authorized_backend is not None:
        if authorized_backend not in candidates:
            raise ValueError("authorized_backend must be included in allowed_backends")
        # Preserve the legacy single-backend pin even if a broader set is also
        # supplied by a newer caller.
        return frozenset({authorized_backend})
    return candidates


class SFCHostController(QGroupBox):
    runtime_status_changed = Signal(object)
    activity_changed = Signal(bool)

    def __init__(
        self, panel, chart_supplier, *, physical_dispatch_authorized=False,
        authorized_backend=None, allowed_backends=None, commissioning_test=False,
        operator_test=False, embedded=False, parent=None,
    ):
        title = (
            "Controller · Direct operator test" if commissioning_test
            else "Controller · Studio-hosted SFC operator test" if operator_test
            else "Controller · Studio-hosted runtime"
        )
        super().__init__("" if embedded else title, parent)
        if type(physical_dispatch_authorized) is not bool:
            raise TypeError("physical_dispatch_authorized must be an explicit boolean")
        if type(commissioning_test) is not bool:
            raise TypeError("commissioning_test must be an explicit boolean")
        if type(operator_test) is not bool:
            raise TypeError("operator_test must be an explicit boolean")
        if type(embedded) is not bool:
            raise TypeError("embedded must be an explicit boolean")
        if commissioning_test and operator_test:
            raise ValueError("commissioning_test and operator_test are separate build channels")
        if commissioning_test and (
            not physical_dispatch_authorized or authorized_backend != "direct_psoc"
        ):
            raise ValueError("commissioning_test requires explicit Direct PSoC authorization")
        if operator_test and not physical_dispatch_authorized:
            raise ValueError("operator_test requires explicit physical dispatch authorization")
        if operator_test and allowed_backends is None:
            raise ValueError("operator_test requires an explicit allowed_backends allowlist")
        if operator_test and authorized_backend is not None:
            raise ValueError("operator_test uses allowed_backends instead of a fixed authorized_backend")
        self._allowed_backends = _normalize_allowed_backends(
            allowed_backends, authorized_backend
        )
        self._panel = panel
        self._chart_supplier = chart_supplier
        self._authorized = physical_dispatch_authorized
        self._authorized_backend = authorized_backend
        self._commissioning_test = commissioning_test
        self._operator_test = operator_test
        self._simulation_active = False
        self._detached = False
        self._state = HostedSfcState.IDLE
        self._start_attempt_active = False
        self._start_attempt_status = None
        self._start_attempt_message = None
        layout = QVBoxLayout(self)
        if embedded:
            layout.setContentsMargins(4, 4, 4, 4)
            layout.setSpacing(2)
        if self._commissioning_test:
            notice = (
                "Direct operator test is enabled for this build; commissioning and physical behavior remain unverified."
            )
        elif self._operator_test:
            notice = (
                "Studio-hosted SFC operator test is enabled for this build; "
                "target behavior and commissioning remain unverified."
            )
        elif not self._authorized:
            notice = "Physical Run unavailable: commissioning evidence is not enabled for this build."
        elif self._authorized_backend is not None:
            notice = f"Physical dispatch is scoped to {self._authorized_backend}."
        else:
            notice = "Physical dispatch commissioned for this build."
        self.notice = QLabel(
            "Runtime owner: Studio · Transitions run on this PC, not inside the PLC.\n"
            + notice
        )
        self.notice.setWordWrap(True)
        self.notice.setToolTip(self.notice.text())
        if embedded:
            self.notice.hide()
        layout.addWidget(self.notice)
        buttons = QHBoxLayout()
        if embedded:
            buttons.setSpacing(4)
        self.run_button = QPushButton("Run on connected controller")
        self.run_button.clicked.connect(self._run)
        self.run_button.setMinimumHeight(26 if embedded else 30)
        buttons.addWidget(self.run_button)
        self.stop_button = QPushButton("STOP SFC")
        self.stop_button.clicked.connect(lambda: self._panel.stop_sfc("operator_stop"))
        self.stop_button.setMinimumHeight(26 if embedded else 30)
        buttons.addWidget(self.stop_button)
        if self._commissioning_test:
            initial_status = "DIRECT OPERATOR TEST enabled · physical behavior and commissioning remain unverified"
        elif self._operator_test:
            initial_status = (
                "STUDIO-HOSTED SFC OPERATOR TEST enabled · target behavior is unverified"
            )
        elif not self._authorized:
            initial_status = "IDLE · Physical Run unavailable: commissioning evidence is not enabled for this build"
        elif self._authorized_backend is not None:
            initial_status = f"IDLE · Physical dispatch is scoped to {self._authorized_backend}"
        else:
            initial_status = "IDLE · Physical dispatch commissioned for this build"
        self.status_line = QLabel(initial_status)
        self.status_line.setWordWrap(embedded)
        self.status_line.setMinimumHeight(22 if embedded else 26)
        if embedded:
            self.status_line.setMaximumHeight(38)
        self.status_line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.status_line.setToolTip(initial_status)
        buttons.addWidget(self.status_line, 1)
        layout.addLayout(buttons)
        self.status = QLabel("No hosted SFC run · DI evidence unavailable until a validated run starts")
        self.status.setWordWrap(True)
        self.status_scroll = QScrollArea(self)
        self.status_scroll.setWidgetResizable(True)
        self.status_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.status_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.status_scroll.setMinimumHeight(64)
        self.status_scroll.setMaximumHeight(144)
        self.status_scroll.setWidget(self.status)
        self.details_panel = QFrame(self)
        detail_layout = QVBoxLayout(self.details_panel)
        detail_layout.setContentsMargins(2, 2, 2, 2)
        detail_layout.setSpacing(4)
        detail_layout.addWidget(self.status_scroll)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(256)
        self.log.setMinimumHeight(48)
        self.log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.log.setMaximumHeight(120)
        detail_layout.addWidget(self.log)
        layout.addWidget(self.details_panel)
        self.details_panel.show()
        panel.sfc_status_changed.connect(self._on_status)
        self._panel_refresh_signals = []
        for name in ("backend_mode_changed", "connection_changed", "status_changed"):
            signal = getattr(panel, name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self._panel_state_changed)
                self._panel_refresh_signals.append(signal)
        self._update_buttons()

    @property
    def active(self):
        return bool(self._panel.sfc_active)

    def set_simulation_active(self, active):
        self._simulation_active = bool(active)
        self._update_buttons()

    def _update_buttons(self):
        # The panel performs connection/freshness/identity admission at click
        # time. This widget never inspects its communication worker or service.
        panel_backend = getattr(self._panel, "backend_mode", None)
        backend_allowed = (
            type(panel_backend) is str and panel_backend in self._allowed_backends
        )
        self.run_button.setEnabled(
            self._authorized and backend_allowed and not self.active and not self._simulation_active
        )
        self.stop_button.setEnabled(
            self.active and self._state not in {HostedSfcState.STOPPING, HostedSfcState.UNRESOLVED}
        )

    def _run(self):
        if not self._authorized or self._simulation_active or self.active:
            return
        selected_backend = getattr(self._panel, "backend_mode", None)
        if type(selected_backend) is not str or selected_backend not in self._allowed_backends:
            message = "Start blocked · this build does not authorize the selected backend"
            self.status.setText(message)
            self.status_line.setText(message)
            self.status_line.setToolTip(message)
            self._update_buttons()
            return
        try:
            chart = self._chart_supplier()
            if chart.execution_owner != "studio_hosted":
                raise ValueError("This view requires Runtime owner: Studio-hosted")
        except Exception as exc:
            QMessageBox.warning(self, "SFC start blocked", str(exc))
            return
        answer = QMessageBox.question(
            self,
            (
                "Start Direct operator SFC test" if self._commissioning_test else
                "Start Studio-hosted SFC operator test" if self._operator_test else
                "Start physical SFC"
            ),
            "This chart can move the robot and change outputs. Confirm exclusive control of the connected controller and a clear work area.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if getattr(self._panel, "backend_mode", None) != selected_backend:
            message = "Start blocked · the selected backend changed during confirmation"
            self.status.setText(message)
            self.status_line.setText(message)
            self.status_line.setToolTip(message)
            self._update_buttons()
            return
        self._start_attempt_status = None
        self._start_attempt_message = None
        self._start_attempt_active = True
        try:
            start_kwargs = {
                "confirmed_exclusive_control": True,
                "physical_dispatch_authorized": self._authorized,
                "authorized_backend": selected_backend,
            }
            if (
                selected_backend == "codesys"
                and getattr(self._panel, "supports_sfc_draft_supplier", False) is True
            ):
                start_kwargs["draft_chart_supplier"] = self._chart_supplier
            started = self._panel.start_sfc(chart, **start_kwargs)
        finally:
            self._start_attempt_active = False
        if not started:
            status = self._start_attempt_status
            if status is not None and status.message.strip():
                reason = status.message.strip()
                message = reason
                self.log.appendPlainText(message)
                status_signal = getattr(self._panel, "status_changed", None)
                if callable(getattr(status_signal, "emit", None)):
                    status_signal.emit(f"Studio-hosted SFC start blocked: {reason}")
            elif self._start_attempt_message:
                message = self._start_attempt_message
                self.log.appendPlainText(message)
            else:
                message = "Start blocked · See Studio Messages for the admission reason"
            self.status.setText(message)
            self.status_line.setText(message)
            self.status_line.setToolTip(message)
        self._update_buttons()

    def _on_status(self, status):
        if not isinstance(status, HostedSfcStatus):
            return
        if self._start_attempt_active:
            self._start_attempt_status = status
        self._state = status.state
        snapshot = status.runtime_snapshot
        lines = [f"{status.state.value} · {status.message}"]
        if snapshot is not None:
            lines.append(
                f"Step {snapshot.active_step_id or '—'} · Action {snapshot.active_action_id or '—'} "
                f"· DI {snapshot.input_status.value if snapshot.input_status else 'unavailable'}"
            )
            if snapshot.input_reason or snapshot.reason:
                lines.append(snapshot.reason or snapshot.input_reason)
            lines.extend(runtime_diagnostic_lines(snapshot))
            self.log.setPlainText("\n".join(
                f"{event.sequence} · {event.kind.value} · {event.message}" for event in snapshot.events
            ))
            self.runtime_status_changed.emit(snapshot)
        self.status.setText("\n".join(lines))
        summary = f"{status.state.value} · {status.message}"
        if snapshot is not None:
            reason = snapshot.reason or snapshot.input_reason
            if reason and reason not in summary:
                summary += f" · {reason}"
        self.status_line.setText(summary)
        self.status_line.setToolTip("\n".join(lines))
        self._update_buttons()
        self.activity_changed.emit(self.active)

    def _panel_state_changed(self, *_args):
        if self._start_attempt_active:
            self._start_attempt_message = next(
                (
                    message for message in reversed(_args)
                    if type(message) is str
                    and message.startswith("Studio-hosted SFC start blocked:")
                ),
                self._start_attempt_message,
            )
        self._update_buttons()

    def detach(self):
        """Do not detach supervision from an active or unresolved lease."""
        if self.active:
            return False
        if self._detached:
            return True
        self._panel.sfc_status_changed.disconnect(self._on_status)
        for signal in self._panel_refresh_signals:
            signal.disconnect(self._panel_state_changed)
        self._panel_refresh_signals.clear()
        self._detached = True
        return True
