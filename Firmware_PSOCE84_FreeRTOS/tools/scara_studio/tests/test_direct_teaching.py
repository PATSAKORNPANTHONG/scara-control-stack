from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.app import MainWindow
from scara_studio.domain import execution_mode
from scara_studio.persistence import load_project, save_project
from scara_studio.psoc_direct import DirectPsocSnapshot
from scara_studio.teaching import (
    TeachCaptureError,
    capture_direct_teach_point,
    direct_teach_capture_block_reason,
)


def _put_i32(words: list[int], offset: int, value: int) -> None:
    value &= 0xFFFF_FFFF
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def fresh_direct_snapshot(*, received: float = 10.0) -> DirectPsocSnapshot:
    words = [0] * 125
    words[80] = 7
    words[91:94] = [0, 0, 0]
    words[99] = 0b111
    for offset in (106, 107, 108):
        words[offset] = 1
    for offset, count in zip((100, 102, 104), (-1234, 76543, -90001)):
        _put_i32(words, offset, count)
    words[120] = 0
    timestamps = [received] * 125
    return DirectPsocSnapshot(
        tuple(words), (0, 0, 0, 0), received,
        input_word_received_monotonic_s=tuple(timestamps),
    )


def test_direct_teach_captures_signed_counts_and_persists_without_cartesian_pose(tmp_path):
    snapshot = fresh_direct_snapshot()
    point = capture_direct_teach_point(
        snapshot,
        "Pick approach",
        now_monotonic_s=10.25,
        point_id="direct_pick",
        captured_at="2026-10-13T00:00:00Z",
        connected=True,
    )

    counts = [-1234, 76543, -90001]
    assert point == {
        "id": "direct_pick",
        "name": "Pick approach",
        "encoder_counts": counts,
        "provenance": {
            "source": "teach",
            "calibration_fingerprint": None,
            "captured_at": "2026-10-13T00:00:00Z",
            "actual_counts": counts,
        },
    }
    assert "pose_mm" not in point

    example_path = (
        Path(__file__).resolve().parents[3]
        / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
    )
    source = json.loads(example_path.read_text(encoding="utf-8"))
    source["execution_mode"] = "direct_psoc"
    source["points"].append(point)
    destination = tmp_path / "direct-counts.scara.json"
    save_project(destination, source)
    assert load_project(destination).data["points"][-1] == point


@pytest.mark.parametrize(
    "mutate,connected,now,reason",
    [
        (lambda snapshot: snapshot, False, 10.1, "connection"),
            (lambda snapshot: replace(snapshot, received_monotonic_s=9.299), True, 10.0, "stale"),
        (lambda snapshot: _replace_word(snapshot, 99, 0b011), True, 10.1, "online"),
        (lambda snapshot: _replace_word(snapshot, 99, 0xFFFF), True, 10.1, "online"),
        (lambda snapshot: _replace_word(snapshot, 107, 0xFFFF), True, 10.1, "status"),
        (lambda snapshot: _drop_word_receive(snapshot, 106), True, 10.1, "status is stale"),
        (lambda snapshot: _replace_word(snapshot, 93, 700), True, 10.1, "status age"),
        (lambda snapshot: _replace_word(snapshot, 120, 700), True, 10.1, "Position age"),
        (lambda snapshot: _drop_word_receive(snapshot, 104), True, 10.1, "fresh"),
        (lambda snapshot: _replace_word(snapshot, 80, 5), True, 10.1, "map"),
    ],
)
def test_direct_teach_capture_fails_closed_on_connection_or_invalid_feedback(
    mutate, connected, now, reason
):
    snapshot = mutate(fresh_direct_snapshot())

    assert reason in (
        direct_teach_capture_block_reason(
            snapshot, now_monotonic_s=now, connected=connected
        ) or ""
    )
    with pytest.raises(TeachCaptureError, match=reason):
        capture_direct_teach_point(
            snapshot, "Pick", now_monotonic_s=now, connected=connected
        )


def _replace_word(snapshot: DirectPsocSnapshot, offset: int, value: int) -> DirectPsocSnapshot:
    words = list(snapshot.words)
    words[offset] = value
    return replace(snapshot, words=tuple(words))


def _drop_word_receive(snapshot: DirectPsocSnapshot, offset: int) -> DirectPsocSnapshot:
    timestamps = list(snapshot.input_word_received_monotonic_s)
    timestamps[offset] = None
    return replace(snapshot, input_word_received_monotonic_s=tuple(timestamps))


def test_direct_teach_capture_requires_nonempty_name_and_never_substitutes_unknown_counts():
    snapshot = fresh_direct_snapshot()
    with pytest.raises(TeachCaptureError, match="Point name"):
        capture_direct_teach_point(snapshot, " ", now_monotonic_s=10.1, connected=True)

    reason = direct_teach_capture_block_reason(
        None, now_monotonic_s=10.1, connected=True
    )
    assert reason is not None
    with pytest.raises(TeachCaptureError):
        capture_direct_teach_point(None, "Pick", now_monotonic_s=10.1, connected=True)


def test_main_window_captures_direct_counts_from_existing_connection_without_commands(
    qtbot, tmp_path
):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    window.editor.mode_combo.setCurrentIndex(window.editor.mode_combo.findData("direct_psoc"))
    assert execution_mode(window.document) == "direct_psoc"

    panel = window.direct_psoc_panel
    panel._connected = True
    class ExistingWorker:
        def __init__(self):
            self.commands = []

        def isRunning(self):
            return True

        def queue_action(self, *args, **kwargs):
            self.commands.append((args, kwargs))
            return True

    panel._worker = ExistingWorker()
    panel._last_snapshot = fresh_direct_snapshot(received=time.monotonic())
    window._monitor_connected = False
    window._latest_live_status = None
    window._direct_connection_changed(True)
    window._refresh_teach_capture_controls()

    assert window.capture_teach_button.isEnabled()
    assert "J1" in window.teach_live_pose.text()
    window.teach_point_name.setText("Direct pick")
    window.capture_teach_button.click()

    point = next(point for point in window.document["points"] if point["name"] == "Direct pick")
    assert point["encoder_counts"] == [-1234, 76543, -90001]
    assert "pose_mm" not in point
    point_row = next(index for index, item in enumerate(window.document["points"]) if item["id"] == point["id"])
    assert window.teach_points_table.item(point_row, 1).text() == "-1234 counts"
    assert "no machine command sent" in window.log.toPlainText()
    point_id = point["id"]
    window.insert_teach_move_button.click()
    move = window.document["blocks"][-1]
    assert move["type"] == "move_xy_counts"
    assert move["point_id"] == point_id
    assert panel._worker.commands == []
    assert panel._worker is not None
    panel._worker = None
    panel._connected = False
    window.close()
