from types import SimpleNamespace

import pytest

from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from test_direct_psoc_runner import (
    _Harness,
    _MotionIdentity,
    _MotionSnapshot,
    _do,
    _document,
    _encoder_point,
    _move,
    _publish_motion,
)


def _start_move(kind="move_xy_counts", *, trailing_block=None):
    harness = _Harness()
    axis_mask = 0x03 if kind == "move_xy_counts" else 0x04
    harness.snapshot = _MotionSnapshot(harness.now)
    harness.motion_identity = _MotionIdentity(41, 1, axis_mask, 1)
    runner = harness.runner()
    blocks = [_move(kind)]
    if trailing_block is not None:
        blocks.append(trailing_block)
    document = _document(blocks, points=[_encoder_point()])
    assert runner.start(document, confirmed_exclusive_control=True)
    return harness, runner, axis_mask


@pytest.mark.parametrize("kind", ["move_xy_counts", "move_z_counts"])
@pytest.mark.parametrize("busy_before_ack", [True, False], ids=["pre-ack", "post-ack"])
def test_owned_move_busy_is_allowed_but_ack_waits_for_matching_done(kind, busy_before_ack):
    harness, runner, axis_mask = _start_move(kind, trailing_block=_do("after_move"))
    harness.motion_identity = _MotionIdentity(42, 1, axis_mask, 1)

    if busy_before_ack:
        assert runner.on_service_busy()
    token = harness.actions[0][2]
    assert runner.on_action_finished(token, True, "FC16 response confirmed")
    if not busy_before_ack:
        assert runner.on_service_busy()

    runner.tick()
    assert runner.state == "running"
    assert runner.current_block_id == "move"
    assert [action[0] for action in harness.actions] == ["move_counts"]

    _publish_motion(harness, accepted_sequence=41)
    runner.tick()
    assert runner.current_block_id == "move"

    _publish_motion(harness)
    runner.on_service_idle("done", motion_identity=harness.motion_identity,
                           service_session=harness.session)
    runner.tick()
    assert runner.state == "running"
    assert runner.current_block_id == "after_move"
    assert [action[0] for action in harness.actions] == ["move_counts", "write_do"]


@pytest.mark.parametrize(
    "identity",
    [
        pytest.param(_MotionIdentity(41, 1, 0x03, 1), id="old-sequence"),
        pytest.param(_MotionIdentity(42, 2, 0x03, 1), id="wrong-command"),
        pytest.param(_MotionIdentity(42, 1, 0x04, 1), id="wrong-axis"),
        pytest.param(_MotionIdentity(42, 1, 0x03, 2), id="wrong-session"),
    ],
)
def test_busy_without_current_matching_motion_identity_aborts(identity):
    harness, runner, _axis_mask = _start_move()
    harness.motion_identity = identity

    assert not runner.on_service_busy()
    assert runner.state == "stopping"
    assert "owned sequence motion" in runner._abort_reason.lower()
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_ack_must_confirm_the_identity_latched_when_busy_started():
    harness, runner, axis_mask = _start_move()
    busy_identity = _MotionIdentity(42, 1, axis_mask, 1)
    harness.motion_identity = busy_identity
    assert runner.on_service_busy()

    harness.motion_identity = _MotionIdentity(43, 1, axis_mask, 1)
    assert runner.on_action_finished(
        harness.actions[0][2], True, "FC16 response confirmed"
    )

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_busy_after_ack_must_match_the_exact_current_ticket():
    harness, runner, axis_mask = _start_move()
    ticket = _MotionIdentity(42, 1, axis_mask, 1)
    harness.motion_identity = ticket
    assert runner.on_action_finished(
        harness.actions[0][2], True, "FC16 response confirmed"
    )

    harness.motion_identity = _MotionIdentity(43, 1, axis_mask, 1)
    assert not runner.on_service_busy()
    assert runner.state == "stopping"


def test_busy_after_ack_with_old_identity_but_changed_session_aborts():
    harness, runner, axis_mask = _start_move()
    harness.motion_identity = _MotionIdentity(42, 1, axis_mask, 1)
    assert runner.on_action_finished(
        harness.actions[0][2], True, "FC16 response confirmed"
    )

    harness.session = (harness.session[0], 2)
    assert not runner.on_service_busy()
    assert runner.state == "unresolved"


@pytest.mark.parametrize(
    "block",
    [
        _do("do"),
        {"id": "delay", "type": "wait_time", "duration_ms": 100},
    ],
    ids=["do", "delay"],
)
def test_busy_during_nonmotion_block_aborts(block):
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([block]), confirmed_exclusive_control=True)

    assert not runner.on_service_busy()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("stop") == 1


class _PanelSequenceRunner:
    state = "running"

    def __init__(self):
        self.busy_checks = 0
        self.faults = []

    def on_service_busy(self, *, motion_identity, service_session):
        assert motion_identity is not None and service_session is not None
        self.busy_checks += 1
        return True

    def on_service_fault(self, reason):
        self.faults.append(reason)


def _panel_with_runner(runner):
    label = SimpleNamespace(setText=lambda _value: None)
    return SimpleNamespace(
        _sequence_runner=runner,
        _home_offset_flow=None,
        _home_config_pending_axis=None,
        _action_waiting=True,
        _pending_teach_drive_state=None,
        _enabled=False,
        _busy=False,
        _armed=False,
        _drive_command_status="",
        _drive_state_received_monotonic_s=None,
        _drive_state_generation=0,
        _drive_motion_identity=None,
        _drive_service_session=None,
        _finish_teach_drive_request_if_confirmed=lambda: None,
        teach_drive_state_changed=SimpleNamespace(emit=lambda: None),
        arm_status_label=label,
        _control_lease_status=lambda _active: "test lease status",
        command_status_label=label,
        _t=lambda key: key,
        _display_action_message=lambda message: message,
        _update_drive_state_label=lambda: None,
        _set_controls_enabled=lambda _enabled: None,
        _update_safety_buttons=lambda: None,
        _render_home_config=lambda: None,
        _advance_home_offset_flow=lambda _flow: None,
    )


def test_panel_routes_own_busy_to_runner_but_fault_and_disconnect_still_abort():
    runner = _PanelSequenceRunner()
    panel = _panel_with_runner(runner)

    DirectPsocPanel._on_drive_state(
        panel, True, True, "executing", _MotionIdentity(42, 1, 3, 1), (1, 1)
    )
    assert runner.busy_checks == 1
    assert runner.faults == []

    for status in ("fault", "timeout", "timeout_stopping", "uncertain", "disconnected"):
        runner = _PanelSequenceRunner()
        panel = _panel_with_runner(runner)
        DirectPsocPanel._on_drive_state(panel, True, True, status)
        assert runner.busy_checks == 0
        assert len(runner.faults) == 1

    runner = _PanelSequenceRunner()
    panel = _panel_with_runner(runner)
    DirectPsocPanel._on_drive_state(panel, False, True, "executing")
    assert runner.busy_checks == 0
    assert len(runner.faults) == 1
