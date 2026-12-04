"""Offline tests for the direct PSoC DO hardware-status annotation."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from scara_studio.hardware_status import (
    DEFAULT_DAMAGED_DO_CHANNELS,
    PHYSICAL_DO_CHANNEL_COUNT,
)
from scara_studio.psoc_direct import (
    DISABLED_DO_CHANNELS,
    DO_RELAY_SYNC_READY,
    DirectPsocSnapshot,
)
from scara_studio.ui.psoc_direct_panel import (
    DirectPsocPanel,
    _DirectPsocWorker,
    _HardwareStatusComboBox,
)


class _Client:
    connection_generation = 1

    def __init__(self):
        self.connected = False
        self.closed = False

    def connect(self):
        self.connected = True

    def close(self):
        self.connected = False
        self.closed = True


class _ConfigurableService:
    enabled = False
    busy = False
    command_status = ""

    def __init__(self, worker):
        self.worker = worker
        self.configured_channels = None

    def set_damaged_do_channels(self, channels):
        self.configured_channels = channels
        self.worker.request_disconnect()


def test_default_hardware_status_is_one_based_and_selectable(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    assert set(panel.hardware_status_combos) == set(range(PHYSICAL_DO_CHANNEL_COUNT))
    assert panel.damaged_do_channels == DEFAULT_DAMAGED_DO_CHANNELS
    assert all(
        panel.hardware_status_combos[channel].currentData() == (
            1 if channel in DISABLED_DO_CHANNELS else 0
        )
        for channel in range(PHYSICAL_DO_CHANNEL_COUNT)
    )
    assert all(
        channel not in panel.hardware_status_combos
        for channel in range(PHYSICAL_DO_CHANNEL_COUNT, 16)
    )
    assert [panel.hardware_status_combos[0].itemText(index) for index in (0, 1)] == [
        "Normal", "Damaged"
    ]
    assert panel.hardware_status_combos[3].accessibleName() == "DO4 hardware status"
    assert panel.shutdown()


def test_health_change_updates_only_instance_gate_and_emits_one_based_set(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    changes = []
    panel.damaged_do_channels_changed.connect(changes.append)

    damaged_channel = frozenset((4,))
    assert panel.set_damaged_do_channels(damaged_channel)
    assert panel.damaged_do_channels == damaged_channel
    assert panel._sequence_runner.damaged_do_channels == damaged_channel
    assert panel.hardware_status_combos[3].currentData() == 1
    assert changes == [damaged_channel]
    assert panel.set_damaged_do_channels(damaged_channel)
    assert changes == [damaged_channel]
    assert panel.shutdown()


def test_status_toggle_restores_theme_brushes_when_channel_returns_to_normal(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    item = panel.digital_table.item(3, 8)

    assert item.background().style() == Qt.BrushStyle.NoBrush
    assert item.foreground().style() == Qt.BrushStyle.NoBrush

    assert panel.set_damaged_do_channels(frozenset((4,)))
    assert item.background().style() != Qt.BrushStyle.NoBrush
    assert item.foreground().style() != Qt.BrushStyle.NoBrush

    assert panel.set_damaged_do_channels(frozenset())
    assert item.background().style() == Qt.BrushStyle.NoBrush
    assert item.foreground().style() == Qt.BrushStyle.NoBrush
    assert panel.shutdown()


def test_status_dropdown_selection_edits_policy_without_io(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.show()
    qtbot.wait(0)
    combo = panel.hardware_status_combos[3]
    assert isinstance(combo, _HardwareStatusComboBox)
    assert combo.accessibleName() == "DO4 hardware status"
    assert "QComboBox::down-arrow { image: none; }" in combo.styleSheet()

    dispatches = []
    panel._request_action = (
        lambda *args, **kwargs: dispatches.append((args, kwargs)) or True
    )
    for target, expected in (
        (1, DEFAULT_DAMAGED_DO_CHANNELS | {4}),
        (0, DEFAULT_DAMAGED_DO_CHANNELS),
    ):
        combo.setCurrentIndex(combo.findData(target))
        qtbot.waitUntil(lambda: panel.damaged_do_channels == expected)
        assert panel.damaged_do_channels == expected

    assert dispatches == []
    assert panel._worker is None
    assert not panel.is_connected
    assert panel.shutdown()


def test_hardware_status_edit_is_blocked_while_connected(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    assert panel.set_damaged_do_channels({4})
    panel._connected = True
    panel._update_do_hardware_editing()

    combo = panel.hardware_status_combos[3]
    assert not combo.isEnabled()
    assert panel.hardware_status_edit_reason.text() == "Disconnect to edit hardware status"
    assert "Disconnect to edit hardware status" in combo.toolTip()
    assert not panel.set_damaged_do_channels({2})
    assert panel.damaged_do_channels == frozenset((4,))
    assert combo.currentData() == 1
    combo.setCurrentIndex(0)
    assert combo.currentData() == 1
    assert panel.shutdown()


def test_normal_channel_can_use_existing_direct_do_gate(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    damaged_channels = frozenset((2, 3, 4))
    assert panel.set_damaged_do_channels(damaged_channels)

    class QueueWorker:
        def __init__(self):
            self.actions = []
            self._armed = True
            self._client_session = 1
            self._running = True

        def isRunning(self):
            return self._running

        def queue_action(self, kind, *args, token=""):
            self.actions.append((kind, args, token))
            return True

        def request_disconnect(self):
            self._running = False

        def wait(self, _timeout_ms):
            return True

        def deleteLater(self):
            self._running = False

    worker = QueueWorker()
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    words = [0] * 125
    words[80] = 7
    words[81] = DO_RELAY_SYNC_READY
    panel._on_snapshot(DirectPsocSnapshot(
        tuple(words), (1000, 2000, 5000, 6000), time.monotonic()
    ))

    assert panel.do_on_buttons[0].isEnabled()
    assert all(
        not button.isEnabled()
        for channel in damaged_channels
        for button in (panel.do_on_buttons[channel - 1], panel.do_off_buttons[channel - 1])
    )
    panel.do_on_buttons[0].click()
    assert len(worker.actions) == 1
    assert worker.actions[0][0:2] == ("write_do", (0, 1))
    assert panel.shutdown()


def test_snapshot_refresh_preserves_status_draft_without_emitting(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    changes = []
    panel.damaged_do_channels_changed.connect(changes.append)
    panel.hardware_status_combos[0].setCurrentIndex(1)
    edited_channels = DEFAULT_DAMAGED_DO_CHANNELS | {1}

    words = [0] * 125
    words[80] = 7
    snapshot = DirectPsocSnapshot(
        tuple(words), (1000, 2000, 5000, 6000), time.monotonic()
    )
    panel._on_snapshot(snapshot)
    panel._on_snapshot(snapshot)

    assert panel.damaged_do_channels == edited_channels
    assert panel.hardware_status_combos[0].currentData() == 1
    assert changes == [frozenset(edited_channels)]
    assert panel.shutdown()


def test_worker_applies_immutable_instance_configuration_before_connected(qtbot):
    client = _Client()
    configured_channels = frozenset((1, 3, 4))
    worker_box = []
    service_box = []

    def service_factory(_client):
        service = _ConfigurableService(worker_box[0])
        service_box.append(service)
        return service

    worker = _DirectPsocWorker(
        lambda: client,
        service_factory,
        damaged_do_channels=configured_channels,
    )
    worker_box.append(worker)
    connected_states = []
    worker.connection_changed.connect(connected_states.append)
    worker.run()

    service = service_box[0]
    assert service.configured_channels == configured_channels
    assert isinstance(service.configured_channels, frozenset)
    assert connected_states == [True, False]
    assert client.closed


def test_worker_keeps_legacy_default_compatible_with_custom_factory():
    client = _Client()
    connected_states = []
    worker_box = []

    class LegacyService:
        enabled = False
        busy = False
        command_status = ""

        def poll(self):
            worker_box[0].request_disconnect()
            return SimpleNamespace(map_supported=False)

    worker = _DirectPsocWorker(lambda: client, lambda _client: LegacyService())
    worker_box.append(worker)
    worker.connection_changed.connect(connected_states.append)

    worker.run()

    assert connected_states == [True, False]
    assert client.closed


def test_worker_rejects_nondefault_policy_when_factory_lacks_setter():
    client = _Client()
    statuses = []
    connected_states = []
    worker = _DirectPsocWorker(
        lambda: client,
        lambda _client: SimpleNamespace(enabled=False, busy=False, command_status=""),
        damaged_do_channels=frozenset((1,)),
    )
    worker.status_changed.connect(statuses.append)
    worker.connection_changed.connect(connected_states.append)

    worker.run()

    assert connected_states == [False]
    assert any("set_damaged_do_channels" in status for status in statuses)
    assert client.closed
