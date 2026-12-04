from __future__ import annotations

import json

import scara_studio.app as app_module
from scara_studio.app import MainWindow


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for slot in tuple(self._slots):
            slot(*args)


class _FakeOpcUaMonitorWorker:
    def __init__(self, *, parent=None):
        self.parent = parent
        self.status_received = _FakeSignal()
        self.connection_state = _FakeSignal()
        self.error_message = _FakeSignal()
        self.telemetry_received = _FakeSignal()
        self.legacy_connection_state = _FakeSignal()
        self.legacy_error_message = _FakeSignal()
        self.finished = _FakeSignal()
        self.endpoints = []
        self.disconnect_calls = 0
        self.running = False

    def connect_opcua(self, endpoint):
        self.endpoints.append(endpoint)

    def disconnect_extension(self):
        self.disconnect_calls += 1

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running


def _old_modbus_preferences(path):
    path.write_text(json.dumps({
        "schema_version": 4,
        "preferences": {
            "language": "en",
            "monitor_host": "192.168.1.44",
            "extension_port": 1503,
            "unit_id": 7,
            "damaged_do_channels": [],
            "codesys_transport": "modbus_tcp",
            "opcua_endpoint": "opc.tcp://127.0.0.1:4840",
        },
    }), encoding="utf-8")


def test_studio_uses_only_opcua_and_retires_before_reconnect(qtbot, monkeypatch, tmp_path):
    settings_path = tmp_path / "preferences.json"
    _old_modbus_preferences(settings_path)
    workers = []

    def opcua_factory(**kwargs):
        worker = _FakeOpcUaMonitorWorker(**kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", opcua_factory)
    # The application must not even expose the previous dual-transport worker route.
    assert not hasattr(app_module, "SharedReadOnlyMonitorWorker")

    window = MainWindow(settings_path=settings_path)
    qtbot.addWidget(window)
    window._set_program_kind("sequence")
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("codesys"))

    assert window._using_opcua_transport()
    assert window.opcua_endpoint_edit.text() == "opc.tcp://127.0.0.1:4840"
    assert not hasattr(window, "codesys_transport_combo")
    assert not hasattr(window, "monitor_host_edit")
    assert not hasattr(window, "monitor_port_spin")
    assert not hasattr(window, "monitor_unit_spin")
    assert window.sequence_execute_button.isEnabled()
    assert not window.export_profile_button.isEnabled()
    assert "CODESYS OPC UA control" in window.program_control_status_label.text()
    assert "/ Unit" not in window.program_control_status_label.text()

    monitor_tab_titles = [window.monitor_tabs.tabText(index) for index in range(window.monitor_tabs.count())]
    assert "I/O & Trends" in monitor_tab_titles
    assert all("Modbus" not in title for title in monitor_tab_titles)
    assert window.legacy_telemetry_view.connect_button is None
    assert window.legacy_telemetry_view.disconnect_button is None

    window.connect_monitor_button.click()
    worker = window.monitor_worker
    assert worker is workers[0]
    assert worker.endpoints == ["opc.tcp://127.0.0.1:4840"]
    assert worker.isRunning()
    assert window.legacy_telemetry_worker is worker
    assert window._monitor_requested and window._legacy_telemetry_requested
    assert window.legacy_telemetry_view.status_label.text().startswith("OPC UA TELEMETRY")
    assert not window._queue_codesys_sequence_request(object())
    assert not window._queue_settings_request(object())
    assert "read-only" in window.controller_parameters_page.gate_reason_label.text().lower()

    blockers = []
    monkeypatch.setattr(
        window, "_show_sequence_start_blocker",
        lambda mode, message: blockers.append((mode, message)),
    )
    window.execute_sequence()
    assert blockers and "disconnect the read-only monitor" in blockers[-1][1].lower()

    # Compatibility callers share the central OPC UA session; they cannot open Modbus.
    window.connect_legacy_telemetry()
    assert len(workers) == 1

    window.disconnect_monitor_button.click()
    assert worker.disconnect_calls == 1
    assert window._monitor_requested and window._legacy_telemetry_requested
    assert not window.connect_monitor_button.isEnabled()

    # The endpoint is released only when the worker has fully retired.
    worker.running = False
    worker.finished.emit()
    assert window.monitor_worker is None
    assert window.legacy_telemetry_worker is None
    assert not window._monitor_requested and not window._legacy_telemetry_requested
    assert window.connect_monitor_button.isEnabled()

    window.connect_monitor_button.click()
    assert len(workers) == 2
    assert workers[1].endpoints == ["opc.tcp://127.0.0.1:4840"]
    workers[1].error_message.emit("endpoint unavailable")
    workers[1].legacy_error_message.emit("endpoint unavailable")
    workers[1].connection_state.emit("disconnected")
    workers[1].legacy_connection_state.emit("disconnected")
    assert window.monitor_worker is workers[1]
    workers[1].running = False
    workers[1].finished.emit()
    assert window.monitor_worker is None
    window.close()
    saved = json.loads(settings_path.read_text(encoding="utf-8"))
    assert set(saved["preferences"]) == {"language", "damaged_do_channels", "opcua_endpoint"}


def test_window_construction_does_not_create_any_network_worker(qtbot, monkeypatch, tmp_path):
    def forbidden_factory(**_kwargs):
        raise AssertionError("Network workers are created only after explicit connect")

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", forbidden_factory)
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)

    assert window.monitor_worker is None
    assert not window._monitor_requested
    assert window._using_opcua_transport()
    window.close()


def test_invalid_opcua_endpoint_is_rejected_before_worker_construction(qtbot, monkeypatch, tmp_path):
    def forbidden_factory(**_kwargs):
        raise AssertionError("Invalid endpoint must be rejected before worker construction")

    monkeypatch.setattr(app_module, "OpcUaReadOnlyMonitorWorker", forbidden_factory)
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.opcua_endpoint_edit.setText("opc.tcp://192.168.1.50:4840")

    window.connect_monitor()

    assert window.monitor_worker is None
    assert not window._monitor_requested
    window.close()
