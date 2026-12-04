"""Direct PSoC reconnect ownership regressions."""

from __future__ import annotations

import time
from threading import Event

import pytest
from PySide6.QtCore import QObject, QThread, Signal

from scara_studio.psoc_direct import (
    MOTION_FAULT,
    MOTION_IDLE,
    PLC_WATCHDOG_KEEPALIVE_CAPABILITY,
    DirectPsocSnapshot,
)
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.di_adapter import DIRECT_DI_MAP_VERSION
from scara_studio.sfc.events import RuntimeState
from scara_studio.sfc.hosted_adapter import HostedSfcState
from scara_studio.ui import psoc_direct_panel as psoc_panel_ui
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


class _LifecycleWorker(QObject):
    snapshot_ready = Signal(object)
    sfc_source_ready = Signal(object)
    status_changed = Signal(str)
    connection_changed = Signal(bool)
    action_finished = Signal(str, bool, str)
    drive_state_changed = Signal(bool, bool, str, object, object)
    drive_enable_state_changed = Signal(int, int)
    teach_hold_required_changed = Signal(bool)
    home_config_state_changed = Signal(object)
    home_config_cache_state_changed = Signal(object)
    reference_state_changed = Signal(object)
    finished = Signal()

    def __init__(self, *_args, **_kwargs):
        super().__init__()
        self.running = False
        self._armed = False
        self._client_session = 1
        self.actions = []

    def start(self):
        self.running = True

    def isRunning(self):
        return self.running

    def request_disconnect(self):
        self.connection_changed.emit(False)

    def wait(self, _timeout_ms):
        self.running = False
        return True

    def finish(self):
        self.running = False
        self.finished.emit()

    def queue_action(self, kind, *args, token=None):
        self.actions.append((kind, args, token))
        return True


class _UnresolvedHostedLease:
    def __init__(self):
        self.state = HostedSfcState.UNRESOLVED
        self.active = True
        self.tick_count = 0

    def on_transport_ending(self, *_args):
        pass

    def on_disconnected(self):
        pass

    def tick(self, _now_ms):
        self.tick_count += 1


class _ShutdownIntentService:
    def __init__(self, host_supplier, *, enabled, keepalive_mode):
        self.client = type("_Client", (), {"connected": True})()
        self.snapshot = type("_Snapshot", (), {"map_supported": True})()
        self.enabled = enabled
        self.busy = False
        self._keepalive_mode = keepalive_mode
        self._host_supplier = host_supplier
        self.write_intents = []

    def queue_action(self, kind, *, token):
        host = self._host_supplier()
        self.write_intents.append((kind, token, host.state if host is not None else None))
        return True


class _DisconnectIntentWorker(_LifecycleWorker):
    def __init__(
        self, *args, host_supplier, runner_supplier, shutdown_mode, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self._host_supplier = host_supplier
        self._runner_supplier = runner_supplier
        self._may_have_issued = False
        self._service = _ShutdownIntentService(
            host_supplier,
            enabled=shutdown_mode == "stop",
            keepalive_mode="fc04",
        )
        self.host_state_at_disconnect_request = None
        self.runner_state_at_disconnect_request = None

    def request_disconnect(self):
        host = self._host_supplier()
        runner = self._runner_supplier()
        self.host_state_at_disconnect_request = host.state if host is not None else None
        self.runner_state_at_disconnect_request = runner.state

        should_stop = bool(
            self._service.snapshot.map_supported
            and (self._service.enabled or self._service.busy or self._may_have_issued)
        )
        if should_stop and self._service.client.connected:
            if self._service.queue_action("stop", token="__disconnect_stop__"):
                self.connection_changed.emit(False)
                return
        if self._service.client.connected and (
            self._service.enabled or self._service._keepalive_mode == "fc04"
        ):
            self._service.queue_action("disarm", token="__disconnect_disarm__")
        self.connection_changed.emit(False)


def _fresh_fault_snapshot():
    words = [0] * 125
    words[80] = DIRECT_DI_MAP_VERSION
    words[81] = PLC_WATCHDOG_KEEPALIVE_CAPABILITY
    words[97] = MOTION_FAULT
    words[98] = 1
    return DirectPsocSnapshot(
        words=tuple(words),
        ao_commands=(0, 0, 0, 0),
        received_monotonic_s=time.monotonic(),
        fc04_elapsed_ms=10,
    )


def _fresh_motion_snapshot():
    words = [0] * 125
    words[80] = DIRECT_DI_MAP_VERSION
    words[97] = MOTION_IDLE
    words[98] = 0
    return DirectPsocSnapshot(
        words=tuple(words),
        ao_commands=(0, 0, 0, 0),
        received_monotonic_s=time.monotonic(),
        fc04_elapsed_ms=10,
    )


def _di_only_two_step_chart():
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "disconnectRecoveryChart",
            "name": "Disconnect recovery test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "first",
            "points": [],
            "tools": [],
            "steps": [
                {"id": "first", "name": "First", "entry_actions": [], "step_timeout_ms": 10000},
                {"id": "second", "name": "Second", "entry_actions": [], "step_timeout_ms": 10000},
            ],
            "transitions": [
                {
                    "id": "first-to-second",
                    "from": "first",
                    "to": "second",
                    "guard": {"kind": "rising", "channel": 3},
                    "stable_ms": 1000,
                    "wait_timeout_ms": 5000,
                    "priority": 0,
                }
            ],
        }
    )


class _ThreadLifecycleWorker(QThread):
    snapshot_ready = Signal(object)
    sfc_source_ready = Signal(object)
    status_changed = Signal(str)
    connection_changed = Signal(bool)
    action_finished = Signal(str, bool, str)
    drive_state_changed = Signal(bool, bool, str, object, object)
    drive_enable_state_changed = Signal(int, int)
    teach_hold_required_changed = Signal(bool)
    home_config_state_changed = Signal(object)
    home_config_cache_state_changed = Signal(object)
    reference_state_changed = Signal(object)

    def __init__(self, *_args, **_kwargs):
        super().__init__()
        self._disconnect_requested = Event()
        self._run_exited = Event()
        self._armed = False
        self._client_session = 1

    def run(self):
        try:
            self.connection_changed.emit(True)
            self._disconnect_requested.wait(2.0)
            self.connection_changed.emit(False)
        finally:
            self._run_exited.set()

    def request_disconnect(self):
        self._disconnect_requested.set()


def test_stopping_worker_keeps_connect_owned_until_finished_and_drops_late_events(
    qtbot, monkeypatch
):
    workers = []

    def make_worker(*args, **kwargs):
        worker = _LifecycleWorker(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.connect_direct()
    worker_a = workers[0]
    generation_a = panel._worker_generation
    worker_a.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)

    panel.disconnect()
    qtbot.waitUntil(lambda: not panel._connected)

    # A disconnected worker keeps the connection slot until its finished
    # cleanup reaches the GUI thread.
    assert panel._worker is worker_a
    assert panel.is_connected
    panel.connect_direct()
    assert workers == [worker_a]

    worker_a.finish()
    qtbot.waitUntil(lambda: panel._worker is None)

    panel.connect_direct()
    worker_b = workers[1]
    worker_b.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)

    dispatched = []
    for callback_name in (
        "_on_sfc_source_ready",
        "_on_snapshot",
        "_on_worker_status",
        "_on_worker_connection",
        "_on_action_finished",
        "_on_drive_state",
        "_on_drive_enable_state",
        "_on_teach_hold_required_changed",
        "_on_home_config_state",
        "_on_home_config_cache_state",
        "_on_reference_state_changed",
    ):
        monkeypatch.setattr(
            panel,
            callback_name,
            lambda *_args, callback_name=callback_name: dispatched.append(callback_name),
        )
    for event_name in (
        "sfc_source",
        "snapshot",
        "status",
        "connection",
        "action_finished",
        "drive_state",
        "drive_enable_state",
        "teach_hold_required",
        "home_config",
        "home_config_cache",
        "reference_state",
    ):
        panel._dispatch_worker_event(worker_a, generation_a, event_name, object())
    panel._dispatch_worker_event(worker_a, generation_a, "finished", None)

    assert panel._worker is worker_b
    assert panel._connected
    assert panel._worker_generation != generation_a
    assert dispatched == []
    assert panel.shutdown()


def test_unresolved_sfc_allows_transport_reconnect_only_after_worker_cleanup(
    qtbot, monkeypatch
):
    workers = []

    def make_worker(*args, **kwargs):
        worker = _LifecycleWorker(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.connect_direct()
    worker_a = workers[0]
    generation_a = panel._worker_generation
    worker_a.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)

    host = _UnresolvedHostedLease()
    panel._hosted_sfc = host
    panel._sequence_runner._state = "unresolved"
    panel._last_snapshot = object()
    panel._latest_sfc_source_pair = (object(), object())
    panel._armed = True
    panel._enable_state_received = True
    panel._enabled_axis_mask = 0x0007
    panel._enable_known_mask = 0x0007

    panel.disconnect()
    qtbot.waitUntil(lambda: not panel._connected)
    assert host.state is HostedSfcState.UNRESOLVED
    assert panel.is_connected
    assert not panel.connect_button.isEnabled()

    # A transport slot remains owned until the old worker has actually exited.
    panel.connect_direct()
    assert workers == [worker_a]

    worker_a.finish()
    qtbot.waitUntil(lambda: panel._worker is None)
    assert panel.connect_button.isEnabled()

    panel._last_snapshot = object()
    panel._latest_sfc_source_pair = (object(), object())
    panel.connect_direct()

    assert len(workers) == 2
    worker_b = workers[1]
    generation_b = panel._worker_generation
    assert panel._worker is worker_b
    assert generation_b != generation_a
    assert panel._last_snapshot is None
    assert panel._latest_sfc_source_pair is None
    assert not panel._armed
    assert not panel._enable_state_received
    assert panel._enabled_axis_mask == 0
    assert panel._enable_known_mask == 0
    assert panel._hosted_sfc is host
    assert panel.sfc_recovery_pending
    assert host.state is HostedSfcState.UNRESOLVED
    assert panel._sequence_runner.state == "unresolved"

    worker_b.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)
    recovered_snapshot = _fresh_fault_snapshot()
    panel._on_snapshot(recovered_snapshot)
    panel._advance_sfc_and_runner()

    assert panel._snapshot_map_supported()
    assert panel._snapshot_keepalive_capable()
    assert panel._snapshot_can_reset_fault()
    assert panel.sfc_recovery_pending
    assert panel.sfc_active
    assert host.tick_count >= 1
    assert host.state is HostedSfcState.UNRESOLVED
    assert panel._sequence_runner.state == "unresolved"
    assert worker_b.actions == []
    assert not panel.arm_button.isEnabled()
    assert not panel.enable_button.isEnabled()
    assert not panel.disarm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()
    assert not panel.stop_button.isEnabled()

    panel._dispatch_worker_event(
        worker_a, generation_a, "snapshot", _fresh_fault_snapshot()
    )
    assert panel._last_snapshot is recovered_snapshot
    assert panel._worker is worker_b
    assert panel._worker_generation == generation_b
    assert worker_b.actions == []
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("shutdown_mode", "expected_write"),
    [("stop", "stop"), ("disarm", "disarm")],
)
def test_explicit_disconnect_latches_di_only_host_before_worker_shutdown_write(
    qtbot, monkeypatch, shutdown_mode, expected_write
):
    workers = []
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    def make_worker(*args, **kwargs):
        worker = _DisconnectIntentWorker(
            *args,
            host_supplier=lambda: panel._hosted_sfc,
            runner_supplier=lambda: panel._sequence_runner,
            shutdown_mode=shutdown_mode,
            **kwargs,
        )
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)

    panel.connect_direct()
    worker_a = workers[0]
    worker_a.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)
    panel._armed = True
    worker_a._armed = True
    panel._last_snapshot = _fresh_motion_snapshot()

    assert panel.start_sfc(
        _di_only_two_step_chart(),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
    )
    host = panel._hosted_sfc
    assert host is not None
    assert host.state is HostedSfcState.RUNNING
    assert worker_a.actions == []  # The chart has only DI transitions.

    panel.disconnect()
    assert worker_a.host_state_at_disconnect_request is HostedSfcState.UNRESOLVED
    assert worker_a._service.write_intents == [
        (expected_write, f"__disconnect_{expected_write}__", HostedSfcState.UNRESOLVED)
    ]
    assert host.state is HostedSfcState.UNRESOLVED
    assert panel.sfc_recovery_pending
    assert panel._worker is worker_a
    assert panel.is_connected
    assert not panel.connect_button.isEnabled()

    panel.connect_direct()
    assert workers == [worker_a]

    worker_a.finish()
    qtbot.waitUntil(lambda: panel._worker is None)
    frozen_runtime_snapshot = host.runtime_snapshot
    assert panel.sfc_recovery_pending

    panel.connect_direct()
    assert len(workers) == 2
    worker_b = workers[1]
    worker_b.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)
    recovered_snapshot = _fresh_fault_snapshot()
    panel._on_snapshot(recovered_snapshot)

    assert panel._snapshot_can_reset_fault()
    assert panel.sfc_recovery_pending
    assert panel._hosted_sfc is host
    assert host.state is HostedSfcState.UNRESOLVED
    assert host.runtime_snapshot is frozen_runtime_snapshot
    assert worker_b.actions == []
    assert worker_b._service.write_intents == []
    assert not panel.arm_button.isEnabled()
    assert not panel.enable_button.isEnabled()
    assert not panel.disarm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()
    assert not panel.stop_button.isEnabled()
    assert panel.shutdown()


def test_natural_disconnect_of_di_only_chart_fails_locally_then_recovers(
    qtbot, monkeypatch
):
    workers = []

    def make_worker(*args, **kwargs):
        worker = _LifecycleWorker(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.connect_direct()
    worker_a = workers[0]
    worker_a.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)
    panel._armed = True
    worker_a._armed = True
    panel._last_snapshot = _fresh_motion_snapshot()

    assert panel.start_sfc(
        _di_only_two_step_chart(),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
    )
    host = panel._hosted_sfc
    assert host is not None
    assert host.state is HostedSfcState.RUNNING
    assert worker_a.actions == []

    # Model a socket loss reported by the worker. This is not operator disconnect.
    worker_a.connection_changed.emit(False)
    qtbot.waitUntil(lambda: not panel._connected)

    assert host.state is HostedSfcState.FAILED
    assert not host.active
    assert not panel.sfc_active
    assert not panel.sfc_recovery_pending
    assert host.runtime_snapshot is not None
    assert host.runtime_snapshot.state is RuntimeState.FAULTED
    assert panel._sequence_runner.state == "idle"
    assert worker_a.actions == []
    assert panel._worker is worker_a
    assert panel.is_connected
    assert not panel.connect_button.isEnabled()

    panel.connect_direct()
    assert workers == [worker_a]

    worker_a.finish()
    qtbot.waitUntil(lambda: panel._worker is None)
    assert panel.connect_button.isEnabled()
    panel.connect_direct()
    assert len(workers) == 2

    worker_b = workers[1]
    assert panel._worker is worker_b
    assert not panel._armed
    assert not worker_b._armed
    assert panel._last_snapshot is None
    assert not panel.arm_button.isEnabled()
    assert not panel.enable_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()

    worker_b.connection_changed.emit(True)
    qtbot.waitUntil(lambda: panel._connected)
    assert not panel._snapshot_can_arm()
    assert not panel._snapshot_can_reset_fault()
    assert not panel.arm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()

    healthy = _fresh_motion_snapshot()
    panel._on_snapshot(healthy)
    assert panel._snapshot_can_arm()
    assert panel.arm_button.isEnabled()
    assert not panel.enable_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()
    assert not panel._armed
    assert not worker_b._armed
    assert worker_b.actions == []
    assert host.state is HostedSfcState.FAILED
    assert not host.active
    assert panel._sequence_runner.state == "idle"

    faulted = _fresh_fault_snapshot()
    panel._on_snapshot(faulted)
    assert panel._snapshot_can_reset_fault()
    assert panel.reset_fault_button.isEnabled()
    assert not panel.arm_button.isEnabled()
    assert not panel._armed
    assert not worker_b._armed
    assert worker_b.actions == []
    assert panel.shutdown()


def test_real_worker_thread_delivers_panel_callbacks_on_gui_thread_and_reconnects(
    qtbot, monkeypatch
):
    workers = []

    def make_worker(*args, **kwargs):
        worker = _ThreadLifecycleWorker(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    callback_threads = []
    on_connection = panel._on_worker_connection

    def record_connection_thread(connected):
        callback_threads.append(QThread.currentThread() == panel.thread())
        on_connection(connected)

    monkeypatch.setattr(panel, "_on_worker_connection", record_connection_thread)

    for _ in range(3):
        panel.connect_direct()
        worker = workers[-1]
        run_exited = worker._run_exited
        qtbot.waitUntil(lambda: panel._connected)
        assert worker.isRunning()

        panel.disconnect()
        qtbot.waitUntil(lambda: panel._worker is None)
        assert run_exited.is_set()
        assert not panel.is_connected

    assert len(workers) == 3
    assert callback_threads == [True] * 6


def test_worker_constructor_failure_releases_connect_gate(qtbot, monkeypatch):
    def fail_constructor(*_args, **_kwargs):
        raise RuntimeError("worker constructor failed")

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", fail_constructor)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.connect_direct()

    assert panel._worker is None
    assert not panel.is_connected
    assert panel.connect_button.isEnabled()
    assert not panel.disconnect_button.isEnabled()
    assert "worker constructor failed" in panel.connection_label.text()


def test_partially_started_worker_stays_owned_until_finished_after_start_error(
    qtbot, monkeypatch
):
    workers = []

    class _StartFailureWorker(_LifecycleWorker):
        def start(self):
            self.running = True
            raise RuntimeError("worker start failed")

        def request_disconnect(self):
            super().request_disconnect()
            self.running = False

    def make_worker(*args, **kwargs):
        worker = _StartFailureWorker(*args, **kwargs)
        workers.append(worker)
        return worker

    monkeypatch.setattr(psoc_panel_ui, "_DirectPsocWorker", make_worker)
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.connect_direct()

    worker = workers[0]
    assert not worker.running  # Recovery requested its normal shutdown path.
    assert panel._worker is worker
    assert panel.is_connected
    assert "worker start failed" in panel.connection_label.text()

    worker.finished.emit()
    qtbot.waitUntil(lambda: panel._worker is None)
    assert not panel.is_connected
    assert panel.connect_button.isEnabled()
