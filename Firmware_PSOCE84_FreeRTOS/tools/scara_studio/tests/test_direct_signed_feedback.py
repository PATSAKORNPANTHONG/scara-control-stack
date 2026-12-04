from __future__ import annotations

import time

import pytest

from test_psoc_direct_panel import _PerBlockSnapshot, _axis_ready_snapshot
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


@pytest.mark.parametrize("counts", (-54000, -1, -65536))
def test_fresh_signed_encoder_counts_with_ffff_high_word_render_as_values(qtbot, counts):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _axis_ready_snapshot()
    words = list(snapshot.words)
    encoded = counts & 0xFFFF_FFFF
    words[100:102] = [encoded >> 16, encoded & 0xFFFF]
    snapshot.words = tuple(words)

    panel._on_snapshot(snapshot)

    assert panel.axis_table.item(0, 1).text() == str(counts)
    assert "cached" not in panel.axis_table.item(0, 1).text().lower()
    assert panel._axis_manual_data_fresh(0)
    assert panel._axis_command_telemetry_fresh(0, snapshot, words, time.monotonic())
    assert panel.shutdown()


def test_signed_encoder_value_still_requires_known_fresh_source_age(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _axis_ready_snapshot()
    words = list(snapshot.words)
    words[100:102] = [0xFFFF, 0x2D10]  # -54000 counts
    words[120] = 0xFFFF  # Unknown source age remains unavailable.
    snapshot.words = tuple(words)

    panel._on_snapshot(snapshot)

    assert panel.axis_table.item(0, 1).text() == "—"
    assert not panel._axis_manual_data_fresh(0)
    assert not panel._axis_command_telemetry_fresh(0, snapshot, words, time.monotonic())
    assert panel.shutdown()


@pytest.mark.parametrize(
    ("change", "description"),
    [
        ("stale_position_age", "source age"),
        ("stale_status_age", "status age"),
        ("offline", "online mask"),
    ],
)
def test_signed_encoder_value_does_not_bypass_live_feedback_gates(qtbot, change, description):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _axis_ready_snapshot()
    words = list(snapshot.words)
    words[100:102] = [0xFFFF, 0x2D10]  # -54000 counts
    if change == "stale_position_age":
        words[120] = 700
    elif change == "stale_status_age":
        words[91] = 700
    else:
        words[99] &= ~0b001
    snapshot.words = tuple(words)

    panel._on_snapshot(snapshot)

    assert panel.axis_table.item(0, 1).text() == "—", description
    assert not panel._axis_manual_data_fresh(0), description
    assert panel.shutdown()


def test_signed_encoder_value_still_requires_fresh_receipt_of_each_data_word(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    snapshot = _axis_ready_snapshot()
    words = list(snapshot.words)
    words[100:102] = [0xFFFF, 0x2D10]  # -54000 counts
    now = time.monotonic()
    snapshot = _PerBlockSnapshot(
        words,
        received_by_offset={offset: now for offset in range(len(words))},
    )
    snapshot.input_word_received_monotonic_s[100] = now - 1.0

    panel._on_snapshot(snapshot)

    assert panel.axis_table.item(0, 1).text() == "—"
    assert not panel._axis_manual_data_fresh(0)
    assert panel.shutdown()
