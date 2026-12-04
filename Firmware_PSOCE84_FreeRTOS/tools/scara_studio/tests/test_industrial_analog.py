"""Focused acceptance tests for per-channel Direct PSoC analog controls."""

from __future__ import annotations

import time

from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


class _QueueWorker:
    def __init__(self):
        self.actions = []
        self.running = True

    def isRunning(self):
        return self.running

    def queue_action(self, kind, *args, token=""):
        self.actions.append((kind, args, token))
        return True

    def request_disconnect(self):
        self.running = False

    def wait(self, _timeout_ms):
        return True

    def deleteLater(self):
        self.running = False


def _snapshot(*, received_at=None, ao_commands=(1000, 2000, 5000, 6000)):
    words = [0] * 125
    words[80] = 7
    words[97] = 0
    words[98] = 0
    words[64:68] = [1, 1, 1, 1]
    words[72:76] = [1, 1, 1, 1]
    words[83:87] = [10, 10, 10, 10]
    words[87:91] = [10, 10, 10, 10]
    words[48:56] = [0, 1000, 0, 2000, 0, 5000, 0, 6000]
    return DirectPsocSnapshot(
        tuple(words), tuple(ao_commands),
        time.monotonic() if received_at is None else received_at,
    )


def _panel(qtbot, snapshot=None):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._worker = _QueueWorker()
    panel._connected = True
    panel._on_snapshot(snapshot or _snapshot())
    return panel


def test_each_ao_row_shows_its_units_range_and_uses_zero_based_channel(qtbot):
    panel = _panel(qtbot)
    panel._on_action_finished("arm-state", True, "armed")

    assert panel.analog_table.rowCount() == 4
    assert len(panel.ao_input_spins) == len(panel.ao_apply_buttons) == 4
    expected_ranges = ((0, 10000), (0, 10000), (4000, 20000), (4000, 20000))
    expected_suffixes = ("mV", "mV", "µA", "µA")
    for row, (limits, suffix) in enumerate(zip(expected_ranges, expected_suffixes)):
        spin = panel.ao_input_spins[row]
        assert (spin.minimum(), spin.maximum()) == limits
        assert suffix in spin.suffix()
        assert panel.analog_table.cellWidget(row, 9) is spin
        assert panel.analog_table.cellWidget(row, 10) is panel.ao_apply_buttons[row]

    values = (4321, 8765, 12345, 19999)
    for row, value in enumerate(values):
        panel.ao_input_spins[row].setValue(value)
        panel.ao_apply_buttons[row].click()
        kind, args, _token = panel._worker.actions[-1]
        assert (kind, args) == ("write_ao", (row, value))
        panel._on_action_finished("write_ao", True, "Write acknowledged")

    assert panel.shutdown()


def test_refresh_updates_readback_without_overwriting_ao_drafts_or_sending_commands(qtbot):
    panel = _panel(qtbot)
    panel._on_action_finished("arm-state", True, "armed")
    drafts = (3333, 7777, 15555, 18888)
    for spin, value in zip(panel.ao_input_spins, drafts):
        spin.setValue(value)

    panel._on_snapshot(_snapshot(ao_commands=(111, 222, 333, 444)))

    assert tuple(spin.value() for spin in panel.ao_input_spins) == drafts
    assert tuple(panel.analog_table.item(row, 5).text() for row in range(4)) == (
        "111 mV", "222 mV", "333 µA", "444 µA",
    )
    assert panel._worker.actions == []
    assert panel.shutdown()


def test_stale_telemetry_disables_row_controls_and_handler_does_not_bypass_gate(qtbot):
    panel = _panel(qtbot)
    panel._on_action_finished("arm-state", True, "armed")
    panel._on_snapshot(_snapshot(received_at=time.monotonic() - 1.0))

    assert all(not spin.isEnabled() for spin in panel.ao_input_spins)
    assert all(not button.isEnabled() for button in panel.ao_apply_buttons)
    panel.ao_input_spins[2].setValue(12000)
    panel._write_ao(channel=2, value=panel.ao_input_spins[2].value())
    assert panel._worker.actions == []
    assert "stale" in panel.analog_table.item(2, 7).text().lower()
    assert panel.shutdown()


def test_analog_table_fits_target_viewport_without_horizontal_scroll(qtbot):
    panel = _panel(qtbot)
    panel.tabs.setCurrentWidget(panel.analog_page)
    panel.resize(748, 520)
    panel.show()
    qtbot.wait(20)

    assert panel.analog_table.horizontalScrollBar().maximum() == 0
    assert panel.analog_table.horizontalHeader().length() <= 748
    assert all(panel.analog_table.isColumnHidden(column) for column in (1, 4, 8))
    detail_tip = panel.analog_table.toolTip().lower()
    assert "raw" in detail_tip and "age" in detail_tip
    assert panel.shutdown()
