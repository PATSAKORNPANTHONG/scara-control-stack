from types import SimpleNamespace
from unittest.mock import Mock

from scara_studio.app import MainWindow


class _Worker:
    def __init__(self, *, running):
        self.running = running
        self._actions = []
        self._armed = False
        self.disconnect_requested = False

    def isRunning(self):
        return self.running

    def request_disconnect(self):
        self.disconnect_requested = True
        self.running = False

    def wait(self, _timeout_ms):
        self.running = False
        return True

    def deleteLater(self):
        pass


def _sequence_status(state):
    return SimpleNamespace(
        state=state,
        mode="Direct PSoC",
        current_block_id="set-do",
        completed_blocks=0,
        total_blocks=1,
        message="Sequence outcome is unknown",
    )


def test_unresolved_disconnect_allows_status_refresh_without_unlocking_sequence(
    qtbot, monkeypatch
):
    window = MainWindow()
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    worker = _Worker(running=True)
    panel._worker = worker
    panel._connected = True
    panel._sequence_runner._state = "running"
    window._direct_sequence_status_received(_sequence_status("running"))

    panel.disconnect()
    assert worker.disconnect_requested
    worker.running = False
    panel._on_worker_connection(False)
    panel._on_worker_finished()

    assert panel._sequence_runner.state == "unresolved"
    assert window._sequence_document_locked
    assert window.editor._execution_locked
    assert not window.sequence_execute_button.isEnabled()
    assert not panel.is_connected
    assert not panel.arm_button.isEnabled()

    window._refresh_program_controls()
    assert window.program_connect_button.isEnabled()
    assert window.program_connect_button.text() == "Refresh status"

    connect = Mock()
    monkeypatch.setattr(panel, "connect_direct", connect)
    configure = Mock()
    monkeypatch.setattr(panel, "configure_backend", configure)
    window.program_connect_button.click()

    connect.assert_called_once_with()
    configure.assert_not_called()
    assert window._sequence_document_locked
    assert window.editor._execution_locked
    assert not window.sequence_execute_button.isEnabled()
    assert not panel.arm_button.isEnabled()
    assert not window._monitor_requested
    assert window.monitor_worker is None
    assert worker._actions == []


def test_unresolved_sequence_still_gates_connect_while_direct_transport_is_active(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    worker = _Worker(running=True)
    panel._worker = worker
    window._direct_sequence_status_received(_sequence_status("unresolved"))

    window._refresh_program_controls()

    assert window._sequence_document_locked
    assert panel.is_connected
    assert not window.program_connect_button.isEnabled()
    assert window.program_disconnect_button.isEnabled()
