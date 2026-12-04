from collections import deque
from threading import Condition
from types import SimpleNamespace
import time

from scara_studio.ui.psoc_direct_panel import (
    DirectPsocPanel,
    _DirectPsocEventLoop,
    _DirectPsocWorker,
)
from scara_studio.psoc_direct import MAX_JOG_STEP_COUNTS


class _Snapshot:
    def __init__(self, *, stopped_mask=0x07):
        words = [0] * 125
        words[80] = 7
        words[97] = 0  # Idle
        words[98] = 0
        words[99] = 0x07
        words[91:94] = [0, 0, 0]
        words[106:109] = [1 if stopped_mask & (1 << axis) else 0 for axis in range(3)]
        words[120] = 0
        self.words = tuple(words)
        self.map_supported = True
        self.received_monotonic_s = time.monotonic()

    def input_word_fresh(self, _offset, _now=None):
        return True


class _Worker:
    def __init__(self, *, accepts=True):
        self.actions = []
        self.accepts = accepts

    def isRunning(self):
        return True

    def queue_action(self, kind, *args, token=""):
        self.actions.append((kind, args, token))
        return self.accepts


def _ready_panel(qtbot, *, enabled_mask=0x07, known_mask=0x07, stopped_mask=0x07):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._worker = _Worker()
    panel._connected = True
    panel._closing = False
    panel._armed = True
    panel._busy = False
    panel._action_waiting = False
    panel._last_snapshot = _Snapshot(stopped_mask=stopped_mask)
    panel._enable_state_received = True
    panel._enabled_axis_mask = enabled_mask
    panel._enable_known_mask = known_mask
    panel._teach_hold_required = False
    return panel


def test_teach_control_state_uses_fresh_feedback_and_confirmed_axis_masks(qtbot):
    panel = _ready_panel(qtbot, enabled_mask=0x03, known_mask=0x07)

    state = panel.teach_drive_control_state(0x03)

    assert state["can_release"]
    assert not state["can_hold"]
    assert state["axis_states"] == (
        "Stopped · Enabled (command confirmed)",
        "Stopped · Enabled (command confirmed)",
        "Stopped · Disabled (command confirmed)",
    )


def test_teach_release_is_blocked_until_selected_axes_are_stopped(qtbot):
    panel = _ready_panel(qtbot, stopped_mask=0x05)

    state = panel.teach_drive_control_state(0x03)

    assert not state["can_release"]
    assert "stopped" in state["reason"].lower()


def test_teach_request_queues_selected_mask_and_stays_pending_until_confirmed(qtbot):
    panel = _ready_panel(qtbot, enabled_mask=0, known_mask=0x07)

    accepted = panel.request_teach_drive_state(True, 0x03)

    assert accepted
    kind, args, token = panel._worker.actions[-1]
    assert kind == "teach_drive_state"
    assert args == (True, 0x03)
    assert token.startswith("teach-drive:")
    assert panel._action_waiting
    panel._on_action_finished(token, True, "Enable command accepted")
    assert panel._action_waiting  # ACK does not complete the correlated drive action.

    panel._on_drive_enable_state(0x03, 0x07)
    assert not panel._action_waiting


def test_teach_hold_all_is_available_when_drive_mask_is_unknown(qtbot):
    panel = _ready_panel(qtbot, enabled_mask=0, known_mask=0)
    panel._enable_state_received = False

    state = panel.teach_drive_control_state(0x07)
    assert state["can_hold"]
    assert "confirm" in state["reason"].lower()
    assert panel.request_teach_drive_state(True, 0x07)
    token = panel._worker.actions[-1][2]

    panel._on_action_finished(token, True, "Enable command accepted")
    assert panel._action_waiting
    assert panel._pending_teach_drive_state is not None


def test_teach_ack_does_not_accept_a_matching_cached_mask(qtbot):
    panel = _ready_panel(qtbot, enabled_mask=0x07, known_mask=0x07)
    panel._teach_hold_required = True

    assert panel.request_teach_drive_state(True, 0x07)
    token = panel._worker.actions[-1][2]
    panel._on_action_finished(token, True, "Enable command accepted")

    assert panel._enable_state_generation == 0
    assert panel._action_waiting
    panel._on_drive_enable_state(0x07, 0x07)
    assert panel._action_waiting
    panel._on_teach_hold_required_changed(False)
    assert not panel._action_waiting


def test_jog_step_limit_tracks_selected_axis_reference(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    panel.axis_combo.setCurrentIndex(0)
    panel._on_reference_state_changed(0)
    assert panel.step_spin.maximum() == 1000

    panel._on_reference_state_changed(0x01)
    assert panel.step_spin.maximum() == MAX_JOG_STEP_COUNTS

    panel.axis_combo.setCurrentIndex(1)
    panel._on_home_inputs_changed()
    assert panel.step_spin.maximum() == 1000


def test_teach_request_rejects_invalid_mask_unknown_state_busy_and_queue_refusal(qtbot):
    panel = _ready_panel(qtbot, enabled_mask=0, known_mask=0x03)

    assert not panel.request_teach_drive_state(True, 0)
    assert panel.request_teach_drive_state(True, 0x04)
    assert panel._worker.actions[-1][1] == (True, 0x04)

    panel._action_waiting = False
    panel._pending_teach_drive_state = None
    panel._busy = True
    assert not panel.request_teach_drive_state(True, 0x03)
    panel._busy = False
    panel._worker.accepts = False
    assert not panel.request_teach_drive_state(True, 0x03)
    assert not panel._action_waiting


def test_async_worker_bridges_teach_action_with_axis_mask_keyword(qtbot):
    worker = _DirectPsocWorker(lambda: None, lambda client: None)
    service = SimpleNamespace(actions=[])

    def queue_action(kind, *args, token="", axis_mask=None):
        service.actions.append((kind, args, token, axis_mask))
        return True

    service.queue_action = queue_action
    worker._actions = deque([
        ("teach_drive_state", (False, 0x05), "teach-drive:1")
    ])
    worker._condition = Condition()
    event_loop = _DirectPsocEventLoop(worker, SimpleNamespace(), service)

    event_loop._drain_actions()

    assert service.actions == [("submit", ("disable",), "teach-drive:1", 0x05)]


def test_sync_worker_bridges_teach_action_with_axis_mask_keyword(qtbot):
    worker = _DirectPsocWorker(lambda: None, lambda client: None)
    worker._armed = True
    service = SimpleNamespace(calls=[])

    def submit(command, *, axis_mask=None):
        service.calls.append((command, axis_mask))
        return 42

    service.submit = submit
    action_result = worker._handle_action(
        service, ("teach_drive_state", (True, 0x03), "teach-drive:2")
    )

    assert service.calls == [("enable", 0x03)]
    assert action_result == (
        "teach-drive:2", True, "Enable command accepted; awaiting correlated DONE",
        "teach_drive_state",
    )
    assert worker._action_pending
