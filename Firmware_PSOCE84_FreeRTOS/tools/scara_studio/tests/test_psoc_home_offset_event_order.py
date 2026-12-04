from __future__ import annotations

import time

from PySide6.QtWidgets import QMessageBox

from test_psoc_direct_panel import _axis_ready_snapshot, _offline_panel


def _complete_home_auto_hold(panel, worker):
    hold_action = worker.actions[-1]
    assert hold_action[:2] == ("teach_drive_state", (True, 0x0007))
    assert hold_action[2].startswith("home-auto-hold:")
    assert panel._home_offset_flow["stage"] == "waiting_hold"

    panel._on_action_finished(
        hold_action[2], True, "Enable command accepted; awaiting correlated DONE",
    )
    assert panel._home_offset_flow["hold_ack"]
    panel._on_drive_state(
        True, True, "executing", service_session=worker._client_session,
    )
    panel._on_drive_state(
        True, False, "done", service_session=worker._client_session,
    )
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)
    panel._check_home_auto_hold_safety()


def test_home_offset_waits_for_idle_when_config_done_arrives_first(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    panel.home_target_spin.setValue(-123456)

    prompts = []
    event_log = []
    panel.status_changed.connect(event_log.append)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: prompts.append(True) or QMessageBox.StandardButton.Yes,
    )

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))

    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_config_done"
    assert prompts == []
    assert not any(
        action[0] == "submit" and action[1] and action[1][0] == "home_offset"
        for action in worker.actions
    )

    panel._on_drive_state(True, False, "done")

    assert len(prompts) == 1
    assert worker.actions[-1][1][0] == "home_offset"
    assert worker.actions[-1][1][2] == -123456
    assert panel._home_offset_flow is None
    for stage in (
        "click", "config_request", "config_command_accepted", "config_done",
        "deferred_until_idle", "confirmation_prompt", "dispatch",
    ):
        assert any(f"stage={stage}" in message for message in event_log)
    assert panel.shutdown()


def test_home_offset_keeps_flow_during_busy_config_read_and_rechecks_freshness(
    qtbot, monkeypatch,
):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    prompts = []
    event_log = []
    panel.status_changed.connect(event_log.append)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args: prompts.append(True) or QMessageBox.StandardButton.Yes,
    )

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    # An old snapshot can arrive while CMD8 is still active; readiness is
    # checked again against fresh feedback once the command reaches idle.
    stale = _axis_ready_snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    panel._refresh_frame_age()

    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_config_done"
    assert prompts == []
    assert not any(action[1][0] == "home_offset" for action in worker.actions)

    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))
    panel._on_drive_state(True, False, "done")

    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_fresh_feedback"
    assert prompts == []
    assert not any(action[1][0] == "home_offset" for action in worker.actions)
    panel._refresh_frame_age()
    assert panel._home_offset_flow is not None

    panel._on_snapshot(_axis_ready_snapshot())
    assert len(prompts) == 1
    assert worker.actions[-1][1][0] == "home_offset"
    assert panel._home_offset_flow is None
    assert not any("stage=cancel" in message for message in event_log)
    assert panel.shutdown()


def test_home_offset_feedback_wait_is_bounded_and_reports_the_missing_signal(
    qtbot, monkeypatch,
):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    event_log = []
    panel.status_changed.connect(event_log.append)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes,
    )

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    stale = _axis_ready_snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))
    panel._on_drive_state(True, False, "done")

    flow = panel._home_offset_flow
    assert flow is not None
    assert flow["stage"] == "waiting_fresh_feedback"
    assert panel._home_config_pending_axis is None
    panel._on_drive_state(True, False, "watchdog_budget")
    assert panel._home_offset_flow is flow
    assert not any(
        "Home Config read refused" in message for message in event_log
    )
    flow["fresh_feedback_deadline_s"] = time.monotonic() - 0.01
    panel._refresh_frame_age()

    assert panel._home_offset_flow is None
    assert not any(
        action[0] == "submit" and action[1] and action[1][0] == "home_offset"
        for action in worker.actions
    )
    assert any(
        "stage=waiting_fresh_feedback" in message
        and "J1 status or encoder feedback is stale or unavailable" in message
        for message in event_log
    )
    assert any(
        "stage=cancel" in message
        and "still unavailable 1.0s after matching Home Config DONE and idle" in message
        for message in event_log
    )
    assert panel.shutdown()


def test_home_config_watchdog_budget_refusal_cancels_flow_but_keeps_service_enabled(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    event_log = []
    panel.status_changed.connect(event_log.append)

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )

    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_config_done"
    assert panel._home_config_pending_axis == 0

    # The service can refuse a poll because there is not enough guarded FC04
    # response time, while keeping the watchdog lease and monitor connected.
    panel._on_drive_state(True, False, "watchdog_budget")

    assert panel._home_offset_flow is None
    assert panel._home_config_pending_axis is None
    assert panel._connected and panel._armed and panel._enabled
    assert not panel._busy
    assert "Home Config read refused" in panel.command_status_label.text()
    assert [action[1][0] for action in worker.actions] == [
        True, "read_home_config",
    ]
    assert any(
        "Home Config read refused: insufficient guarded FC04 response window"
        in message
        for message in event_log
    )
    assert panel.shutdown()


def test_home_offset_cancels_immediately_on_fresh_offline_axis_telemetry(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    event_log = []
    panel.status_changed.connect(event_log.append)

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    offline = _axis_ready_snapshot()
    words = list(offline.words)
    words[99] = 0b110
    offline.words = tuple(words)
    panel._on_snapshot(offline)

    assert panel._home_offset_flow is None
    assert not any(action[1][0] == "home_offset" for action in worker.actions)
    assert any(
        "stage=cancel" in message
        and "J1 drive reports offline in fresh telemetry (IR99)" in message
        for message in event_log
    )
    assert panel.shutdown()


def test_home_offset_cancels_immediately_on_fresh_motion_fault_while_waiting(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")
    event_log = []
    panel.status_changed.connect(event_log.append)

    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    stale = _axis_ready_snapshot()
    stale.received_monotonic_s = time.monotonic() - 1.0
    panel._on_snapshot(stale)
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))
    panel._on_drive_state(True, False, "done")
    assert panel._home_offset_flow is not None
    assert panel._home_offset_flow["stage"] == "waiting_fresh_feedback"

    fault = _axis_ready_snapshot()
    words = list(fault.words)
    words[98] = 0x0002
    fault.words = tuple(words)
    panel._on_snapshot(fault)

    assert panel._home_offset_flow is None
    assert not any(action[1][0] == "home_offset" for action in worker.actions)
    assert any(
        "stage=cancel" in message
        and "PSoC motion fault is active (IR98=0x0002)" in message
        for message in event_log
    )
    assert panel.shutdown()


def test_home_offset_confirmation_is_not_reentered_by_duplicate_callbacks(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel._on_drive_state(True, False, "idle")

    prompts = []
    config_token = None

    def question(*_args):
        prompts.append(True)
        if len(prompts) == 1:
            panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))
            panel._on_drive_state(True, False, "done")
            panel._on_action_finished(
                config_token, True,
                "Home Config command accepted; waiting for matching DONE (sequence 81)",
            )
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", question)
    panel.home_offset_button.click()
    _complete_home_auto_hold(panel, worker)
    config_token = worker.actions[-1][2]
    assert worker.actions[-1][1][0] == "read_home_config"
    panel._on_action_finished(
        config_token, True,
        "Home Config command accepted; waiting for matching DONE (sequence 81)",
    )
    panel._on_home_config_state(((0b001, 0b001, 0b001, 0), 0, 81, 7))

    home_actions = [
        action for action in worker.actions
        if action[0] == "submit" and action[1][0] == "home_offset"
    ]
    assert len(prompts) == 1
    assert len(home_actions) == 1
    assert panel.shutdown()
