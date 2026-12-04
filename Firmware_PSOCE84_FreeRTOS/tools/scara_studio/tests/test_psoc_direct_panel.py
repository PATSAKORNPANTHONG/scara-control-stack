"""Offline tests for the direct PSoC panel and its connection lifecycle."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QPoint, QSocketNotifier, QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QCheckBox, QMessageBox, QPushButton, QScrollArea
from shiboken6 import isValid

from scara_studio.opcua_control import (
    OP_ENABLE,
    OpcUaControlRejectedError,
)
from scara_studio.psoc_direct import (
    DirectPsocAsyncService,
    DirectPsocSnapshot,
    PLC_WATCHDOG_KEEPALIVE_CAPABILITY,
)
from scara_studio.ui import psoc_direct_panel as psoc_panel_ui
from scara_studio.ui.psoc_direct_panel import (
    HOST,
    PORT,
    SOCKET_TIMEOUT_S,
    UNIT_ID,
    DirectPsocPanel,
    _DirectPsocWorker,
    _default_client_factory,
    _default_service_factory,
)


_TREND_SNAPSHOT_APIS = frozenset({
    "accepted_sequence",
    "active_command",
    "actual_counts",
    "axis_speed_rpm",
    "effective_source_age_ms",
    "ina_current_ma_x1000",
    "ina_quality",
    "input_word_fresh",
    "motion_fresh",
    "motion_state",
    "received_fresh",
})


class _TrendSnapshotDelegation:
    """Delegate only AxisTrendPlot's typed snapshot API to a real snapshot."""

    def __getattr__(self, name):
        if name not in _TREND_SNAPSHOT_APIS:
            raise AttributeError(name)
        words = tuple(self.words)
        received_times = getattr(self, "input_word_received_monotonic_s", None)
        if isinstance(received_times, dict):
            received_times = tuple(
                received_times.get(offset) for offset in range(len(words))
            )
        elif received_times is None:
            received_times = (self.received_monotonic_s,) * len(words)
        else:
            received_times = tuple(received_times)

        ao_received_at = getattr(self, "ao_commands_received_monotonic_s", None)
        if ao_received_at is None:
            ao_received_at = getattr(self, "ao_received_monotonic_s", None)
        snapshot = DirectPsocSnapshot(
            words=words,
            ao_commands=tuple(self.ao_commands),
            received_monotonic_s=self.received_monotonic_s,
            ao_commands_fresh=getattr(self, "ao_commands_fresh", True),
            input_word_received_monotonic_s=received_times,
            ao_commands_received_monotonic_s=ao_received_at,
        )
        return getattr(snapshot, name)


class _SnapshotDouble(_TrendSnapshotDelegation, SimpleNamespace):
    """Mutable legacy-shaped snapshot double with typed trend delegation."""


def _snapshot(words=None, ao_commands=(1000, 2000, 5000, 6000), ao_commands_fresh=True):
    values = [0] * 125 if words is None else list(words)
    values[80] = 7
    received_at = time.monotonic()
    snapshot = _SnapshotDouble(
        words=tuple(values),
        ao_commands=tuple(ao_commands),
        ao_commands_fresh=ao_commands_fresh,
        received_monotonic_s=received_at,
        map_supported=values[80] == 7,
    )

    def ao_commands_fresh_at(now_monotonic_s, max_age_ms=500):
        age_ms = (now_monotonic_s - snapshot.received_monotonic_s) * 1000
        return 0 <= age_ms < max_age_ms

    snapshot.ao_commands_fresh_at = ao_commands_fresh_at
    return snapshot


class _PerBlockSnapshot(_TrendSnapshotDelegation):
    """Snapshot double with address-indexed FC04 and separate FC03 receive times."""

    def __init__(self, words, *, received_by_offset=None, ao_received_monotonic_s=None,
                 ao_commands=(1000, 2000, 5000, 6000), ao_commands_fresh=True):
        self.words = tuple(words)
        self.ao_commands = tuple(ao_commands)
        self.ao_commands_fresh = ao_commands_fresh
        self.received_monotonic_s = time.monotonic()
        self.map_supported = self.words[80] == 7
        supplied = received_by_offset or {}
        self.input_word_received_monotonic_s = {
            offset: supplied.get(offset) for offset in range(len(self.words))
        }
        self.ao_received_monotonic_s = ao_received_monotonic_s

    def input_word_fresh(self, offset, now_monotonic_s, max_age_ms=700):
        received = self.input_word_received_monotonic_s.get(offset)
        if received is None:
            return False
        age_s = now_monotonic_s - received
        return 0 <= age_s * 1000 < max_age_ms

    def effective_source_age_ms(self, age_word_offset, now_monotonic_s):
        source_age_ms = self.words[age_word_offset]
        received = self.input_word_received_monotonic_s.get(age_word_offset)
        if source_age_ms == 0xFFFF or received is None:
            return None
        elapsed_ms = (now_monotonic_s - received) * 1000
        if elapsed_ms < 0:
            return None
        return source_age_ms + int(elapsed_ms)

    def ao_commands_fresh_at(self, now_monotonic_s, max_age_ms=500):
        if not self.ao_commands_fresh or self.ao_received_monotonic_s is None:
            return False
        age_ms = (now_monotonic_s - self.ao_received_monotonic_s) * 1000
        return 0 <= age_ms < max_age_ms


def _direct_words():
    words = [0] * 125
    words[4] = 0x0003
    words[5] = 0x0005
    words[0:4] = [101, 202, 303, 404]
    words[16:24] = [0, 1200, 0, 2300, 0, 4500, 0, 5600]
    words[32:34] = [1, 57920]  # 123456 as an unsigned high/low WORD pair
    words[38] = 24000
    words[41:43] = [0, 321]
    words[48:50] = [0, 1500]
    words[64] = words[68] = words[71] = words[72] = 0x0001
    words[76] = 0x0007
    words[80] = 7
    words[83] = words[87] = words[90] = 100
    words[97] = 0
    words[98] = 0
    words[114:120] = [25, 22, 2, 1, 8, 2]
    return words


def _do_ready_snapshot(words=None):
    values = _direct_words() if words is None else list(words)
    values[81] |= 0x0080  # IR81.7: relay transport synchronized.
    return _snapshot(values)


def _axis_ready_snapshot(*, status=1):
    words = _direct_words()
    # J3 is configured as the NC software stop; a normal command-ready frame
    # must report that input released (DI3 high).
    words[4] |= 1 << 2
    words[99] = 0x0007
    words[91:94] = [10, 10, 10]
    words[100:106] = [0, 100, 0, 200, 0, 300]
    words[106:109] = [status, status, status]
    words[120] = 10
    return _snapshot(words)


class _FakeClient:
    def __init__(self, events):
        self.events = events
        self.connected = False
        self.uncertain = False

    def connect(self):
        self.connected = True
        self.events.append(("connect", threading.get_ident()))

    def close(self):
        self.connected = False
        self.events.append(("close", threading.get_ident()))


class _ReadinessClient:
    def __init__(self):
        self.connected = False
        self.ready_reads = 0

    def connect(self):
        self.connected = True

    def fileno(self):
        return 47 if self.connected else -1

    @property
    def pending_io_interest(self):
        return frozenset({"read"}) if self.connected else frozenset()

    def read_ready(self):
        self.ready_reads += 1

    def close(self):
        self.connected = False


class _QtSocketNotifierProbe(QObject):
    activated = Signal(object)
    created = []
    Type = QSocketNotifier.Type

    def __init__(self, descriptor, kind, parent=None):
        super().__init__(parent)
        self.descriptor = descriptor
        self.kind = kind
        self.enabled = False
        self.emitted = False
        self.created.append((descriptor, kind, threading.get_ident()))
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._activate)

    def setEnabled(self, enabled):
        self.enabled = bool(enabled)
        if self.enabled and not self.emitted:
            self.timer.start(0)

    def _activate(self):
        if self.enabled and not self.emitted:
            self.emitted = True
            self.activated.emit(None)


class _AsyncServiceProbe(DirectPsocAsyncService):
    """Async-service double that records calls without blocking or Modbus I/O."""

    def __init__(self, client):
        super().__init__(client)
        self.snapshot = _snapshot(_direct_words())
        self.advance_calls = []
        self.actions = []
        self.queued_actions = []
        self.blocking_calls = []

    @property
    def next_deadline_s(self):
        return time.monotonic() if self.queued_actions else None

    def queue_action(self, kind, *args, token=""):
        if kind == "stop":
            self.queued_actions.clear()
        self.queued_actions.append((kind, args, token))
        return self.client.connected

    def advance(self, *, now=None, io_ready=False):
        self.advance_calls.append((threading.get_ident(), io_ready))
        if io_ready:
            self.client.read_ready()
        if self.queued_actions:
            kind, _args, token = self.queued_actions.pop(0)
            self.actions.append((kind, threading.get_ident()))
            if kind == "arm":
                self._armed = True
                self._async_arm_confirmed = True
                ok, message = True, "armed · FC04 connection-bound keepalive (500 ms lease)"
            elif kind == "stop":
                self._busy = False
                ok, message = True, "STOP accepted"
            elif kind == "disarm":
                self._armed = False
                ok, message = True, "disarmed · FC04 keepalive released"
            elif _args and _args[0] == "reject":
                ok, message = False, "service rejected action"
            else:
                ok, message = True, "service accepted action"
            self._events.append(("action_finished", (token, ok, message, kind)))
        if io_ready:
            self._events.append(("snapshot", self.snapshot))

    def poll(self):
        self.blocking_calls.append("poll")
        raise AssertionError("the asynchronous worker must not call blocking poll()")

    def arm(self):
        self.blocking_calls.append("arm")
        raise AssertionError("the asynchronous worker must queue arm()")

    def submit(self, *_args):
        self.blocking_calls.append("submit")
        raise AssertionError("the asynchronous worker must queue submit()")

    def disarm(self):
        self.blocking_calls.append("disarm")
        raise AssertionError("the asynchronous worker must queue disarm()")


class _MainThreadActionRecorder(QObject):
    def __init__(self):
        super().__init__()
        self.actions = []

    @Slot(str, bool, str)
    def record(self, token, ok, message):
        self.actions.append((token, ok, message, threading.get_ident()))


class _FakeService:
    def __init__(self, client, events, snapshot=None):
        self.client = client
        self.events = events
        self._snapshot = snapshot or _snapshot()
        self._armed = False
        self._busy = False
        self._command_status = "idle"
        self.enabled_mask = 0
        self.enable_known_mask = 0
        self.home_config_masks = None
        self.home_config_axis = -1
        self.home_config_sequence = -1
        self.drop_arm_on_poll = False
        self.fail_poll_when_armed = False
        self.arm_failure_status = None
        self.arm_failure_message = ""
        self.arm_failure_closes_client = False

    @property
    def enabled(self):
        return self._armed

    @property
    def busy(self):
        return self._busy

    @property
    def command_status(self):
        return self._command_status

    def poll(self):
        self.events.append(("poll", threading.get_ident()))
        if self.fail_poll_when_armed and self._armed:
            self._armed = False
            self._busy = False
            raise RuntimeError("watchdog heartbeat refused")
        if self.drop_arm_on_poll:
            self.drop_arm_on_poll = False
            self._armed = False
        return self._snapshot

    def arm(self):
        self.events.append(("arm", threading.get_ident()))
        if self.arm_failure_status is not None:
            self._armed = False
            self._busy = False
            self._command_status = self.arm_failure_status
            if self.arm_failure_closes_client and self.client is not None:
                self.client.connected = False
            raise RuntimeError(self.arm_failure_message)
        self._armed = True

    def disarm(self):
        self.events.append(("disarm", threading.get_ident()))
        self._armed = False

    def submit(self, command, axis=0, step_counts=100, speed_rpm=10, acceleration=10, timeout_ms=None):
        self.events.append(("submit", command, axis, step_counts, speed_rpm, acceleration, timeout_ms, threading.get_ident()))
        self._busy = command != "stop"

    def write_do(self, channel, value):
        self.events.append(("write_do", channel, value, threading.get_ident()))

    def write_ao(self, channel, value):
        self.events.append(("write_ao", channel, value, threading.get_ident()))

    def reset_fault(self):
        self.events.append(("reset_fault", threading.get_ident()))


class _QueueWorker:
    """Offline worker double for exercising confirmation and queue gates."""

    def __init__(self):
        self.actions = []
        self.running = True
        self._client_session = 1
        self.delete_later_called = False

    def isRunning(self):
        return self.running

    def queue_action(self, kind, *args, token=""):
        self.actions.append((kind, args, token))
        return True

    def request_disconnect(self):
        self.running = False

    def wait(self, _timeout_ms):
        return not self.running

    def deleteLater(self):
        self.delete_later_called = True


def _offline_panel(qtbot, snapshot=None, *, damaged_do_channels=None):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    if damaged_do_channels is not None:
        panel.set_damaged_do_channels(damaged_do_channels)
    worker = _QueueWorker()
    panel._worker = worker
    panel._connected = True
    if snapshot is not None:
        panel._on_snapshot(snapshot)
    else:
        panel._update_safety_buttons()
    return panel, worker


def test_offline_panel_snapshot_is_forwarded_to_axis_trends(qtbot):
    snapshot = _snapshot(_direct_words())
    panel, worker = _offline_panel(qtbot, snapshot)

    trend_samples = panel.axis_trends_page.visible_samples()
    assert len(trend_samples) == 1
    assert trend_samples[0].timestamp == snapshot.received_monotonic_s
    assert panel.shutdown()
    assert not worker.isRunning()
    assert panel._worker is None
    assert worker.delete_later_called


def _fault_snapshot(*, state=4, fault=2):
    words = _direct_words()
    words[97] = state
    words[98] = fault
    return _snapshot(words)


def _panel(qtbot, request, events, *, can_connect=lambda: True, snapshot=None):
    client = _FakeClient(events)
    service_box = []

    def service_factory(actual_client):
        service = _FakeService(actual_client, events, snapshot)
        service_box.append(service)
        return service

    panel = DirectPsocPanel(
        can_connect=can_connect,
        client_factory=lambda: client,
        service_factory=service_factory,
    )
    qtbot.addWidget(panel)
    def cleanup_panel():
        if not panel.shutdown() and panel._worker is not None:
            panel._worker.wait(2500)
    request.addfinalizer(cleanup_panel)
    return panel, client, service_box


def test_default_direct_client_uses_one_second_timeout_without_opening_socket():
    client = _default_client_factory()
    assert SOCKET_TIMEOUT_S == 1.0
    assert client.timeout_s == SOCKET_TIMEOUT_S
    assert not client.connected


def test_default_service_factory_selects_readiness_driven_service():
    service = _default_service_factory(SimpleNamespace())

    assert isinstance(service, DirectPsocAsyncService)


def test_unarmed_disarm_is_available_only_with_fresh_keepalive_capability(qtbot):
    words = _direct_words()
    words[81] = PLC_WATCHDOG_KEEPALIVE_CAPABILITY
    panel, worker = _offline_panel(qtbot, _snapshot(words))

    assert panel.disarm_button.isEnabled()
    panel.disarm_button.click()
    assert worker.actions[-1] == ("disarm", (), "arm-state")

    panel._on_action_finished(
        "arm-state", True, "disarmed · FC04 keepalive released"
    )
    assert not panel._armed
    assert "Controls disabled · FC04 keepalive released" in panel.command_status_label.text()

    stale = _snapshot(words)
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._last_snapshot = stale
    panel._update_safety_buttons()
    assert not panel.disarm_button.isEnabled()
    assert panel.shutdown()


def test_stop_all_button_is_disabled_while_stop_result_is_pending_or_unresolved(qtbot):
    panel, _worker = _offline_panel(qtbot, _snapshot())
    runner = panel._sequence_runner

    runner._state = "running"
    panel._update_safety_buttons()
    assert panel.stop_button.isEnabled()

    runner._state = "stopping"
    panel._update_safety_buttons()
    assert not panel.stop_button.isEnabled()
    assert "pending or unresolved" in panel.stop_button.toolTip()

    runner._state = "unresolved"
    panel._update_safety_buttons()
    assert not panel.stop_button.isEnabled()
    assert "unresolved" in panel.stop_button.toolTip()

    # Drive feedback refreshes the ordinary control widgets too. It must not
    # override the state-aware STOP gate while the command outcome is unknown.
    panel._on_drive_enable_state(0b001, 0b001)
    assert not panel.stop_button.isEnabled()

    runner._state = "idle"
    panel._update_safety_buttons()
    assert panel.stop_button.isEnabled()
    assert panel.shutdown()


def test_async_worker_uses_qt_socket_readiness_and_safe_disconnect(qtbot, monkeypatch):
    _QtSocketNotifierProbe.created.clear()
    monkeypatch.setattr(psoc_panel_ui, "QSocketNotifier", _QtSocketNotifierProbe)
    client = _ReadinessClient()
    service_box = []

    def service_factory(actual_client):
        service = _AsyncServiceProbe(actual_client)
        service_box.append(service)
        return service

    panel = DirectPsocPanel(
        client_factory=lambda: client,
        service_factory=service_factory,
    )
    qtbot.addWidget(panel)
    panel.connect_direct()
    worker = panel._worker
    recorder = _MainThreadActionRecorder()
    statuses = []
    worker.action_finished.connect(recorder.record)
    worker.status_changed.connect(statuses.append)
    ui_thread_id = threading.get_ident()

    qtbot.waitUntil(
        lambda: bool(service_box)
        or (panel._worker is None and not isValid(worker))
    )
    assert service_box, statuses
    assert isinstance(worker._event_loop, QObject)
    assert worker._event_loop.timer.timerType() == Qt.TimerType.PreciseTimer
    qtbot.waitUntil(lambda: client.ready_reads > 0)
    assert any(
        descriptor == 47 and thread_id != ui_thread_id
        for descriptor, _kind, thread_id in _QtSocketNotifierProbe.created
    )

    assert worker.queue_action("arm", token="arm-state")
    qtbot.waitUntil(lambda: any(action[0] == "arm" for action in service_box[0].actions))
    qtbot.waitUntil(lambda: any(action[0] == "arm-state" for action in recorder.actions))
    assert panel._armed
    assert any("FC04" in message for message in statuses)

    assert worker.queue_action("submit", "enable", token="accepted")
    assert worker.queue_action("submit", "reject", token="rejected")
    qtbot.waitUntil(lambda: any(action[0] == "accepted" for action in recorder.actions))
    qtbot.waitUntil(lambda: any(action[0] == "rejected" for action in recorder.actions))
    assert next(action for action in recorder.actions if action[0] == "accepted")[2] == "enable"
    assert next(action for action in recorder.actions if action[0] == "rejected")[2] == "service rejected action"
    assert "Action submit reject failed" in statuses[-1]
    assert "accepted" not in worker._action_by_token
    assert "rejected" not in worker._action_by_token

    service = service_box[0]
    assert service.advance_calls
    assert all(thread_id != ui_thread_id for thread_id, _ready in service.advance_calls)
    assert any(ready for _thread_id, ready in service.advance_calls)
    assert all(thread_id != ui_thread_id for _kind, thread_id in service.actions)
    assert recorder.actions[0][3] == ui_thread_id
    assert service.blocking_calls == []

    panel.disconnect()
    qtbot.waitUntil(
        lambda: panel._worker is None
        and panel._worker_relay is None
        and not isValid(worker)
    )
    assert [kind for kind, _thread in service.actions] == [
        "arm", "submit", "submit", "stop", "disarm"
    ]
    assert not client.connected
    assert not service.enabled
    assert not service.busy
    assert panel.shutdown()


def test_monitor_is_read_only_and_disconnect_closes_worker(qtbot, request):
    events = []
    panel, _client, services = _panel(qtbot, request, events)
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected)
    qtbot.waitUntil(lambda: any(event[0] == "poll" for event in events))
    assert panel.is_connected
    assert services

    panel.disconnect()
    assert panel.shutdown()
    assert not panel.is_connected
    assert any(event[0] == "close" for event in events)
    assert not any(event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"} for event in events)
    # All client and service methods are serialized off the GUI thread.
    gui_thread = threading.get_ident()
    assert all(event[-1] != gui_thread for event in events if len(event) > 1 and isinstance(event[-1], int))
    assert (HOST, PORT, UNIT_ID) == ("192.168.1.100", 502, 100)


def test_arm_and_confirmation_gate_all_manual_writes(qtbot, request, monkeypatch):
    events = []
    panel, _client, services = _panel(
        qtbot, request, events, snapshot=_do_ready_snapshot()
    )
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected)

    panel._submit("jog_plus")
    panel._write_do(1, 3)
    panel._write_ao()
    assert not any(event[0] in {"submit", "write_do", "write_ao"} for event in events)

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    panel.arm_button.click()
    qtbot.waitUntil(lambda: any(event[0] == "arm" for event in events))
    qtbot.waitUntil(lambda: panel._armed)
    assert services[0].enabled
    assert panel._armed
    assert panel.disarm_button.isEnabled()

    panel._write_do(1, 3)
    qtbot.waitUntil(lambda: any(event[0] == "write_do" for event in events))
    qtbot.waitUntil(lambda: not panel._action_waiting)
    panel.ao_channel_combo.setCurrentIndex(2)
    assert panel.ao_value_spin.minimum() == 4000
    assert panel.ao_value_spin.maximum() == 20000
    panel.ao_value_spin.setValue(6500)
    panel._write_ao()
    qtbot.waitUntil(lambda: any(event[0] == "write_ao" for event in events))
    qtbot.waitUntil(lambda: not panel._action_waiting)

    writes = [event for event in events if event[0] in {"write_do", "write_ao"}]
    assert ("write_do", 3, 1, writes[0][-1]) == writes[0]
    assert writes[1][0:3] == ("write_ao", 2, 6500)
    panel.disconnect()
    assert panel.shutdown()
    assert any(event[0] == "submit" and event[1] == "stop" for event in events)
    assert any(event[0] == "disarm" for event in events)


def test_do_channel_rows_route_independently_and_keep_readback_non_optimistic(qtbot):
    panel, worker = _offline_panel(qtbot, _do_ready_snapshot())
    panel._on_action_finished("arm-state", True, "armed")

    assert panel.digital_table.rowCount() == 4
    assert len(panel.do_on_buttons) == len(panel.do_off_buttons) == 4
    assert all(
        button.isEnabled()
        for buttons in zip(panel.do_on_buttons, panel.do_off_buttons)
        for button in buttons
    )

    original_mirrors = [panel.digital_table.item(channel, 4).text() for channel in range(4)]
    sequence = 0
    for channel in range(4):
        for value, buttons in ((1, panel.do_on_buttons), (0, panel.do_off_buttons)):
            sequence += 1
            buttons[channel].click()
            assert worker.actions[-1] == ("write_do", (channel, value), f"do:{channel}:{sequence}")
            assert panel.digital_table.item(channel, 4).text() == original_mirrors[channel]
            assert "Pending" in panel.command_status_label.text()
            panel._action_waiting = False
            panel._set_controls_enabled(True)

    queued = list(worker.actions)
    panel._refresh_frame_age()
    assert worker.actions == queued

    stale = _snapshot(_direct_words())
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    assert all(not button.isEnabled() for button in (*panel.do_on_buttons, *panel.do_off_buttons))
    panel.do_off_buttons[3].click()
    assert worker.actions == queued
    assert panel.shutdown()


def test_do_table_marks_reported_damaged_channels_and_correlates_write_result(qtbot):
    panel, worker = _offline_panel(
        qtbot,
        _do_ready_snapshot(),
        damaged_do_channels=(1,),
    )
    panel._on_action_finished("arm-state", True, "armed")

    assert panel.digital_table.columnCount() == 9
    assert panel.digital_table.rowCount() == 4
    assert panel.digital_table.item(0, 8).text() == "Damaged"
    assert not panel.digital_table.item(0, 8).icon().isNull()
    assert all(
        panel.digital_table.item(row, 8).text() == "—"
        for row in range(1, 4)
    )
    assert "local annotation" in panel.digital_table.item(0, 8).toolTip()

    original_mirror = panel.digital_table.item(3, 4).text()
    # Supply a new measured frame immediately before the command: constructing
    # and laying out this panel may exceed the production freshness budget.
    panel._on_snapshot(_do_ready_snapshot())
    panel.do_on_buttons[3].click()
    assert worker.actions[-1] == ("write_do", (3, 1), "do:3:1")
    assert panel.digital_table.item(3, 7).text() == "Pending"
    assert panel.digital_table.item(3, 4).text() == original_mirror

    panel._on_action_finished("do:3:1", True, "DO written")
    assert panel.digital_table.item(3, 7).text() == "Write acknowledged"
    assert panel.digital_table.item(3, 4).text() == original_mirror

    panel.set_language("th")
    assert panel.digital_table.item(0, 8).text() == "เสียหาย"
    assert not panel.digital_table.item(0, 8).icon().isNull()
    assert panel.digital_table.horizontalHeaderItem(8).text() == "สถานะฮาร์ดแวร์"
    panel.do_off_buttons[3].click()
    assert panel.digital_table.item(3, 7).text() == "กำลังส่งคำสั่ง"
    panel._on_action_finished("do:3:2", False, "timeout")
    assert "ผิดพลาด" in panel.digital_table.item(3, 7).text()
    assert panel.shutdown()


def test_damaged_do_channels_stay_disabled_and_direct_writes_do_not_mutate_io_state(qtbot):
    damaged_rows = (0,)
    panel, worker = _offline_panel(
        qtbot,
        _do_ready_snapshot(),
        damaged_do_channels=(1,),
    )
    assert panel.digital_table.rowCount() == 4
    assert panel.damaged_do_channels == frozenset({1})
    assert all(
        not button.isEnabled()
        for channel in damaged_rows
        for button in (panel.do_on_buttons[channel], panel.do_off_buttons[channel])
    )
    assert all(
        panel.digital_table.item(channel, 8).text() == "Damaged"
        and not panel.digital_table.item(channel, 8).icon().isNull()
        and "user's report" in panel.digital_table.item(channel, 8).toolTip()
        and "local annotation" in panel.digital_table.item(channel, 8).toolTip()
        for channel in damaged_rows
    )

    panel._on_action_finished("arm-state", True, "armed")
    panel._on_snapshot(_do_ready_snapshot())
    panel.set_language("th")
    panel._on_action_finished("unrelated-action", True, "complete")
    assert all(
        not button.isEnabled()
        for channel in damaged_rows
        for button in (panel.do_on_buttons[channel], panel.do_off_buttons[channel])
    )
    assert all(
        panel.digital_table.item(channel, 8).text() == "เสียหาย"
        and not panel.digital_table.item(channel, 8).icon().isNull()
        and "รายงานของผู้ใช้" in panel.digital_table.item(channel, 8).toolTip()
        and "หมายเหตุเฉพาะในหน้าจอ" in panel.digital_table.item(channel, 8).toolTip()
        for channel in damaged_rows
    )
    assert all(
        button.isEnabled()
        for channel in range(1, 4)
        for button in (panel.do_on_buttons[channel], panel.do_off_buttons[channel])
    )
    damaged_cells_before_rejected_writes = {
        channel: (
            panel.digital_table.item(channel, 4).text(),
            panel.digital_table.item(channel, 7).text(),
        )
        for channel in damaged_rows
    }
    do_image_before_rejected_writes = panel._last_snapshot.words[5]
    for channel in damaged_rows:
        panel._write_do(1, channel)
        assert f"DO{channel + 1}" in panel.command_status_label.text()
        panel._write_do(0, channel)
        assert f"DO{channel + 1}" in panel.command_status_label.text()
    assert worker.actions == []
    assert panel._pending_do_tokens == {}
    assert panel._do_request_sequence == 0
    assert {
        channel: (
            panel.digital_table.item(channel, 4).text(),
            panel.digital_table.item(channel, 7).text(),
        )
        for channel in damaged_rows
    } == damaged_cells_before_rejected_writes
    assert panel._last_snapshot.words[5] == do_image_before_rejected_writes
    panel.set_language("en")
    assert all(
        not button.isEnabled()
        for channel in damaged_rows
        for button in (panel.do_on_buttons[channel], panel.do_off_buttons[channel])
    )
    assert panel.shutdown()


def test_stop_cancels_pending_do_and_late_callback_cannot_complete_new_write(qtbot):
    panel, _unused_worker = _offline_panel(qtbot, _do_ready_snapshot())
    worker = _DirectPsocWorker(lambda: None, lambda _client: None, panel)
    worker.isRunning = lambda: True
    worker.action_finished.connect(panel._on_action_finished)
    panel._worker = worker
    panel._on_action_finished("arm-state", True, "armed")

    panel.do_on_buttons[3].click()
    old_token = worker._actions[-1][2]
    in_flight = worker._take_action()
    assert in_flight == ("write_do", (3, 1), old_token)
    assert panel.digital_table.item(3, 7).text() == "Pending"

    panel._send_stop()
    assert worker._actions[0] == ("stop", (), "stop")
    assert panel.digital_table.item(3, 7).text() == "Pending"
    assert panel._action_waiting is True
    assert not panel.do_on_buttons[3].isEnabled()

    # STOP cannot cancel a write already dequeued; preserve its actual result.
    panel._on_action_finished(old_token, True, "DO written")
    assert panel.digital_table.item(3, 7).text() == "Write acknowledged"
    assert panel._action_waiting is True

    assert worker._take_action() == ("stop", (), "stop")
    panel._on_action_finished("stop", True, "STOP accepted")
    assert panel._action_waiting is False
    panel.do_on_buttons[3].click()
    new_token = worker._actions[-1][2]
    assert new_token != old_token
    assert panel.digital_table.item(3, 7).text() == "Pending"

    panel._on_action_finished(old_token, True, "late old acknowledgement")
    assert panel.digital_table.item(3, 7).text() == "Pending"
    assert panel._action_waiting is True

    # This second write is still queued, so STOP can truthfully cancel it.
    panel._send_stop()
    assert panel.digital_table.item(3, 7).text() == "Canceled by STOP"
    panel._on_action_finished(new_token, True, "late canceled acknowledgement")
    assert panel.digital_table.item(3, 7).text() == "Canceled by STOP"
    assert panel._action_waiting is True
    assert worker._take_action() == ("stop", (), "stop")
    panel._on_action_finished("stop", True, "STOP accepted")
    assert panel._action_waiting is False
    worker.isRunning = lambda: False
    assert panel.shutdown()


def test_disconnect_resolves_queued_do_as_canceled_and_in_flight_as_unknown(qtbot):
    panel, _unused_worker = _offline_panel(qtbot, _do_ready_snapshot())
    worker = _DirectPsocWorker(lambda: None, lambda _client: None, panel)
    worker.isRunning = lambda: True
    worker.action_finished.connect(panel._on_action_finished)
    panel._worker = worker
    panel._on_action_finished("arm-state", True, "armed")

    panel.do_on_buttons[3].click()
    panel.disconnect()
    assert panel.digital_table.item(3, 7).text() == "Canceled by disconnect"
    assert len(worker._actions) == 0
    panel._on_worker_connection(False)
    assert panel.digital_table.item(3, 7).text() == "Canceled by disconnect"
    assert panel._worker is worker
    assert panel.is_connected
    panel.connect_direct()
    assert panel._worker is worker
    assert panel.digital_table.item(3, 7).text() == "Canceled by disconnect"
    worker.isRunning = lambda: False
    panel._reap_finished_worker()
    assert panel._worker is None
    assert not panel.is_connected
    assert panel.digital_table.item(3, 7).text() == "Canceled by disconnect"
    assert panel.shutdown()

    # An action already dequeued when disconnect starts has an unknown outcome
    # if no response arrives before the worker closes.
    panel2, _unused_worker2 = _offline_panel(qtbot, _do_ready_snapshot())
    worker2 = _DirectPsocWorker(lambda: None, lambda _client: None, panel2)
    worker2.isRunning = lambda: True
    worker2.action_finished.connect(panel2._on_action_finished)
    panel2._worker = worker2
    panel2._on_action_finished("arm-state", True, "armed")
    panel2.do_on_buttons[3].click()
    in_flight = worker2._take_action()
    assert in_flight[0] == "write_do"
    panel2.set_language("th")
    panel2.disconnect()
    assert panel2.digital_table.item(3, 7).text() == "Pending"
    panel2._on_worker_connection(False)
    assert panel2.digital_table.item(3, 7).text() == "Pending"
    assert panel2._worker is worker2
    assert panel2.is_connected
    panel2.connect_direct()
    assert panel2._worker is worker2
    assert panel2.digital_table.item(3, 7).text() == "Pending"
    assert not worker2._actions
    worker2.isRunning = lambda: False
    panel2._reap_finished_worker()
    assert panel2.digital_table.item(3, 7).text() == "ไม่ทราบผล · หลุดการเชื่อมต่อ"
    assert panel2._worker is None
    assert not panel2.is_connected
    panel2._on_action_finished(in_flight[2], True, "late DO acknowledgement")
    assert panel2.digital_table.item(3, 7).text() == "ไม่ทราบผล · หลุดการเชื่อมต่อ"
    assert panel2.shutdown()


@pytest.mark.parametrize(
    ("language", "expected_tabs"),
    [
        ("en", ("Digital I/O", "Analog I/O", "Drives", "Diagnostics", "Trends", "Home Speed")),
        ("th", ("ดิจิทัล I/O", "อนาล็อก I/O", "ไดรฟ์", "วินิจฉัย", "กราฟแนวโน้ม", "ความเร็ว Home")),
    ],
)
def test_task_tabs_and_safety_status_fit_a_1280_by_800_panel(qtbot, language, expected_tabs):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.resize(1280, 800)
    panel.set_language(language)
    panel.show()
    qtbot.wait(20)

    assert tuple(panel.tabs.tabText(index) for index in range(panel.tabs.count())) == expected_tabs
    assert panel.tabs.height() >= 450
    assert panel.di_status_table.rowCount() == 16
    assert panel.di_status_table.rowHeight(15) > 0
    assert panel.digital_table.rowCount() == 4
    assert panel.digital_table.rowHeight(3) > 0
    scroll_areas = panel.findChildren(QScrollArea)
    assert len(scroll_areas) == 2
    assert panel.drives_scroll_area in scroll_areas
    assert panel.axis_trends_page.scroll in scroll_areas
    assert panel.drives_scroll_area.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert panel.axis_trends_page.scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert not hasattr(panel, "controls_scroll")

    for widget in (
        panel.connect_button,
        panel.disconnect_button,
        panel.arm_button,
        panel.disarm_button,
        panel.reset_fault_button,
        panel.stop_button,
        panel.motion_readout_label,
        panel.arm_status_label,
        panel.drive_state_label,
        panel.command_status_label,
    ):
        assert widget.isVisible()
        origin = widget.mapTo(panel, QPoint(0, 0))
        assert panel.rect().contains(origin)
        assert origin.y() + widget.height() <= panel.height()
    assert panel.tabs.geometry().top() > panel.controls_group.geometry().top()
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("language", "expected_prompt"),
    [
        ("en", "CODESYS and all other command producers are stopped"),
        ("th", "หยุด CODESYS และแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว"),
    ],
)
def test_arm_is_push_button_and_confirmation_cancel_or_accept_queues_offline(
    qtbot, monkeypatch, language, expected_prompt
):
    panel, worker = _offline_panel(qtbot, _snapshot())
    panel.set_language(language)
    answers = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    prompts = []

    def question(_parent, title, body, _buttons, _default):
        prompts.append((title, body))
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", question)

    trend_selectors = panel.axis_trends_page.axis_checks
    checkboxes = panel.findChildren(QCheckBox)
    assert len(trend_selectors) == 3
    assert all(selector in checkboxes for selector in trend_selectors)
    assert [selector.accessibleName() for selector in trend_selectors] == [
        "J1", "J2", "J3",
    ]
    assert isinstance(panel.arm_button, QPushButton)
    assert not panel.arm_button.isCheckable()
    assert panel.arm_button.isEnabled()
    assert not panel.disarm_button.isEnabled()
    panel.arm_button.click()
    assert worker.actions == []

    panel.arm_button.click()
    assert worker.actions == [("arm", (), "arm-state")]
    assert expected_prompt in prompts[0][1]
    assert prompts[0] == prompts[1]
    # This panel uses a queue double and never constructs or connects a client.
    panel._on_action_finished("arm-state", True, "armed")
    assert panel._armed
    assert panel.disarm_button.isEnabled()
    assert not panel.arm_button.isEnabled()
    assert panel.shutdown()


def test_arm_push_button_reflects_existing_motion_and_ao_safety_gates(qtbot):
    panel, _worker = _offline_panel(qtbot, _snapshot())
    assert panel.arm_button.isEnabled()

    stale = _snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    assert not panel.arm_button.isEnabled()

    unsupported = _snapshot()
    unsupported.words = tuple((5 if offset == 80 else word) for offset, word in enumerate(unsupported.words))
    unsupported.map_supported = False
    panel._on_snapshot(unsupported)
    assert not panel.arm_button.isEnabled()

    faulted = _fault_snapshot(state=4, fault=2)
    panel._on_snapshot(faulted)
    assert not panel.arm_button.isEnabled()

    busy_words = _direct_words()
    busy_words[97] = 2  # MOTION_EXECUTING
    panel._on_snapshot(_snapshot(busy_words))
    assert not panel.arm_button.isEnabled()

    no_fresh_ao = _snapshot(ao_commands_fresh=False)
    panel._on_snapshot(no_fresh_ao)
    assert not panel.arm_button.isEnabled()
    assert "fresh FC03 read" in panel.arm_status_label.text()
    assert panel.shutdown()


def test_reset_fault_button_is_visible_and_requires_fresh_active_fault(qtbot):
    panel, _worker = _offline_panel(qtbot)
    assert not panel.reset_fault_button.isHidden()
    assert not panel.reset_fault_button.isEnabled()

    panel._on_snapshot(_fault_snapshot(state=3, fault=0))  # DONE, no fault
    assert not panel.reset_fault_button.isEnabled()
    panel._on_snapshot(_fault_snapshot(state=4, fault=0))  # FAULT state alone is insufficient
    assert not panel.reset_fault_button.isEnabled()
    panel._on_snapshot(_fault_snapshot(state=4, fault=0xFFFF))  # unknown is not evidence
    assert not panel.reset_fault_button.isEnabled()

    active_fault = _fault_snapshot(state=4, fault=2)
    panel._on_snapshot(active_fault)
    assert panel.reset_fault_button.isEnabled()

    unsupported = _fault_snapshot(state=4, fault=2)
    unsupported.words = tuple((5 if offset == 80 else word) for offset, word in enumerate(unsupported.words))
    unsupported.map_supported = False
    panel._on_snapshot(unsupported)
    assert not panel.reset_fault_button.isEnabled()

    words = active_fault.words
    received = {offset: time.monotonic() for offset in range(len(words))}
    fresh_phased = _PerBlockSnapshot(words, received_by_offset=received)
    panel._on_snapshot(fresh_phased)
    assert panel.reset_fault_button.isEnabled()
    for offset in (80, 97, 98):
        phased_times = dict(received)
        phased_times[offset] = time.monotonic() - 0.75
        panel._on_snapshot(_PerBlockSnapshot(words, received_by_offset=phased_times))
        assert not panel.reset_fault_button.isEnabled()

    stale_fault = _fault_snapshot(state=4, fault=2)
    stale_fault.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale_fault)
    assert not panel.reset_fault_button.isEnabled()

    panel._connected = False
    panel._on_snapshot(active_fault)
    assert not panel.reset_fault_button.isEnabled()
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("language", "required_phrases"),
    [
        (
            "en",
            (
                "CODESYS and all other command producers are stopped",
                "only the PSoC motion-fault latch",
                "does not itself move the robot",
                "clear an MKS drive alarm",
                "A later MOVE_J may re-enable the selected axis (F3=1) before moving",
            ),
        ),
        (
            "th",
            (
                "หยุด CODESYS และแหล่งส่งคำสั่งอื่นทั้งหมดแล้ว",
                "เฉพาะ motion-fault latch ของ PSoC",
                "ไม่สั่งให้หุ่นยนต์เคลื่อนที่เอง",
                "ไม่ล้าง alarm ของไดรฟ์ MKS",
                "MOVE_J ครั้งถัดไปอาจ enable แกนที่เลือกอีกครั้ง (F3=1) ก่อนเริ่มเคลื่อนที่",
            ),
        ),
    ],
)
def test_reset_fault_confirmation_cancel_and_accept_queue_only_reset_action(
    qtbot, monkeypatch, language, required_phrases
):
    panel, worker = _offline_panel(qtbot, _fault_snapshot())
    panel.set_language(language)
    answers = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    prompts = []

    def question(_parent, title, body, _buttons, _default):
        prompts.append((title, body))
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", question)

    assert panel.reset_fault_button.isEnabled()
    panel.reset_fault_button.click()
    assert worker.actions == []
    panel.reset_fault_button.click()
    assert worker.actions == [("reset_fault", (), "reset_fault")]
    assert all(phrase in prompts[0][1] for phrase in required_phrases)
    assert prompts[0] == prompts[1]
    assert not panel.reset_fault_button.isEnabled()
    assert panel.shutdown()


def test_reset_fault_ack_waits_for_done_in_sync_and_async_ui_paths(qtbot):
    events = []
    service = _FakeService(None, events)
    worker = _DirectPsocWorker(lambda: None, lambda _client: service)

    result = worker._handle_action(service, ("reset_fault", (), ""))

    assert [event[0] for event in events] == ["reset_fault"]
    assert result == (
        "",
        True,
        "Reset fault command accepted; waiting for matching DONE",
        "reset_fault",
    )
    async_message = psoc_panel_ui._DirectPsocEventLoop._action_message(
        ("reset_fault", (), ""), True, "FC16 echo received"
    )
    assert async_message == "Reset fault command accepted; waiting for matching DONE"

    panel, _panel_worker = _offline_panel(qtbot)
    panel._on_action_finished("reset_fault", True, async_message)
    assert panel.command_status_label.text().endswith(async_message)
    assert panel.shutdown()


def test_worker_stop_queue_keeps_priority_and_discards_queued_actions():
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    worker.isRunning = lambda: True

    assert worker.queue_action("arm", token="arm-state")
    assert worker.queue_action("write_do", 0, 1)
    assert worker.queue_action("stop", token="stop")

    assert worker._take_action() == ("stop", (), "stop")
    assert worker._take_action() is None


@pytest.mark.parametrize(
    ("scheduled_deadline", "actual_wake", "expected_ms"),
    [(10.0, 10.0125, 12.5), (10.0, 9.9, 0.0)],
)
def test_worker_poll_deadline_lateness_is_nonnegative_milliseconds(
    scheduled_deadline, actual_wake, expected_ms
):
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)

    assert worker._scheduled_poll_lateness_ms(scheduled_deadline, actual_wake) == pytest.approx(
        expected_ms
    )


def test_connection_gate_and_unknown_ages_stay_unavailable(qtbot, request):
    events = []
    panel, _client, _services = _panel(qtbot, request, events, can_connect=lambda: False)
    panel.connect_direct()
    assert not panel.is_connected
    assert "blocked" in panel.connection_label.text().lower()
    assert events == []

    words = [0] * 125
    words[80] = 7
    for index in (64, 68, 71, 72, 73, 74, 75, 91, 92, 93, 106, 107, 108, 120):
        words[index] = 0xFFFF
    for index in (83, 84, 85, 86, 87, 88, 89, 90):
        words[index] = 0xFFFF
    panel.set_language("en")
    panel._connected = True
    panel._render_snapshot(_snapshot(words))

    assert panel.analog_table.item(0, 2).text() == "—"
    assert panel.analog_table.item(0, 3).text() == "Unknown"
    assert panel.di_status_table.item(0, 0).text() == "DI1"
    assert panel.di_status_table.item(0, 1).text() == "—"
    assert panel.di_status_table.item(0, 2).text() == "Unavailable"
    assert panel.di_status_table.item(0, 3).text() == "—"
    assert panel.axis_table.item(0, 1).text() == "—"


def test_unread_per_block_words_do_not_render_cached_numeric_values(qtbot, request):
    events = []
    snapshot = _PerBlockSnapshot(_direct_words())
    panel, _client, _services = _panel(qtbot, request, events, snapshot=snapshot)
    panel._connected = True

    panel._render_snapshot(snapshot)

    assert panel.di_status_table.item(0, 0).text() == "DI1"
    assert panel.di_status_table.item(0, 1).text() == "—"  # DI
    assert panel.di_status_table.item(0, 2).text() == "Unavailable"
    assert panel.di_status_table.item(0, 3).text() == "—"  # source age
    assert panel.digital_table.item(0, 4).text() == "—"  # DO mirror
    assert panel.analog_table.item(0, 1).text() == "—"  # AI raw
    assert panel.analog_table.item(0, 2).text() == "—"  # AI engineering
    assert panel.analog_table.item(0, 5).text() == "—"  # AO command image
    assert panel.analog_table.item(0, 6).text() == "—"  # AO applied image
    assert all(panel.ina_table.item(0, column).text() == "—" for column in (1, 2, 3, 6))
    assert "IR97=0" not in panel.motion_readout_label.text()
    assert "requests 25" not in panel.rtu_readout_label.text()
    assert not any(event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"} for event in events)


def test_per_block_values_and_ages_require_fresh_data_quality_and_age(qtbot, request, monkeypatch):
    events = []
    words = _direct_words()
    now = time.monotonic()
    receive_times = {offset: now for offset in range(len(words))}
    # Age words arrive in separate blocks; each displayed age must advance
    # from that age word's own receive time, not the latest FC04 frame time.
    receive_times[90] = now - 0.20
    receive_times[83] = now - 0.05
    receive_times[87] = now - 0.10
    snapshot = _PerBlockSnapshot(
        words,
        received_by_offset=receive_times,
        ao_received_monotonic_s=now - 0.05,
    )
    panel, _client, _services = _panel(qtbot, request, events, snapshot=snapshot)
    panel._connected = True
    # Test sample ages rather than time spent constructing/rendering Qt widgets.
    monkeypatch.setattr(psoc_panel_ui, "time", SimpleNamespace(monotonic=lambda: now))

    panel._render_snapshot(snapshot)
    assert panel.di_status_table.item(0, 0).text() == "DI1"
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Fresh"
    assert panel.digital_table.item(0, 4).text() == "ON"
    assert panel.analog_table.item(0, 1).text() == "101"
    assert panel.analog_table.item(0, 2).text() == "1200 mV"
    assert panel.analog_table.item(0, 5).text() == "1000 mV"
    assert panel.analog_table.item(0, 6).text() == "1500 mV"
    assert panel.ina_table.item(0, 1).text() == "123456"
    assert panel.ina_table.item(0, 2).text() == "24000"
    assert panel.ina_table.item(0, 3).text() == "321"
    assert "IR97=0 (Idle)" in panel.motion_readout_label.text()
    assert "requests 25" in panel.rtu_readout_label.text()
    age_ms = int(panel.di_status_table.item(0, 3).text().removesuffix(" ms"))
    assert 280 < age_ms < 400
    age_ms = int(panel.analog_table.item(0, 4).text().removesuffix(" ms"))
    assert 130 < age_ms < 250
    age_ms = int(panel.ina_table.item(0, 6).text().removesuffix(" ms"))
    assert 180 < age_ms < 300

    # A recent aggregate frame cannot make one unread/old member fresh. Check
    # each independently consumed DI/DO, AI data/quality/age, INA data/quality,
    # and AO applied-image word while the remaining blocks stay fresh.
    consumers = (
        (4, "di"), (71, "di"), (90, "di"), (5, "do"),
        (0, "ai"), (16, "ai"), (17, "ai"), (64, "ai"), (83, "ai"),
        (32, "ina"), (33, "ina"), (38, "ina"), (41, "ina"), (42, "ina"), (68, "ina"), (87, "ina"),
        (48, "ao_applied"), (49, "ao_applied"), (72, "ao_applied"),
        (97, "motion"), (98, "motion"), (114, "rtu"),
    )
    for offset, consumer in consumers:
        phased_times = dict(receive_times)
        phased_times[offset] = now - 0.75
        phased_snapshot = _PerBlockSnapshot(
            words,
            received_by_offset=phased_times,
            ao_received_monotonic_s=now - 0.05,
        )
        panel._render_snapshot(phased_snapshot)
        if consumer == "di":
            assert panel.di_status_table.item(0, 1).text() == "ON"
            assert panel.di_status_table.item(0, 2).text() == "Stale"
            assert panel.digital_table.item(0, 4).text() == "ON"
        elif consumer == "do":
            assert panel.di_status_table.item(0, 1).text() == "ON"
            assert panel.di_status_table.item(0, 2).text() == "Fresh"
            assert panel.digital_table.item(0, 4).text() == "ON (cached · stale)"
        elif consumer == "ai":
            assert panel.analog_table.item(0, 1).text() == "101 (cached · stale)"
            assert panel.analog_table.item(0, 2).text() == "1200 mV (cached · stale)"
        elif consumer == "ina":
            assert [panel.ina_table.item(0, column).text() for column in (1, 2, 3)] == [
                "123456 (cached · stale)", "24000 (cached · stale)", "321 (cached · stale)",
            ]
        elif consumer == "ao_applied":
            assert panel.analog_table.item(0, 5).text() == "1000 mV"
            assert panel.analog_table.item(0, 6).text() == "1500 mV (cached · stale)"
        elif consumer == "motion":
            assert "IR97=0 (Idle)" in panel.motion_readout_label.text()
            assert "cached · stale" in panel.motion_readout_label.text()
        else:
            assert "requests 25" in panel.rtu_readout_label.text()
            assert "stale" in panel.rtu_readout_label.text()

    # FC03 AO command freshness is independent from its recent FC04 applied image.
    old_commands = _PerBlockSnapshot(
        words,
        received_by_offset=receive_times,
        ao_received_monotonic_s=now - 0.75,
    )
    panel._render_snapshot(old_commands)
    assert panel.analog_table.item(0, 5).text() == "1000 mV (cached · stale)"
    assert panel.analog_table.item(0, 6).text() == "1500 mV"
    assert not any(event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"} for event in events)


def test_single_receive_timestamp_snapshot_keeps_legacy_freshness_fallback(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _snapshot(_direct_words())

    panel._render_snapshot(snapshot)
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Fresh"
    assert panel.digital_table.item(0, 4).text() == "ON"
    assert panel.analog_table.item(0, 1).text() == "101"
    assert panel.analog_table.item(0, 2).text() == "1200 mV"
    assert panel.analog_table.item(0, 5).text() == "1000 mV"
    assert panel.ina_table.item(0, 1).text() == "123456"

    snapshot.received_monotonic_s = time.monotonic() - 0.75
    panel._render_snapshot(snapshot)
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert panel.digital_table.item(0, 4).text() == "ON (cached · stale)"
    assert panel.analog_table.item(0, 1).text() == "101 (cached · stale)"
    assert panel.analog_table.item(0, 2).text() == "1200 mV (cached · stale)"
    assert panel.analog_table.item(0, 5).text() == "1000 mV (cached · stale)"
    assert panel.ina_table.item(0, 1).text() == "123456 (cached · stale)"
    assert "stale" in panel.motion_readout_label.text().lower()
    assert "stale" in panel.rtu_readout_label.text().lower()
    assert panel.shutdown()


def test_last_known_values_remain_marked_stale_after_age_and_disconnect(qtbot):
    snapshot = _snapshot(_direct_words())
    panel, worker = _offline_panel(qtbot, snapshot)

    assert panel.arm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Fresh"
    assert panel.analog_table.item(0, 1).text() == "101"
    assert panel.motion_readout_label.text().startswith("PSoC motion · state IR97=0 (Idle)")

    # Let the real receive timestamp age past the configured freshness window.
    qtbot.wait(750)
    panel._refresh_frame_age()

    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert panel.analog_table.item(0, 1).text() == "101 (cached · stale)"
    assert "IR97=0 (Idle)" in panel.motion_readout_label.text()
    assert "cached · stale" in panel.motion_readout_label.text()
    assert not panel.arm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()

    faulted = _fault_snapshot(state=4, fault=2)
    panel._on_snapshot(faulted)
    assert panel.reset_fault_button.isEnabled()
    assert not panel.arm_button.isEnabled()

    # A worker disconnect retains the last sampled cells, marks them stale,
    # and closes both command gates without queuing anything.
    panel._on_drive_state(True, True, "executing")
    assert "Watchdog enabled · Busy" in panel.drive_state_label.text()
    panel._on_worker_connection(False)
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    assert panel.analog_table.item(0, 1).text() == "101 (cached · stale)"
    assert "IR97=4 (Fault)" in panel.motion_readout_label.text()
    assert "cached · stale" in panel.motion_readout_label.text()
    assert "Monitor only · Idle" in panel.drive_state_label.text()
    assert not panel.arm_button.isEnabled()
    assert not panel.reset_fault_button.isEnabled()
    assert worker.actions == []
    assert panel.shutdown()


def test_armed_manual_controls_close_when_snapshot_expires_and_reopen_on_fresh_sample(qtbot):
    do_ready_words = list(_axis_ready_snapshot().words)
    do_ready_words[81] |= 0x0080
    panel, worker = _offline_panel(qtbot, _snapshot(do_ready_words))
    panel._on_action_finished("arm-state", True, "armed")
    panel._on_drive_enable_state(0b001, 0b001)

    assert panel._armed
    assert panel.jog_plus_button.isEnabled()
    assert panel.do_on_buttons[0].isEnabled()
    assert panel.do_on_buttons[3].isEnabled()
    assert panel.write_ao_button.isEnabled()

    # Armed polling can reuse the AO mirror between explicit FC03 reads;
    # the service's manual-command gate only requires fresh map/motion data.
    now = time.monotonic()
    words = panel._last_snapshot.words
    cached_ao = _PerBlockSnapshot(
        words,
        received_by_offset={offset: now for offset in range(len(words))},
        ao_received_monotonic_s=now - 1.0,
        ao_commands_fresh=False,
    )
    panel._on_snapshot(cached_ao)
    assert panel.enable_button.isEnabled()
    assert panel.jog_plus_button.isEnabled()
    assert panel.do_on_buttons[0].isEnabled()
    assert panel.do_on_buttons[3].isEnabled()
    assert panel.write_ao_button.isEnabled()

    # Armed service polling can let the last FC03 timestamp expire entirely;
    # commands remain allowed by the service when its required FC04 image is fresh.
    words = panel._last_snapshot.words
    now = time.monotonic()
    received = {offset: now for offset in range(len(words))}
    expired_ao = _PerBlockSnapshot(
        words,
        received_by_offset=received,
        ao_received_monotonic_s=now - 1.0,
        ao_commands_fresh=False,
    )
    panel._on_snapshot(expired_ao)
    assert not expired_ao.ao_commands_fresh_at(time.monotonic())
    assert panel.enable_button.isEnabled()
    assert panel.jog_plus_button.isEnabled()
    assert panel.do_on_buttons[0].isEnabled()
    assert panel.do_on_buttons[3].isEnabled()
    assert panel.write_ao_button.isEnabled()

    stale = _snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    assert "cached · stale" in panel.motion_readout_label.text()
    assert panel.stop_button.isEnabled()
    assert not panel.enable_button.isEnabled()
    assert not panel.jog_plus_button.isEnabled()
    assert not panel.do_on_buttons[0].isEnabled()
    assert not panel.do_on_buttons[3].isEnabled()
    assert not panel.write_ao_button.isEnabled()
    panel.jog_plus_button.click()
    panel.do_on_buttons[3].click()
    panel.write_ao_button.click()
    assert worker.actions == []

    panel._on_snapshot(_do_ready_snapshot(_axis_ready_snapshot().words))
    assert panel.jog_plus_button.isEnabled()
    assert panel.do_on_buttons[0].isEnabled()
    assert panel.do_on_buttons[3].isEnabled()
    assert panel.write_ao_button.isEnabled()
    assert panel.shutdown()


def test_armed_full_frames_refresh_ina_and_home_ignore_stale_fc03(qtbot, monkeypatch):
    def full_snapshot(
        current_ma_x1000,
        *,
        received_at,
        ao_received_at,
        ao_commands_fresh=True,
        stale_offsets=(),
        unknown_position_age=False,
    ):
        words = list(_axis_ready_snapshot().words)
        words[32:34] = [current_ma_x1000 >> 16, current_ma_x1000 & 0xFFFF]
        words[38] = 24_000 + current_ma_x1000 // 100
        power_uw = current_ma_x1000 * 2
        words[41:43] = [power_uw >> 16, power_uw & 0xFFFF]
        if unknown_position_age:
            words[120] = 0xFFFF
        received_by_offset = {offset: received_at for offset in range(len(words))}
        for offset in stale_offsets:
            received_by_offset[offset] = received_at - 1.0
        return _PerBlockSnapshot(
            words,
            received_by_offset=received_by_offset,
            ao_received_monotonic_s=ao_received_at,
            ao_commands_fresh=ao_commands_fresh,
        )

    first_received_at = time.monotonic()
    first = full_snapshot(
        123_456,
        received_at=first_received_at,
        ao_received_at=first_received_at,
    )
    panel, worker = _offline_panel(qtbot, first)
    panel._on_action_finished("arm-state", True, "armed")
    panel.home_target_spin.setValue(321)
    panel.home_speed_spin.setValue(45)
    panel.acceleration_spin.setValue(22)
    assert panel.ina_table.item(0, 1).text() == "123456"

    # The initial unarmed image has expired; cached source values cannot authorize Home.
    qtbot.wait(750)
    panel._refresh_frame_age()
    assert panel.ina_table.item(0, 1).text() == "123456 (cached · stale)"
    assert not panel.read_home_config_button.isEnabled()
    panel.read_home_config_button.click()
    assert worker.actions == []

    refreshed_at = time.monotonic()
    refreshed = full_snapshot(
        234_567,
        received_at=refreshed_at,
        ao_received_at=first_received_at,
        ao_commands_fresh=False,
    )
    panel._on_snapshot(refreshed)
    assert set(refreshed.input_word_received_monotonic_s.values()) == {refreshed_at}
    assert refreshed.input_word_received_monotonic_s[0] > first.input_word_received_monotonic_s[0]
    assert [panel.ina_table.item(0, column).text() for column in (1, 2, 3)] == [
        "234567", "26345", "469134",
    ]
    assert "stale" not in panel.ina_table.item(0, 4).text().lower()
    assert panel.analog_table.item(0, 5).text() == "1000 mV (cached · stale)"
    assert panel.read_home_config_button.isEnabled()
    assert not refreshed.ao_commands_fresh_at(time.monotonic())
    assert panel._axis_manual_data_fresh(0)

    panel.read_home_config_button.click()
    assert worker.actions == [
        ("submit", ("read_home_config", 0, 0, 45, 22), "submit")
    ]
    assert panel._home_config_pending_axis == 0
    panel._on_action_finished("submit", True, "waiting for matching DONE")
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 42, worker._client_session))
    assert panel.home_config_status_label.text() == "Home config J1: valid"
    assert "DONE sequence 42" in panel.home_config_status_label.toolTip()
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    panel._on_teach_hold_required_changed(True)
    panel.home_offset_button.click()

    hold_action = worker.actions[-1]
    assert hold_action[:2] == ("teach_drive_state", (True, 0x0007))
    assert hold_action[2].startswith("home-auto-hold:")
    assert panel._home_offset_flow["stage"] == "waiting_hold"
    assert panel._home_offset_flow["resume_stage"] == "confirming"
    panel._on_action_finished(
        hold_action[2], True,
        "Enable command accepted; awaiting correlated DONE",
    )
    assert panel._home_offset_flow["hold_ack"]
    assert panel._home_offset_flow["stage"] == "waiting_hold"
    assert worker.actions[-1] == hold_action

    panel._on_drive_state(
        True, True, "executing", service_session=worker._client_session,
    )
    assert worker.actions[-1] == hold_action
    panel._on_drive_state(
        True, False, "done", service_session=worker._client_session,
    )
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)
    assert worker.actions[-1] == hold_action
    panel._check_home_auto_hold_safety()

    home_action = worker.actions[-1]
    assert home_action[:2] == (
        "submit", ("home_offset", 0, 321, 45, 22, 60_000)
    )
    assert home_action[2].startswith("home-offset:")
    panel._on_action_finished(home_action[2], True, "waiting for matching DONE")

    # A new aggregate frame cannot make an individually stale INA word or
    # unknown position age valid, and the last INA value remains labeled cached.
    source_stale_at = time.monotonic()
    source_stale = full_snapshot(
        345_678,
        received_at=source_stale_at,
        ao_received_at=first_received_at,
        ao_commands_fresh=False,
        stale_offsets=(32,),
        unknown_position_age=True,
    )
    panel._on_snapshot(source_stale)
    assert panel.ina_table.item(0, 1).text() == "234567 (cached · stale)"
    assert not panel._axis_manual_data_fresh(0)
    actions_before_blocked_home = list(worker.actions)
    panel.read_home_config_button.click()
    panel.home_offset_button.click()
    assert worker.actions == actions_before_blocked_home

    # FC04 refreshes do not renew the cached FC03 AO command receipt time.
    qtbot.wait(550)
    cached_ao_at = time.monotonic()
    cached_ao = full_snapshot(
        456_789,
        received_at=cached_ao_at,
        ao_received_at=source_stale_at,
        ao_commands_fresh=False,
    )
    panel._on_snapshot(cached_ao)
    assert set(cached_ao.input_word_received_monotonic_s.values()) == {cached_ao_at}
    assert panel.ina_table.item(0, 1).text() == "456789"
    assert panel.analog_table.item(0, 5).text() == "1000 mV (cached · stale)"
    assert not cached_ao.ao_commands_fresh_at(time.monotonic())
    assert panel._axis_manual_data_fresh(0)
    actions_before_cached_ao_home = list(worker.actions)
    panel.home_offset_button.click()
    home_action = worker.actions[-1]
    assert worker.actions[:-1] == actions_before_cached_ao_home
    assert home_action[:2] == (
        "submit", ("home_offset", 0, 321, 45, 22, 60_000)
    )
    assert home_action[2].startswith("home-offset:")
    assert panel.shutdown()


def test_armed_controls_require_the_full_service_motion_freshness_block(qtbot):
    words = _axis_ready_snapshot().words
    now = time.monotonic()
    received = {offset: now for offset in range(len(words))}
    snapshot = _PerBlockSnapshot(
        words,
        received_by_offset=received,
        ao_received_monotonic_s=now,
    )
    panel, _worker = _offline_panel(qtbot, snapshot)
    panel._on_action_finished("arm-state", True, "armed")
    assert not panel.jog_plus_button.isEnabled()
    panel._on_drive_enable_state(0b001, 0b001)
    assert panel.jog_plus_button.isEnabled()

    # IR120 belongs to the service's required 25-word motion/feedback image.
    snapshot.input_word_received_monotonic_s[120] = time.monotonic() - 1.0
    panel._refresh_frame_age()
    assert not panel.jog_plus_button.isEnabled()
    assert panel.stop_button.isEnabled()

    snapshot.input_word_received_monotonic_s[120] = time.monotonic()
    panel._on_snapshot(snapshot)
    assert panel.jog_plus_button.isEnabled()
    panel._on_drive_enable_state(0, 0)
    assert not panel.jog_plus_button.isEnabled()
    assert panel.shutdown()


def test_jog_closes_when_enable_confirmation_is_lost_after_error_or_disarm(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b001, 0b001)
    assert panel.jog_plus_button.isEnabled()

    # A failed/uncertain enable reply invalidates the command-confirmed bit.
    panel._on_action_finished("enable-axis", False, "timeout")
    panel._on_drive_enable_state(0, 0)
    assert not panel.jog_plus_button.isEnabled()
    panel.jog_plus_button.click()
    assert not any(action[0] == "submit" and action[1][0] == "jog_plus" for action in worker.actions)

    panel._on_drive_enable_state(0b001, 0b001)
    assert panel.jog_plus_button.isEnabled()
    panel._on_drive_state(False, False, "disarmed · FC04 keepalive released")
    assert not panel.jog_plus_button.isEnabled()
    assert panel.shutdown()


def test_cached_ao_command_is_labeled_in_both_languages(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _snapshot(ao_commands_fresh=False)

    panel.set_language("en")
    panel._render_snapshot(snapshot)
    assert panel.analog_table.item(0, 5).text() == "1000 mV (cached)"

    panel.set_language("th")
    panel._render_snapshot(snapshot)
    assert panel.analog_table.item(0, 5).text() == "1000 mV (แคช)"


def test_axis_position_gates_use_effective_feedback_and_status_ages(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    words = [0] * 125
    words[80] = 7
    words[99] = 0b111
    for axis in range(3):
        words[91 + axis] = 10
        words[100 + axis * 2] = 0
        words[101 + axis * 2] = 100 + axis
        words[106 + axis] = 1

    # A received frame is still fresh, but its source feedback age crosses
    # the freshness limit once the host-side receive delay is included.
    words[120] = 660
    feedback_stale = _snapshot(words)
    feedback_stale.received_monotonic_s = time.monotonic() - 0.05
    panel._render_snapshot(feedback_stale)
    assert all(panel.axis_table.item(axis, 1).text() == "—" for axis in range(3))

    # Axis status age is independently advanced and gates each position too.
    words[120] = 10
    words[91] = 660
    status_stale = _snapshot(words)
    status_stale.received_monotonic_s = time.monotonic() - 0.05
    panel._render_snapshot(status_stale)
    assert panel.axis_table.item(0, 1).text() == "—"
    assert int(panel.axis_table.item(0, 3).text().removesuffix(" ms")) > 500
    assert "Stale" in panel.axis_table.item(0, 2).text()
    assert panel.axis_table.item(1, 1).text() != "—"
    assert panel.shutdown()


def test_faulted_psoc_state_is_visible_and_blocks_arm_in_both_languages(qtbot, request):
    events = []
    panel, _client, _services = _panel(qtbot, request, events)
    panel._connected = True
    panel._connection_starting = True
    words = [0] * 125
    words[80] = 7
    words[97] = 4
    words[98] = 0x0002
    snapshot = _snapshot(words)

    panel._on_snapshot(snapshot)

    assert "IR97=4 (Fault)" in panel.motion_readout_label.text()
    assert "IR98=0x0002" in panel.motion_readout_label.text()
    assert "RTU error" in panel.motion_readout_label.text()
    assert "Enable blocked" in panel.arm_status_label.text()
    assert not panel.arm_button.isEnabled()
    assert not panel.reset_fault_button.isHidden()
    assert not panel._snapshot_can_arm()

    panel.set_language("th")
    assert "IR97=4 (Fault)" in panel.motion_readout_label.text()
    assert "IR98=0x0002" in panel.motion_readout_label.text()
    assert "เปิดใช้ตัวควบคุมไม่ได้" in panel.arm_status_label.text()
    assert "รีเซ็ต Fault" in panel.reset_fault_button.text()
    assert panel.shutdown()


def test_physical_control_enable_copy_is_distinct_from_axis_enable_in_both_languages(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    assert panel.arm_button.text() == "Enable controls"
    assert panel.disarm_button.text() == "Disable controls"
    assert panel.arm_button.accessibleName() == "Enable controls"
    assert panel.disarm_button.accessibleName() == "Disable controls"
    assert panel.enable_button.text() == "Enable axis"
    assert panel.disable_button.text() == "Disable axis"
    assert panel.arm_status_label.text() == "Controls disabled"

    panel._on_action_finished("arm-state", True, "armed")
    assert panel.command_status_label.text() == "Command status: Controls enabled · physical test"
    panel._on_action_finished("arm-state", True, "disarmed")
    assert panel.command_status_label.text() == "Command status: Controls disabled"

    panel.set_language("th")
    assert panel.arm_button.text() == "เปิดใช้ตัวควบคุม"
    assert panel.disarm_button.text() == "ปิดใช้ตัวควบคุม"
    assert panel.arm_button.accessibleName() == "เปิดใช้ตัวควบคุม"
    assert panel.disarm_button.accessibleName() == "ปิดใช้ตัวควบคุม"
    assert panel.enable_button.text() == "Enable แกน"
    assert panel.disable_button.text() == "Disable แกน"
    assert panel.arm_status_label.text() == "ปิดใช้ตัวควบคุมแล้ว"

    panel._on_action_finished("arm-state", True, "armed")
    assert panel.command_status_label.text() == "สถานะคำสั่ง: เปิดใช้ตัวควบคุมแล้ว · ทดสอบทางกายภาพ"
    panel._on_action_finished("arm-state", True, "disarmed")
    assert panel.command_status_label.text() == "สถานะคำสั่ง: ปิดใช้ตัวควบคุมแล้ว"
    assert panel.shutdown()


def test_arm_waits_for_fresh_fc03_ao_mirror_in_both_languages(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    words = [0] * 125
    words[80] = 7
    now = time.monotonic()
    snapshot = _PerBlockSnapshot(
        words,
        received_by_offset={offset: now for offset in range(len(words))},
        ao_commands_fresh=False,
    )
    # A recent FC03 timestamp alone cannot override the explicit invalidation
    # set after an AO write. Model a helper that reports age only.
    snapshot.ao_commands_fresh_at = lambda _now: True
    panel._last_snapshot = snapshot

    assert not panel._snapshot_can_arm()
    assert "fresh FC03 read" in panel._snapshot_motion_block_reason(snapshot)
    panel.set_language("th")
    assert "จาก FC03 ก่อน" in panel._snapshot_motion_block_reason(snapshot)
    assert panel.shutdown()


def test_direct_rtu_diagnostics_render_from_existing_snapshot_in_both_languages(qtbot, request):
    events = []
    panel, _client, _services = _panel(qtbot, request, events)
    panel._connected = True
    words = [0] * 125
    words[80] = 7
    words[114:120] = [25, 22, 2, 1, 8, 2]
    snapshot = _snapshot(words)

    panel._last_snapshot = snapshot
    panel._render_snapshot(snapshot)
    assert "requests 25" in panel.rtu_readout_label.text()
    assert "success 22" in panel.rtu_readout_label.text()
    assert "empty timeout 2" in panel.rtu_readout_label.text()
    assert "invalid frame 1" in panel.rtu_readout_label.text()
    assert "last RX 8 B" in panel.rtu_readout_label.text()
    assert "last result 2 (empty response timeout)" in panel.rtu_readout_label.text()

    panel.set_language("th")
    assert "สำเร็จ 22" in panel.rtu_readout_label.text()
    assert "timeout ไม่พบคำตอบ 2" in panel.rtu_readout_label.text()
    assert "ผลล่าสุด 2 (timeout ไม่พบคำตอบ)" in panel.rtu_readout_label.text()
    assert "ไม่มีการส่ง request เพิ่ม" in panel.rtu_readout_label.toolTip()

    panel.set_language("en")
    result_names = ("none", "success", "empty response timeout", "invalid frame", "TX timeout")
    for result_code, result_name in enumerate(result_names):
        words[119] = result_code
        panel._render_snapshot(_snapshot(words))
        assert f"last result {result_code} ({result_name})" in panel.rtu_readout_label.text()

    # Rendering this diagnostic does not open a client or call the service.
    assert events == []
    assert panel.shutdown()


def test_direct_rtu_diagnostics_mark_stale_and_unknown_words(qtbot, request):
    events = []
    panel, _client, _services = _panel(qtbot, request, events)
    panel._connected = True
    words = [0] * 125
    words[80] = 7
    words[114:120] = [65535, 65535, 65535, 65535, 65535, 65535]
    snapshot = _snapshot(words)
    panel._render_snapshot(snapshot)
    assert "requests 65535" in panel.rtu_readout_label.text()
    assert "success 65535" in panel.rtu_readout_label.text()
    assert "last RX 65535 B" in panel.rtu_readout_label.text()
    assert "last result 65535 (Unknown)" in panel.rtu_readout_label.text()
    assert "65535 is displayed as a value" in panel.rtu_readout_label.toolTip()

    snapshot.received_monotonic_s = time.monotonic() - 1.0
    panel._render_snapshot(snapshot)
    assert "stale" in panel.rtu_readout_label.text()

    snapshot.map_supported = False
    panel._render_snapshot(snapshot)
    assert panel.rtu_readout_label.text() == "—"
    assert panel.shutdown()


def test_service_auto_disarm_clears_ui_arm_and_blocks_writes(qtbot, request, monkeypatch):
    events = []
    panel, _client, services = _panel(
        qtbot, request, events, snapshot=_do_ready_snapshot()
    )
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )
    # Supply the fake controller's current sample after widget construction.
    fresh_snapshot = _do_ready_snapshot()
    services[0]._snapshot = fresh_snapshot
    panel._on_snapshot(fresh_snapshot)
    panel.arm_button.click()
    qtbot.waitUntil(lambda: any(event[0] == "arm" for event in events))
    services[0].drop_arm_on_poll = True
    qtbot.waitUntil(lambda: not panel._armed)

    panel._write_do(1, 3)
    assert not any(event[0] == "write_do" for event in events)
    panel.disconnect()
    assert panel.shutdown()


def test_poll_failure_after_service_clears_state_disconnects_without_cleanup_writes(
    qtbot, request, monkeypatch
):
    events = []
    log_messages = []
    snapshot = _snapshot(_direct_words())
    panel, _client, services = _panel(qtbot, request, events, snapshot=snapshot)
    panel.status_changed.connect(log_messages.append)
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected and panel._last_snapshot is not None)
    services[0].fail_poll_when_armed = True
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )

    panel.arm_button.click()
    # The failed poll may clear the armed label before the GUI observes it.
    qtbot.waitUntil(lambda: any(event[0] == "arm" for event in events))
    qtbot.waitUntil(lambda: panel._worker is None)

    assert not panel.is_connected
    assert not panel._armed
    assert not panel._enabled
    assert not panel._busy
    assert "Monitor only · Idle" in panel.drive_state_label.text()
    assert "watchdog heartbeat refused" in panel.connection_label.text()
    poll_failure_log = next(
        message for message in log_messages if message.startswith("Poll failed:")
    )
    assert "scheduled poll deadline lateness " in poll_failure_log
    lateness_text = poll_failure_log.partition("scheduled poll deadline lateness ")[2]
    assert lateness_text.endswith(" ms)")
    assert float(lateness_text.removesuffix(" ms)")) >= 0.0
    assert panel._last_snapshot is snapshot
    assert panel.di_status_table.item(0, 1).text() == "ON"
    assert panel.di_status_table.item(0, 2).text() == "Stale"
    mutating_actions = [
        event[0]
        for event in events
        if event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"}
    ]
    assert mutating_actions == ["arm"]
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("failure_status", "close_client"),
    [("uncertain", False), ("idle", True)],
)
def test_uncertain_arm_failure_logs_original_error_and_stops_without_poll_or_cleanup(
    qtbot, request, monkeypatch, failure_status, close_client
):
    events = []
    log_messages = []
    panel, _client, services = _panel(qtbot, request, events, snapshot=_snapshot(_direct_words()))
    panel.status_changed.connect(log_messages.append)
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected and panel._last_snapshot is not None)
    failure = "HR48 response timed out after the watchdog lease became uncertain"
    services[0].arm_failure_status = failure_status
    services[0].arm_failure_message = failure
    services[0].arm_failure_closes_client = close_client
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )

    panel.arm_button.click()
    qtbot.waitUntil(lambda: panel._worker is None)

    arm_index = next(index for index, event in enumerate(events) if event[0] == "arm")
    assert not any(event[0] == "poll" for event in events[arm_index + 1:])
    assert not panel.is_connected
    assert not services[0].enabled
    assert not services[0].busy
    assert f"Enable controls failed: {failure} (scheduled poll timing unavailable)" in log_messages
    assert f"Error: {failure}" in panel.command_status_label.text()
    mutating_actions = [
        event[0]
        for event in events
        if event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"}
    ]
    assert mutating_actions == ["arm"]
    assert panel.shutdown()


def test_watchdog_budget_arm_validation_failure_keeps_monitor_and_error_visible(
    qtbot, request, monkeypatch
):
    events = []
    log_messages = []
    panel, client, services = _panel(qtbot, request, events, snapshot=_snapshot(_direct_words()))
    panel.status_changed.connect(log_messages.append)
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected and panel._last_snapshot is not None)
    failure = "Cannot arm: watchdog_budget does not fit inside the output lease"
    services[0].arm_failure_status = "watchdog_budget"
    services[0].arm_failure_message = failure
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.Yes,
    )

    panel.arm_button.click()
    qtbot.waitUntil(lambda: "Error: Cannot enable controls: watchdog_budget" in panel.command_status_label.text())
    arm_index = next(index for index, event in enumerate(events) if event[0] == "arm")
    qtbot.waitUntil(
        lambda: any(event[0] == "poll" for event in events[arm_index + 1:])
    )

    assert panel.is_connected
    assert panel._connected
    assert client.connected
    assert panel._worker is not None and panel._worker.isRunning()
    display_failure = failure.replace("Cannot arm:", "Cannot enable controls:", 1)
    assert f"Enable controls failed: {display_failure} (scheduled poll timing unavailable)" in log_messages
    assert f"Error: {display_failure}" in panel.command_status_label.text()
    assert not services[0].enabled
    assert not services[0].busy
    mutating_actions = [
        event[0]
        for event in events
        if event[0] in {"arm", "disarm", "submit", "write_do", "write_ao"}
    ]
    assert mutating_actions == ["arm"]

    panel.disconnect()
    assert panel.shutdown()


def test_ao_entry_uses_channel_units(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.ao_channel_combo.setCurrentIndex(0)
    assert panel.ao_value_spin.minimum() == 0
    assert panel.ao_value_spin.maximum() == 10000
    panel.ao_channel_combo.setCurrentIndex(3)
    assert panel.ao_value_spin.minimum() == 4000
    assert panel.ao_value_spin.maximum() == 20000
    assert "µA" in panel.ao_value_spin.suffix()
    assert panel.shutdown()


def test_home_config_button_queues_selected_axis_without_motion(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel.axis_combo.setCurrentIndex(2)
    panel.home_speed_spin.setValue(45)
    panel.acceleration_spin.setValue(22)

    panel.read_home_config_button.click()

    assert worker.actions == [
        ("submit", ("read_home_config", 2, 0, 45, 22), "submit")
    ]
    assert not any(action[0] in {"enable", "jog_plus", "jog_minus", "home_offset"} for action in worker.actions)
    assert panel._home_config_pending_axis == 2
    assert panel.home_config_status_label.text() == "Home config: waiting for DONE"
    assert "matching correlated DONE" in panel.home_config_status_label.toolTip()
    assert panel.shutdown()


def test_home_offset_reads_matching_config_then_confirms_before_signed_target(qtbot, monkeypatch):
    snapshot = _axis_ready_snapshot()
    # This offline case drives each ACK manually, without a background poller.
    monkeypatch.setattr(
        psoc_panel_ui, "time", SimpleNamespace(monotonic=lambda: snapshot.received_monotonic_s),
    )
    panel, worker = _offline_panel(qtbot, snapshot)
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    panel.axis_combo.setCurrentIndex(1)
    panel.home_target_spin.setValue(-123456)
    panel.home_speed_spin.setValue(75)
    panel.acceleration_spin.setValue(25)

    answers = iter((QMessageBox.StandardButton.Yes,))
    prompts = []

    def question(_parent, title, body, _buttons, _default):
        prompts.append((title, body))
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", question)
    panel.home_offset_button.click()
    assert len(worker.actions) == 1
    hold_action = worker.actions[0]
    assert hold_action[:2] == ("teach_drive_state", (True, 0x0007))
    assert hold_action[2].startswith("home-auto-hold:")
    panel._on_action_finished(hold_action[2], True, "accepted; awaiting DONE")
    assert len(worker.actions) == 1
    assert prompts == []
    panel._on_drive_state(True, True, "executing", service_session=7)
    assert len(worker.actions) == 1
    panel._on_drive_state(True, False, "done", service_session=7)
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)
    panel._check_home_auto_hold_safety()
    assert len(worker.actions) == 2
    kind, args, config_token = worker.actions[1]
    assert kind == "submit"
    assert args == ("read_home_config", 1, 0, 75, 25)
    assert config_token.startswith("home-config-for-offset:")
    assert prompts == []
    panel._home_offset()
    assert len(worker.actions) == 2

    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    # A fresh-looking result with another sequence cannot dispatch CMD10.
    panel._on_home_config_state(((0b010, 0b010, 0b010, 0), 1, 80, 7))
    assert len(worker.actions) == 2
    assert prompts == []

    # J2's matching config DONE is valid and uses limit-switch homing.
    panel._on_home_config_state(((0b010, 0b010, 0b010, 0), 1, 81, 7))
    assert len(prompts) == 1
    assert worker.actions[-1][0:2] == (
        "submit", ("home_offset", 1, -123456, 75, 25, 60_000)
    )
    assert "J2" in prompts[0][1]
    assert "-123456 counts" in prompts[0][1]
    assert "75 RPM" in prompts[0][1]
    assert "Stored drive homing speed remains unchanged" in prompts[0][1]
    assert panel.shutdown()


def test_fresh_home_config_still_requires_confirmation_and_no_cancels(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    # This case starts after a previously confirmed HOLD; cancellation must
    # still prevent Home even when neither HOLD nor config needs another write.
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 42, 1))
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: QMessageBox.StandardButton.No,
    )

    panel.home_offset_button.click()

    assert worker.actions == []
    assert panel._home_offset_flow is None
    assert "No fresh Home Config" not in panel.home_config_status_label.text()
    assert panel.shutdown()


def test_auto_home_config_no_limit_result_never_prompts_or_dispatches(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    prompts = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: prompts.append(True) or QMessageBox.StandardButton.Yes,
    )
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0b001), 0, 81, 1))

    assert prompts == []
    assert panel._home_offset_flow is None
    assert len(worker.actions) == 1
    assert "noLimit" in panel.command_status_label.text()
    assert panel.shutdown()


def test_home_config_readout_uses_fc03_masks_and_localizes(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._worker = _QueueWorker()
    panel.axis_combo.setCurrentIndex(1)
    panel._on_home_config_state(((0b010, 0b010, 0b010, 0b100), 1, 42, 1))

    assert panel.home_config_status_label.text() == "Home config J2: valid"
    assert "DONE sequence 42" in panel.home_config_status_label.toolTip()
    assert "HmDir CCW" in panel.home_config_status_label.toolTip()
    assert "EndLimit Enabled" in panel.home_config_status_label.toolTip()
    assert "noLimit Disabled" in panel.home_config_status_label.toolTip()

    panel.set_language("th")
    assert panel.home_config_status_label.text() == "Home config J2: ถูกต้อง"
    assert "DONE ลำดับ 42" in panel.home_config_status_label.toolTip()
    assert "CCW" in panel.home_config_status_label.toolTip()
    assert "EndLimit เปิดใช้" in panel.home_config_status_label.toolTip()
    assert "noLimit ปิดใช้" in panel.home_config_status_label.toolTip()
    panel._on_home_config_state((None, -1, -1))
    assert panel.home_config_status_label.text() == "Home config: ยังไม่อ่าน (อัตโนมัติ)"
    assert "ยังไม่มี Home Config" in panel.home_config_status_label.toolTip()
    assert panel.shutdown()


def test_legacy_three_field_config_event_is_display_only_for_home_authorization(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 42))

    assert panel.home_config_status_label.text() == "Home config: not read (automatic)"
    assert "No fresh Home Config" in panel.home_config_status_label.toolTip()
    panel.home_offset_button.click()
    assert worker.actions == [
        (
            "submit",
            ("read_home_config", 0, 0, panel.home_speed_spin.value(), 10),
            "home-config-for-offset:1",
        )
    ]
    assert panel.shutdown()


def test_home_offset_flow_cancels_on_input_change_and_does_not_dispatch_late_done(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    panel.home_target_spin.setValue(panel.home_target_spin.value() + 1)
    assert panel._home_offset_flow is None
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 1))

    assert len(worker.actions) == 1
    assert "canceled" in panel.command_status_label.text().lower()
    assert panel.shutdown()


def test_home_offset_flow_cancels_when_axis_changes_during_config_read(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    panel.axis_combo.setCurrentIndex(1)
    assert panel._home_offset_flow is None
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 1))

    assert len(worker.actions) == 1
    assert panel.shutdown()


def test_home_offset_flow_rejects_matching_sequence_from_another_session(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    prompts = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: prompts.append(True) or QMessageBox.StandardButton.Yes,
    )
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 2))

    assert panel._home_offset_flow is None
    assert prompts == []
    assert len(worker.actions) == 1
    assert panel.shutdown()


def test_home_offset_flow_cancels_when_axis_telemetry_goes_stale(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    stale = _axis_ready_snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    assert panel._home_offset_flow is None
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 1))

    assert len(worker.actions) == 1
    assert panel.shutdown()


def test_home_offset_flow_cancels_on_disarm_during_config_read(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0b111, 0b111)
    panel.home_offset_button.click()
    config_token = worker.actions[0][2]

    panel._disarm_controls()
    assert worker.actions[-1] == ("disarm", (), "arm-state")
    assert panel._home_offset_flow is None
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 1))

    assert not any(action[1][0] == "home_offset" for action in worker.actions if action[0] == "submit")
    assert panel.shutdown()


@pytest.mark.parametrize("terminal_status", ["home_config_invalid", "home_config_stale"])
def test_home_config_terminal_status_clears_pending_read(qtbot, terminal_status):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._home_config_pending_axis = 1

    panel._on_drive_state(True, False, terminal_status)

    assert panel._home_config_pending_axis is None
    assert "waiting" not in panel.home_config_status_label.text().lower()
    assert panel.shutdown()


def test_empty_axis_rows_localize_and_fit_all_three_rows_with_home_controls(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.resize(1280, 582)
    panel.tabs.setCurrentWidget(panel.drives_page)
    panel.show()
    qtbot.wait(10)

    assert [panel.axis_table.item(axis, 0).text() for axis in range(3)] == ["J1", "J2", "J3"]
    assert all(panel.axis_table.item(axis, 4).text() == "Unknown / not confirmed" for axis in range(3))
    assert panel.axis_table.verticalScrollBar().maximum() == 0
    assert panel.drives_page_contents.rect().contains(panel.home_group.geometry())

    panel.set_language("th")

    assert [panel.axis_table.item(axis, 0).text() for axis in range(3)] == ["J1", "J2", "J3"]
    assert all(panel.axis_table.item(axis, 2).text() == "ไม่ทราบ" for axis in range(3))
    assert all(panel.axis_table.item(axis, 4).text() == "ไม่ทราบ / ยังไม่ยืนยัน" for axis in range(3))
    assert panel.axis_table.verticalScrollBar().maximum() == 0
    assert panel.drives_page_contents.rect().contains(panel.home_group.geometry())
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("args", "expected_message"),
    [
        (("read_home_config", 0, 0, 10, 10), "waiting for matching DONE"),
        (("home_offset", 2, -25, 55, 7, 60_000), "waiting for matching DONE"),
    ],
)
def test_worker_preserves_submit_args_and_optional_timeout(args, expected_message):
    calls = []

    class SubmitService:
        def submit(self, *values):
            calls.append(values)

    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    worker._armed = True

    token, ok, message, _kind = worker._handle_action(
        SubmitService(), ("submit", args, "home-submit")
    )

    assert calls == [args]
    assert (token, ok) == ("home-submit", True)
    assert expected_message in message


def test_drive_status_is_raw_except_confirmed_stopped_and_enable_state_is_command_confirmed(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._on_drive_enable_state(0b001, 0b001)
    snapshot = _axis_ready_snapshot(status=1)
    panel._render_snapshot(snapshot)

    assert panel.axis_table.item(0, 2).text() == "Stopped (0x0001)"
    assert panel.axis_table.item(0, 4).text() == "Enabled (command confirmed)"
    assert panel.axis_table.item(1, 4).text() == "Unknown / not confirmed"

    unknown_status = _axis_ready_snapshot(status=2)
    panel._render_snapshot(unknown_status)
    assert panel.axis_table.item(0, 2).text() == "Drive status 0x0002"
    assert "Enable" not in panel.axis_table.item(0, 2).text()

    stale = _axis_ready_snapshot(status=1)
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._render_snapshot(stale)
    assert "Unknown / not confirmed" in panel.axis_table.item(0, 4).text()
    assert "cached Enabled (command confirmed)" in panel.axis_table.item(0, 4).text()
    assert "stale" in panel.axis_table.item(0, 4).text()
    assert panel.shutdown()


def test_enable_click_does_not_optimistically_change_command_confirmed_state(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    panel._on_drive_state(True, False, "idle")
    panel._on_drive_enable_state(0, 0b001)

    assert panel.axis_table.item(0, 4).text() == "Disabled (command confirmed)"
    panel.enable_button.click()
    assert worker.actions[-1][1][0] == "enable"
    assert panel.axis_table.item(0, 4).text() == "Disabled (command confirmed)"

    panel._on_drive_enable_state(0b001, 0b001)
    assert panel.axis_table.item(0, 4).text() == "Enabled (command confirmed)"
    assert panel.shutdown()


def test_disconnect_reconnect_keeps_command_enable_state_stale_until_reconfirmed(qtbot, request):
    events = []
    panel, _client, services = _panel(qtbot, request, events, snapshot=_axis_ready_snapshot())
    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected and panel._last_snapshot is not None)
    qtbot.waitUntil(lambda: len(services) == 1)
    services[0].enabled_mask = 0b001
    services[0].enable_known_mask = 0b001
    qtbot.waitUntil(lambda: "Enabled (command confirmed)" in panel.axis_table.item(0, 4).text())

    panel.disconnect()
    qtbot.waitUntil(lambda: panel._worker is None)
    assert "Unknown / not confirmed" in panel.axis_table.item(0, 4).text()
    assert "cached Enabled (command confirmed)" in panel.axis_table.item(0, 4).text()
    assert "stale" in panel.axis_table.item(0, 4).text()

    panel.connect_direct()
    qtbot.waitUntil(lambda: panel._connected and panel._last_snapshot is not None)
    qtbot.waitUntil(lambda: len(services) == 2)
    qtbot.waitUntil(lambda: "Unknown / not confirmed" in panel.axis_table.item(0, 4).text())
    assert "cached Enabled (command confirmed)" in panel.axis_table.item(0, 4).text()
    panel.disconnect()
    assert panel.shutdown()


def test_worker_recovers_only_correlated_terminal_rejection_and_keeps_polling(qtbot):
    events = []
    client = _FakeClient(events)
    service_box = []
    statuses = []
    drive_states = []
    actions = []

    class _RejectAfterAcceptService(_FakeService):
        def __init__(self, client, events):
            super().__init__(client, events, snapshot=_snapshot(_direct_words()))
            self._pending = None
            self.reject_next_poll = False
            self.rejection_seen = False
            self.polls_after_rejection = 0
            self.poll_count = 0

        def poll(self):
            self.events.append(("poll", threading.get_ident()))
            self.poll_count += 1
            if self.reject_next_poll:
                self.reject_next_poll = False
                self.rejection_seen = True
                self._pending = None
                self._busy = False
                self._armed = False  # PLC terminal frame reports the lease closed.
                self._command_status = "rejected"
                raise OpcUaControlRejectedError(
                    "PLC rejected command: the command deadline expired "
                    "[session=305419896 request=41 operation=5 mask=0x0007 "
                    "expected_cmd=2 firmware_seq=9 raw_accepted_seq=9 "
                    "raw_state=0 raw_fault=0 raw_active_cmd=2 controller_seq=9]",
                    session_id=0x12345678,
                    request_id=41,
                    operation=OP_ENABLE,
                    axis_mask=0x0007,
                    expected_firmware_command=2,
                    firmware_sequence=9,
                    result=4,
                    reason=7,
                )
            if self.rejection_seen:
                self.polls_after_rejection += 1
            return self._snapshot

        def submit(self, command, *, axis_mask=None, **_kwargs):
            self.events.append(("submit", command, axis_mask, threading.get_ident()))
            self._pending = SimpleNamespace(session_id=0x12345678, request_id=41)
            self._busy = True
            self._command_status = "accepted"
            self.reject_next_poll = True

    def service_factory(control_client):
        service = _RejectAfterAcceptService(control_client, events)
        service_box.append(service)
        return service

    worker = _DirectPsocWorker(lambda: client, service_factory)
    worker.status_changed.connect(statuses.append)
    worker.drive_state_changed.connect(lambda *state: drive_states.append(state))
    worker.action_finished.connect(lambda *action: actions.append(action))
    worker.start()
    qtbot.waitUntil(lambda: client.connected and any(s.startswith("Connected to") for s in statuses))

    assert worker.queue_action("arm", token="arm")
    qtbot.waitUntil(lambda: any(item[:2] == ("arm", True) for item in actions))
    assert worker.queue_action("teach_drive_state", True, 0x0007, token="auto-hold")
    qtbot.waitUntil(
        lambda: any(item[:2] == ("auto-hold", False) for item in actions)
        and service_box[0].polls_after_rejection >= 1,
        timeout=3000,
    )

    assert worker.isRunning()
    assert client.connected
    assert service_box[0].command_status == "rejected"
    assert not service_box[0].busy
    assert not service_box[0].enabled
    assert any(state[2] == "rejected" for state in drive_states)
    assert any(status.startswith("PLC command rejected:") for status in statuses)
    assert any(
        "request=41" in status and "raw_accepted_seq=9" in status
        for status in statuses
    )
    assert not any(status.startswith("Poll failed:") for status in statuses)
    hold_results = [item[1] for item in actions if item[0] == "auto-hold"]
    assert hold_results == [True, False]

    with qtbot.waitSignal(worker.finished, timeout=3000):
        worker.request_disconnect()
    qtbot.waitUntil(lambda: not worker.isRunning())
    assert not client.connected


@pytest.mark.parametrize("invalid_state", ["pending", "busy", "disconnected", "uncertain", "wrong-status"])
def test_recoverable_terminal_rejection_requires_clean_connected_service(invalid_state):
    client = SimpleNamespace(connected=True, uncertain=False)
    service = SimpleNamespace(
        client=client, _pending=None, busy=False, command_status="rejected",
    )
    error = OpcUaControlRejectedError(
        "PLC rejected command: the command deadline expired",
        session_id=1,
        request_id=2,
        operation=OP_ENABLE,
        axis_mask=7,
        expected_firmware_command=2,
        firmware_sequence=3,
        result=4,
        reason=7,
    )
    assert _DirectPsocWorker._is_recoverable_terminal_rejection(service, client, error)

    if invalid_state == "pending":
        service._pending = object()
    elif invalid_state == "busy":
        service.busy = True
    elif invalid_state == "disconnected":
        client.connected = False
    elif invalid_state == "uncertain":
        client.uncertain = True
    else:
        service.command_status = "accepted"

    assert not _DirectPsocWorker._is_recoverable_terminal_rejection(service, client, error)


def test_rejected_service_state_cancels_home_flow_and_faults_running_sequence(
    qtbot, monkeypatch,
):
    panel, _worker = _offline_panel(qtbot)
    panel._armed = True
    panel._connected = True
    panel._home_offset_flow = {
        "axis": 0,
        "is_all": True,
        "axes": (0, 1, 2),
        "targets": (100, 200, 300),
        "speed": 10,
        "stage": "waiting_hold",
        "hold_token": "home-auto-hold:1",
    }
    panel._active_action_token = "home-auto-hold:1"
    panel._action_waiting = True
    runner_faults = []
    panel._sequence_runner._state = "running"
    monkeypatch.setattr(panel._sequence_runner, "on_service_fault", runner_faults.append)

    panel._on_drive_state(True, False, "rejected")

    assert panel._home_offset_flow is None
    assert runner_faults == ["Direct service entered rejected"]
    assert "rejected" in panel._drive_command_status
    assert panel.shutdown()


def test_direct_sequence_relay_recovery_requires_confirmation_and_calls_runner_only(
    qtbot, monkeypatch,
):
    panel, worker = _offline_panel(qtbot, _do_ready_snapshot())
    runner = panel._sequence_runner
    runner._state = "running"
    pending = [True]
    monkeypatch.setattr(
        type(runner), "relay_recovery_pending", property(lambda _self: pending[0]),
        raising=False,
    )
    runner.readiness_reason = lambda **_kwargs: None
    calls = []
    runner.resume_relay_recovery = lambda: calls.append("resume") or True
    panel._on_sequence_status(SimpleNamespace(
        state="running",
        message="LAN RELAY RECOVERY: verify LAN relay readiness before resuming",
    ))

    assert panel.relay_recovery_button.isEnabled()
    assert not panel._relay_recovery_row.isHidden()
    assert "LAN RELAY RECOVERY:" in panel.relay_recovery_status_label.text()

    answers = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    prompts = []

    def question(_parent, title, body, buttons, default):
        prompts.append((title, body, buttons, default))
        return next(answers)

    monkeypatch.setattr(QMessageBox, "question", question)

    panel.relay_recovery_button.click()
    assert calls == []
    assert worker.actions == []

    panel.relay_recovery_button.click()
    assert calls == ["resume"]
    assert worker.actions == []
    assert "accepted" in panel.command_status_label.text().lower()
    assert "requested relay outputs were cleared" in prompts[0][1].lower()
    assert "physical relay" in prompts[0][1].lower()
    assert "part" in prompts[0][1].lower()
    assert prompts[0][3] == QMessageBox.StandardButton.No
    pending[0] = False
    runner._state = "idle"
    assert panel.shutdown()


def test_direct_sequence_relay_recovery_button_is_closed_outside_pending_run(
    qtbot, monkeypatch,
):
    panel, _worker = _offline_panel(qtbot, _do_ready_snapshot())
    runner = panel._sequence_runner
    pending = [True]
    monkeypatch.setattr(
        type(runner), "relay_recovery_pending", property(lambda _self: pending[0]),
        raising=False,
    )
    runner.readiness_reason = lambda **_kwargs: None
    runner._state = "running"
    panel._update_relay_recovery_controls()
    assert panel.relay_recovery_button.isEnabled()

    runner._state = "stopping"
    panel._update_relay_recovery_controls()
    assert not panel.relay_recovery_button.isEnabled()

    runner._state = "running"
    pending[0] = False
    panel._update_relay_recovery_controls()
    assert not panel.relay_recovery_button.isEnabled()
    runner._state = "idle"
    assert panel.shutdown()
