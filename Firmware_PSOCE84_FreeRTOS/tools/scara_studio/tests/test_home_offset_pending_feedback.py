from types import SimpleNamespace

from test_opcua_control_ui import _home_hold_panel


def _motion_identity(sequence, command_code, axis_mask, generation=31):
    return SimpleNamespace(
        sequence=sequence,
        command_code=command_code,
        axis_mask=axis_mask,
        session_generation=generation,
    )


def _dispatch_home(panel, worker, monkeypatch, axis=1):
    service_session = (id(worker), worker._client_session)
    panel._on_drive_state(
        True, False, "done", _motion_identity(40, 10, 1 << axis), service_session,
    )
    flow = panel._new_home_offset_flow(
        axis, 12345, 30, 20, config_sequence=12, config_session=31,
        stage="confirming",
    )
    panel._home_offset_flow = flow
    monkeypatch.setattr(panel, "_home_offset_context_current", lambda *_a, **_k: True)
    panel._confirm_and_dispatch_home_offset(flow)
    assert [action[0] for action in worker.actions] == ["submit"]
    panel._last_snapshot.words[80] = 7
    return flow, worker.actions[0][2], service_session


def test_stale_feedback_after_dispatch_queues_priority_stop_and_ignores_late_home_ack(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, _service_session = _dispatch_home(
        panel, worker, monkeypatch,
    )
    stale_reason = "J2 status or encoder feedback is stale or unavailable"
    monkeypatch.setattr(panel, "_home_offset_safety_reason", lambda *_a, **_k: stale_reason)

    panel._check_codesys_home_offset_done(flow)

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["submit", "stop"]
    assert panel._active_action_token == "stop"
    assert panel._action_waiting
    assert "Home interrupted; STOP requested, outcome pending" in panel.command_status_label.text()

    panel._on_action_finished(home_token, True, "accepted")

    assert [action[0] for action in worker.actions] == ["submit", "stop"]
    assert panel._active_action_token == "stop"
    assert panel._action_waiting
    assert "Home interrupted; STOP requested, outcome pending" in panel.command_status_label.text()


def test_stale_feedback_leaves_controls_closed_when_priority_stop_cannot_queue(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, _service_session = _dispatch_home(
        panel, worker, monkeypatch,
    )
    original_queue_action = worker.queue_action

    def reject_stop(kind, *args, token=""):
        if kind == "stop":
            return False
        return original_queue_action(kind, *args, token=token)

    monkeypatch.setattr(worker, "queue_action", reject_stop)
    monkeypatch.setattr(
        panel, "_home_offset_safety_reason",
        lambda *_a, **_k: "J2 status or encoder feedback is stale or unavailable",
    )

    panel._check_codesys_home_offset_done(flow)
    panel._on_action_finished(home_token, True, "accepted")

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["submit"]
    assert panel._active_action_token == "stop"
    assert panel._action_waiting
    assert not panel.home_offset_button.isEnabled()
    assert "STOP could not be queued" in panel.command_status_label.text()


def test_stale_feedback_after_exact_home_done_cancels_without_post_home_hold(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    _flow, home_token, service_session = _dispatch_home(
        panel, worker, monkeypatch,
    )
    panel._on_action_finished(home_token, True, "accepted")
    monkeypatch.setattr(
        panel, "_home_offset_safety_reason",
        lambda *_a, **_k: "J2 status or encoder feedback is stale or unavailable",
    )

    panel._on_drive_state(
        True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
    )

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["submit"]
    assert not panel._action_waiting
