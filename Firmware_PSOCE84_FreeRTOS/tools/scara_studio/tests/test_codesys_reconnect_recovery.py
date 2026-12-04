from __future__ import annotations

import socket

import scara_studio.app as app_module
from scara_studio.app import MainWindow


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in tuple(self._slots):
            slot(*args)


def test_opcua_reconnect_waits_for_session_retirement_and_uses_fresh_worker(
    qtbot, monkeypatch
):
    def forbid_network(*_args, **_kwargs):
        raise AssertionError("Network sockets are forbidden in this test")

    monkeypatch.setattr(socket, "socket", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)

    workers = []

    class FakeOpcUaMonitorWorker:
        def __init__(self, *, parent=None):
            self.parent = parent
            self.endpoint = None
            self.running = False
            self.disconnect_calls = 0
            self.status_received = _Signal()
            self.connection_state = _Signal()
            self.error_message = _Signal()
            self.telemetry_received = _Signal()
            self.legacy_connection_state = _Signal()
            self.legacy_error_message = _Signal()
            self.finished = _Signal()
            workers.append(self)

        def connect_opcua(self, endpoint):
            self.endpoint = endpoint

        def start(self):
            self.running = True

        def isRunning(self):
            return self.running

        def disconnect_extension(self):
            self.disconnect_calls += 1

        def retire(self):
            self.running = False
            self.finished.emit()

        def stop_monitor(self):
            self.retire()

        def wait(self, _timeout_ms):
            return not self.running

    def forbidden_modbus_worker(**_kwargs):
        raise AssertionError("The Studio UI must not construct a Modbus worker")

    monkeypatch.setattr(
        app_module, "OpcUaReadOnlyMonitorWorker", FakeOpcUaMonitorWorker
    )
    monkeypatch.setattr(
        app_module, "SharedReadOnlyMonitorWorker", forbidden_modbus_worker,
        raising=False,
    )

    window = MainWindow()
    qtbot.addWidget(window)
    try:
        first_endpoint = "opc.tcp://127.0.0.1:4841"
        window.opcua_endpoint_edit.setText(first_endpoint)
        window.connect_monitor()

        first = window.monitor_worker
        assert first is workers[0]
        assert first.endpoint == first_endpoint
        assert first.running
        assert window.legacy_telemetry_worker is first
        assert window._monitor_requested and window._legacy_telemetry_requested
        assert not window.connect_monitor_button.isEnabled()
        assert window.disconnect_monitor_button.isEnabled()

        window.disconnect_monitor()
        assert first.disconnect_calls == 1
        assert first.running
        assert window.monitor_worker is first
        assert not window.connect_monitor_button.isEnabled()

        # Reconnect stays closed until the old session's thread actually retires.
        first.retire()
        assert window.monitor_worker is None
        assert window.legacy_telemetry_worker is None
        assert not window._monitor_requested
        assert not window._legacy_telemetry_requested
        assert window.connect_monitor_button.isEnabled()

        second_endpoint = "opc.tcp://localhost:4840"
        window.opcua_endpoint_edit.setText(second_endpoint)
        window.connect_monitor()
        second = window.monitor_worker
        assert second is workers[1]
        assert second is not first
        assert second.endpoint == second_endpoint
        assert second.running
    finally:
        window.close()

    assert len(workers) == 2
    assert all(not worker.running for worker in workers)
