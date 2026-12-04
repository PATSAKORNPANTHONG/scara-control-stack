from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from scara_studio.psoc_direct import MOTION_DONE
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel, _DirectPsocEventLoop, _DirectPsocWorker
from test_psoc_direct_panel import _axis_ready_snapshot, _offline_panel, _snapshot

SESSION = 17


def _ready_panel(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot)
    panel._last_snapshot = _axis_ready_snapshot()
    panel._connected = True
    worker._client_session = SESSION
    worker._armed = True
    panel._armed = True
    panel._on_drive_state(
        True, False, "done", service_session=(id(worker), SESSION)
    )
    monkeypatch.setattr(panel, "_confirm", lambda *_args, **_kwargs: True)
    return panel, worker


def _start_flow(panel):
    panel.home_speed_write_button.click()
    assert panel._home_speed_flow is not None
    return panel._home_speed_flow


def test_idle_state_age_does_not_disable_write_with_fresh_telemetry(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    panel._drive_state_received_monotonic_s = time.monotonic() - 10
    panel._update_home_speed_controls()
    assert panel.home_speed_write_button.isEnabled()
    panel._write_home_speed()
    assert panel._home_speed_flow is not None
    assert worker.actions[-1][1][0] == "read_home_config"


def test_unchanged_idle_state_does_not_cancel_but_cannot_complete_new_step(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    token = worker.actions[-1][2]
    panel._on_action_finished(token, True, "command accepted; sequence 101")
    panel._drive_state_received_monotonic_s = time.monotonic() - 10
    panel._check_home_speed_flow()
    assert panel._home_speed_flow is not None
    assert len(worker.actions) == 1


def _last_submit(worker):
    kind, args, token = worker.actions[-1]
    assert kind == "submit"
    return args, token


def test_home_speed_logs_prerequisite_and_cancel_phase(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    messages = []
    panel.status_changed.connect(messages.append)
    _start_flow(panel)
    _, token = _last_submit(worker)
    _action_done(panel, token, 41)
    panel._cancel_home_speed_flow("Direct service reported timeout")
    assert any("stage=request" in text and "command=8" in text for text in messages)
    assert any("stage=mailbox_ack" in text and "sequence=41" in text for text in messages)
    assert any("stage=cancel" in text and "waiting_config_done" in text for text in messages)
    assert "Home Config read" in panel._home_speed_axis_error[0]
    assert len(worker.actions) == 1  # No CMD11 or automatic retry after failed prerequisite.


def test_codesys_sequence_preflight_requires_enable_before_runner(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    panel._backend_mode = "codesys"
    panel._enable_state_received = True
    panel._enable_known_mask = 0x01
    panel._enabled_axis_mask = 0x01
    calls = []
    monkeypatch.setattr(panel._sequence_runner, "start", lambda *args, **kwargs: calls.append(args) or True)
    messages = []
    panel.status_changed.connect(messages.append)
    document = {"blocks": [{"type": "repeat", "children": [{"type": "move_xy_counts"}]}]}
    assert not panel.start_sequence(document, confirmed_exclusive_control=True)
    assert not calls and not worker.actions
    assert "Teach HOLD" in messages[-1]
    panel._enable_known_mask = panel._enabled_axis_mask = 0x03
    assert panel.start_sequence(document, confirmed_exclusive_control=True)
    assert len(calls) == 1


def test_codesys_io_only_sequence_does_not_require_drive_enable(qtbot, monkeypatch):
    panel, _worker = _ready_panel(qtbot, monkeypatch)
    panel._backend_mode = "codesys"
    panel._enable_state_received = False
    calls = []
    monkeypatch.setattr(panel._sequence_runner, "start", lambda *args, **kwargs: calls.append(args) or True)
    assert panel.start_sequence({"blocks": [{"type": "delay"}]}, confirmed_exclusive_control=True)
    assert len(calls) == 1


def _action_done(panel, token, sequence, *, ok=True, message=None):
    if message is None:
        message = f"command accepted; sequence {sequence}"
    panel._on_action_finished(token, ok, message)


def _publish_terminal(panel, worker, axis, sequence, command, *, busy=False, status="done"):
    snapshot = _axis_ready_snapshot()
    words = list(snapshot.words)
    words[96] = sequence
    words[97] = MOTION_DONE
    words[98] = 0
    words[113] = command
    panel._last_snapshot = _snapshot(words)
    if command == 8:
        panel._on_home_config_state(((0, 0x0007, 0, 0), axis, sequence, SESSION))
    panel._on_drive_state(
        True, busy, status, service_session=(id(worker), SESSION)
    )


def _ack_and_finish_config(panel, worker, sequence):
    args, token = _last_submit(worker)
    assert args == ("read_home_config", args[1], 0, 1, 0)
    axis = args[1]
    _action_done(
        panel, token, sequence,
        message=f"Home Config command accepted; waiting for matching DONE (sequence {sequence})",
    )
    _publish_terminal(panel, worker, axis, sequence, 8)


def _ack_and_finish_speed(panel, worker, sequence):
    args, token = _last_submit(worker)
    assert args[0] == "set_home_speed"
    axis = args[1]
    assert args[2] == 0
    assert args[4] == 0
    _action_done(
        panel, token, sequence,
        message=f"Home speed command accepted; sequence {sequence}",
    )
    _publish_terminal(panel, worker, axis, sequence, 11)


def test_event_worker_home_speed_ack_preserves_sequence_through_three_axes(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    sequence = 6
    for axis in range(3):
        for command, code in (("read_home_config", 8), ("set_home_speed", 11)):
            action = worker.actions[-1]
            args, token = _last_submit(worker)
            assert args[0] == command and args[1] == axis
            message = _DirectPsocEventLoop._action_message(action, True, str(sequence))
            _action_done(panel, token, sequence, message=message)
            flow = panel._home_speed_flow
            assert flow is not None and flow["sequence"] == sequence
            assert panel._home_speed_confirmed_by_axis[axis] is None
            action_count = len(worker.actions)
            # An acknowledged mailbox must still wait for the exact terminal CMD.
            _publish_terminal(panel, worker, axis, sequence - 1, code)
            assert len(worker.actions) == action_count
            _publish_terminal(panel, worker, axis, sequence, code)
            sequence += 1
    assert panel._home_speed_flow is None
    assert panel._home_speed_confirmed_by_axis == [60, 60, 180]
    assert len(worker.actions) == 6
    assert panel.shutdown()


def test_home_speed_tab_is_direct_only_and_inputs_are_requested_rpm(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)

    assert panel.home_speed_tab is not None
    assert [spin.value() for spin in panel.home_speed_spins] == [60, 60, 180]
    assert all((spin.minimum(), spin.maximum()) == (1, 3000) for spin in panel.home_speed_spins)
    assert "not read from the drive" in panel.home_speed_help_label.text().lower()
    assert panel.home_speed_write_button.text() == "Write HmSpeed (no movement)"
    assert panel.tabs.isTabVisible(panel.tabs.indexOf(panel.home_speed_tab))

    panel.configure_backend(
        "codesys", client_factory=lambda: None, service_factory=lambda _client: None,
        endpoint="opc.tcp://127.0.0.1:4840",
    )
    assert not panel.tabs.isTabVisible(panel.tabs.indexOf(panel.home_speed_tab))
    assert panel.shutdown()


def test_home_speed_worker_ack_preserves_cmd11_sequence(qtbot):
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    worker._armed = True
    service = SimpleNamespace(submit=lambda *_args: 321)

    token, ok, message, kind = worker._handle_action(
        service, ("submit", ("set_home_speed", 1, 0, 225, 0), "home-speed-write:1")
    )

    assert (token, ok, kind) == ("home-speed-write:1", True, "submit")
    assert "Home speed command accepted" in message
    assert "sequence 321" in message.lower()
    assert "Home Config" not in message


def test_home_speed_confirmation_shows_values_and_session_change_prevents_dispatch(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    for spin, value in zip(panel.home_speed_spins, (80, 95, 205)):
        spin.setValue(value)
    captured = {}

    def change_session_after_confirmation(title, body, **values):
        captured.update(title=title, body=body, values=values)
        worker._client_session += 1
        return True

    monkeypatch.setattr(panel, "_confirm", change_session_after_confirmation)
    panel._write_home_speed()

    assert captured["values"] == {"j1": 80, "j2": 95, "j3": 205}
    confirmation_text = panel._t(captured["body"]).format(**captured["values"])
    assert "J1 80 RPM" in confirmation_text
    assert "J2 95 RPM" in confirmation_text
    assert "J3 205 RPM" in confirmation_text
    assert worker.actions == []
    assert panel._home_speed_flow is None
    assert panel.shutdown()


def test_home_speed_writes_each_axis_only_after_config_and_exact_done(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    for spin, value in zip(panel.home_speed_spins, (75, 90, 210)):
        spin.setValue(value)

    flow = _start_flow(panel)
    assert flow["stage"] == "reading_config"
    assert _last_submit(worker)[0][0] == "read_home_config"

    _ack_and_finish_config(panel, worker, 51)
    args, token = _last_submit(worker)
    assert args == ("set_home_speed", 0, 0, 75, 0)
    assert flow["stage"] == "writing_speed"

    # Raw DONE before the worker ACK is insufficient to advance.
    _publish_terminal(panel, worker, 0, 52, 11)
    assert _last_submit(worker)[0][0] == "set_home_speed"

    _action_done(panel, token, 52, message="Home speed command accepted; sequence 52")
    _publish_terminal(panel, worker, 0, 52, 11)
    assert _last_submit(worker)[0][0] == "read_home_config"
    _ack_and_finish_config(panel, worker, 53)
    assert _last_submit(worker)[0] == ("set_home_speed", 1, 0, 90, 0)
    _ack_and_finish_speed(panel, worker, 54)
    assert _last_submit(worker)[0][0] == "read_home_config"
    _ack_and_finish_config(panel, worker, 55)
    assert _last_submit(worker)[0] == ("set_home_speed", 2, 0, 210, 0)
    _ack_and_finish_speed(panel, worker, 56)

    assert panel._home_speed_flow is None
    assert all("Write confirmed" in label.text() for label in panel.home_speed_status_labels)
    assert all("readback" in label.text().lower() or "readback" in label.toolTip().lower() for label in panel.home_speed_status_labels)
    assert not any(
        action[0] == "submit" and action[1][0] in {"home", "home_offset", "home_offset_all"}
        for action in worker.actions
    )
    assert panel.shutdown()


def test_home_speed_wrong_sequence_and_busy_state_do_not_advance(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    flow = _start_flow(panel)
    args, token = _last_submit(worker)
    _action_done(panel, token, 70, message="Home Config command accepted; sequence 70")

    _publish_terminal(panel, worker, args[1], 69, 8)
    assert _last_submit(worker)[0][0] == "read_home_config"
    assert flow is not None and panel._home_speed_flow is flow

    _publish_terminal(panel, worker, args[1], 70, 8)
    assert _last_submit(worker)[0][0] == "set_home_speed"
    speed_args, speed_token = _last_submit(worker)
    _action_done(panel, speed_token, 71, message="Home speed command accepted; sequence 71")
    panel._on_drive_state(True, True, "busy", service_session=(id(worker), SESSION))
    _publish_terminal(panel, worker, speed_args[1], 71, 11, busy=True, status="busy")
    assert _last_submit(worker)[0][0] == "set_home_speed"
    assert panel._home_speed_flow is flow
    assert panel.shutdown()


@pytest.mark.parametrize("cancel", ["disconnect", "disarm", "stop", "input", "session", "stale", "fault"])
def test_home_speed_cancels_when_safety_or_captured_inputs_change(qtbot, monkeypatch, cancel):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    if cancel == "disconnect":
        panel._on_worker_connection(False)
    elif cancel == "disarm":
        panel._disarm_controls()
    elif cancel == "stop":
        panel._send_stop()
    elif cancel == "input":
        panel.home_speed_spins[0].setValue(panel.home_speed_spins[0].value() + 1)
    elif cancel == "session":
        worker._client_session += 1
        panel._check_home_speed_flow()
    elif cancel == "stale":
        panel._last_snapshot.received_monotonic_s = time.monotonic() - 2
        panel._check_home_speed_flow()
    elif cancel == "fault":
        snapshot = _axis_ready_snapshot()
        words = list(snapshot.words)
        words[97] = 4
        words[98] = 1
        panel._last_snapshot = _snapshot(words)
        panel._check_home_speed_flow()

    assert panel._home_speed_flow is None
    assert not any(
        action[0] == "submit" and action[1][0] == "set_home_speed"
        for action in worker.actions
    )
    assert panel.shutdown()


def test_home_speed_timeout_does_not_retry_or_report_success(qtbot, monkeypatch):
    import scara_studio.ui.psoc_direct_panel as panel_module

    monkeypatch.setattr(panel_module, "HOME_SPEED_FLOW_TIMEOUT_S", 0.05)
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    qtbot.waitUntil(lambda: panel._home_speed_flow is None, timeout=500)

    assert len(worker.actions) == 1
    assert all("Write confirmed" not in label.text() for label in panel.home_speed_status_labels)
    assert panel.shutdown()


def test_home_speed_codesys_call_never_dispatches(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    queued_actions = []
    worker = SimpleNamespace(
        _client_session=SESSION,
        _armed=True,
        running=False,
        actions=queued_actions,
        isRunning=lambda: False,
        queue_action=lambda *args, **kwargs: (
            queued_actions.append((args, kwargs)) or False
        ),
        deleteLater=lambda: None,
    )
    panel.configure_backend(
        "codesys", client_factory=lambda: None, service_factory=lambda _client: None,
        endpoint="opc.tcp://127.0.0.1:4840",
    )
    panel._worker = worker
    panel._connected = True
    panel._write_home_speed()
    assert worker.actions == []
    assert panel._home_speed_flow is None
    assert panel.shutdown()


def test_axis_three_failure_does_not_report_all_axes_confirmed(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    _ack_and_finish_config(panel, worker, 81)
    _ack_and_finish_speed(panel, worker, 82)
    _ack_and_finish_config(panel, worker, 83)
    _ack_and_finish_speed(panel, worker, 84)
    _ack_and_finish_config(panel, worker, 85)
    args, token = _last_submit(worker)
    assert args == ("set_home_speed", 2, 0, 180, 0)
    _action_done(panel, token, 86, ok=False, message="CMD11 rejected")

    assert panel._home_speed_flow is None
    assert "Write confirmed" in panel.home_speed_status_labels[0].text()
    assert "Write confirmed" in panel.home_speed_status_labels[1].text()
    assert "Write confirmed" not in panel.home_speed_status_labels[2].text()
    assert "all axes" not in panel.home_speed_summary_label.text().lower()
    assert panel.shutdown()


def test_late_home_speed_ack_after_cancel_does_not_resume_the_sequence(qtbot, monkeypatch):
    panel, worker = _ready_panel(qtbot, monkeypatch)
    _start_flow(panel)
    args, token = _last_submit(worker)

    panel._cancel_home_speed_flow("operator canceled")
    _action_done(
        panel, token, 91,
        message="Home Config command accepted; waiting for matching DONE (sequence 91)",
    )

    assert panel._home_speed_flow is None
    assert len(worker.actions) == 1
    assert args[0] == "read_home_config"
    assert panel.shutdown()
