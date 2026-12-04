"""Regression coverage for repeated Direct moves at the service-idle boundary."""

import pytest
from types import SimpleNamespace

from test_direct_psoc_runner import (
    _Harness,
    _MotionIdentity,
    _document,
    _encoder_point,
    _move,
    _publish_motion,
)


class _BoundaryHarness(_Harness):
    def __init__(self):
        super().__init__()
        self.busy = False

    def precondition(self, *, for_pending=False):
        if self.precondition_error:
            return self.precondition_error
        if self.busy and not for_pending:
            return "Direct PSoC motion service is busy"
        return None


def _start_four_move_cycles(*, timeout_ms=1000):
    harness = _BoundaryHarness()
    runner = harness.runner()
    repeated_move = _move(timeout_ms=timeout_ms)
    repeated_move["id"] = "repeated_move"
    document = _document(
        [repeated_move, {"id": "cycle_delay", "type": "wait_time", "duration_ms": 1}],
        points=[_encoder_point()],
    )
    document["sequence_loop_count"] = 4
    assert runner.start(document, confirmed_exclusive_control=True)
    assert [action[0] for action in harness.actions] == ["move_counts"]
    return harness, runner


def _start_inner_repeat_move_pair(*, timeout_ms=1000):
    harness = _BoundaryHarness()
    runner = harness.runner()
    move_home = _move(timeout_ms=timeout_ms)
    move_home["id"] = "MoveHome"
    move_p1 = _move(timeout_ms=timeout_ms)
    move_p1["id"] = "MoveP1"
    repeated_pair = {
        "id": "repeat_four_pairs",
        "type": "repeat",
        "count": 4,
        "children": [
            move_home,
            {"id": "wait_after_home", "type": "wait_time", "duration_ms": 1},
            move_p1,
            {"id": "wait_after_p1", "type": "wait_time", "duration_ms": 1},
        ],
    }
    document = _document([repeated_pair], points=[_encoder_point()])
    # The real user shape repeats the pair inside the sequence; the outer
    # sequence loop stays at one.
    document["sequence_loop_count"] = 1
    assert runner.start(document, confirmed_exclusive_control=True)
    assert [action[0] for action in harness.actions] == ["move_counts"]
    return harness, runner


def _start_current_move(harness, runner, sequence, *, busy_before_ack):
    ticket = _MotionIdentity(sequence, 1, 0x03, 1)
    harness.motion_identity = ticket
    if busy_before_ack:
        harness.busy = True
        assert runner.on_service_busy(
            motion_identity=ticket, service_session=harness.session
        )

    token = harness.actions[-1][2]
    assert runner.on_action_finished(token, True, "FC16 response confirmed")
    if not busy_before_ack:
        harness.busy = True
        assert runner.on_service_busy(
            motion_identity=ticket, service_session=harness.session
        )
    return ticket


def _minimal_drive_state_panel(runner):
    set_text = lambda *_args: None
    return SimpleNamespace(
        _sequence_runner=runner,
        _home_offset_flow=None,
        _home_config_pending_axis=None,
        _pending_teach_drive_state=None,
        _last_snapshot=None,
        _drive_state_generation=0,
        _t=lambda key: key,
        _display_action_message=lambda message: message,
        command_status_label=SimpleNamespace(setText=set_text),
        arm_status_label=SimpleNamespace(setText=set_text),
        _control_lease_status=lambda _active: "test lease status",
        _update_drive_state_label=lambda: None,
        _cancel_home_offset_flow=lambda *_args, **_kwargs: None,
        _render_home_config=lambda: None,
        _set_controls_enabled=lambda *_args: None,
        _update_safety_buttons=lambda: None,
        _finish_teach_drive_request_if_confirmed=lambda: None,
        teach_drive_state_changed=SimpleNamespace(emit=lambda: None),
    )


def test_matching_done_keeps_ownership_until_delayed_service_idle_publication():
    harness, runner = _start_four_move_cycles()
    ticket = _MotionIdentity(42, 1, 0x03, 1)
    harness.motion_identity = ticket
    harness.busy = True
    token = harness.actions[0][2]
    assert runner.on_action_finished(token, True, "FC16 response confirmed")
    assert runner.on_service_busy(
        motion_identity=ticket, service_session=harness.session
    )

    _publish_motion(harness, accepted_sequence=42, motion_state=3)
    runner.tick()
    assert runner.current_block_id == "repeated_move"
    assert runner.state == "running"

    # This is the GUI event-order gap: DONE was consumed, but the worker's
    # busy=False publication has not reached the panel yet.
    runner.tick()

    assert runner.state == "running"
    assert runner.current_block_id == "repeated_move"
    assert [action[0] for action in harness.actions].count("stop") == 0

    harness.busy = False
    assert runner.on_service_idle(
        "done", motion_identity=ticket, service_session=harness.session
    )
    assert runner.current_block_id == "repeated_move"
    assert len(harness.actions) == 1  # The event callback never dispatches.
    runner.tick()
    assert runner.current_block_id == "cycle_delay"
    assert len(harness.actions) == 1


def test_busy_after_early_idle_invalidates_idle_until_new_idle_publication():
    harness, runner = _start_four_move_cycles()
    ticket = _start_current_move(harness, runner, 42, busy_before_ack=True)

    harness.busy = False
    assert runner.on_service_idle(
        "done", motion_identity=ticket, service_session=harness.session
    )
    harness.busy = True
    assert runner.on_service_busy(
        motion_identity=ticket, service_session=harness.session
    )

    _publish_motion(harness, accepted_sequence=42, motion_state=3)
    runner.tick()
    assert runner.state == "running"
    assert runner.current_block_id == "repeated_move"
    assert len(harness.actions) == 1
    assert [action[0] for action in harness.actions].count("stop") == 0

    harness.busy = False
    assert runner.on_service_idle(
        "done", motion_identity=ticket, service_session=harness.session
    )
    runner.tick()
    assert runner.state == "running"
    assert runner.current_block_id == "cycle_delay"
    assert len(harness.actions) == 1


@pytest.mark.parametrize(
    "enabled,busy,status,expected_event",
    [
        (True, False, "done", "idle"),
        (True, False, "idle", None),
        (True, True, "done", "busy"),
        (False, False, "done", "fault"),
    ],
)
def test_panel_forwards_only_enabled_idle_done_as_idle_witness(
    enabled, busy, status, expected_event
):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    class _Recorder:
        state = "running"

        def __init__(self):
            self.events = []

        def on_service_idle(self, command_status, **metadata):
            self.events.append(("idle", command_status, metadata))

        def on_service_busy(self, **metadata):
            self.events.append(("busy", metadata))

        def on_service_fault(self, message):
            self.events.append(("fault", message))

    runner = _Recorder()
    panel = _minimal_drive_state_panel(runner)
    identity = _MotionIdentity(42, 1, 0x03, 1)
    session = (object(), 1)

    DirectPsocPanel._on_drive_state(
        panel,
        enabled,
        busy,
        status,
        motion_identity=identity,
        service_session=session,
    )

    if expected_event == "idle":
        assert runner.events == [
            (
                "idle",
                "done",
                {"motion_identity": identity, "service_session": session},
            )
        ]
    elif expected_event == "busy":
        assert runner.events == [
            ("busy", {"motion_identity": identity, "service_session": session})
        ]
    elif expected_event == "fault":
        assert len(runner.events) == 1
        assert runner.events[0][0] == "fault"
    else:
        assert runner.events == []


def test_panel_missing_busy_metadata_fails_closed_for_real_runner():
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    harness, runner = _start_four_move_cycles()
    _start_current_move(harness, runner, 42, busy_before_ack=True)
    panel = _minimal_drive_state_panel(runner)

    DirectPsocPanel._on_drive_state(panel, True, True, "executing")

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_worker_publishes_motion_identity_and_session_captured_at_emission():
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    worker = _DirectPsocWorker(lambda: None, lambda: None)
    publications = []
    worker.drive_state_changed.connect(lambda *args: publications.append(args))
    first_ticket = _MotionIdentity(42, 1, 0x03, 1)
    service = SimpleNamespace(active_motion_identity=first_ticket)
    worker._client_session = 17

    worker._emit_drive_state(service, (True, False, "done"))
    service.active_motion_identity = _MotionIdentity(43, 1, 0x03, 1)
    worker._client_session = 18

    assert publications == [
        (True, False, "done", first_ticket, (id(worker), 17))
    ]


@pytest.mark.parametrize("busy_before_ack", [True, False], ids=["pre-ack", "post-ack"])
@pytest.mark.parametrize("idle_before_done", [True, False], ids=["idle-first", "done-first"])
def test_four_same_id_move_cycles_wait_for_correlated_idle(
    busy_before_ack, idle_before_done
):
    harness, runner = _start_four_move_cycles()

    for index in range(4):
        sequence = 42 + index
        ticket = _start_current_move(
            harness, runner, sequence, busy_before_ack=busy_before_ack
        )
        if idle_before_done:
            harness.busy = False
            assert runner.on_service_idle(
                "done", motion_identity=ticket, service_session=harness.session
            )
            assert runner.current_block_id == "repeated_move"
            assert len(harness.actions) == index + 1

        _publish_motion(harness, accepted_sequence=sequence, motion_state=3)
        runner.tick()

        if not idle_before_done:
            assert runner.state == "running"
            assert runner.current_block_id == "repeated_move"
            assert len(harness.actions) == index + 1
            harness.busy = False
            assert runner.on_service_idle(
                "done", motion_identity=ticket, service_session=harness.session
            )
            runner.tick()

        assert runner.state == "running"
        assert runner.current_block_id == "cycle_delay"
        assert len(harness.actions) == index + 1
        harness.now += 0.002
        runner.tick()  # Finish this occurrence's wait and load the next leaf.
        if index < 3:
            assert runner.current_block_id == "repeated_move"
            assert len(harness.actions) == index + 2

    assert runner.state == "completed"
    assert [action[0] for action in harness.actions] == ["move_counts"] * 4
    assert [action[2] for action in harness.actions] == [
        "direct-sequence:1:action:1",
        "direct-sequence:1:action:2",
        "direct-sequence:1:action:3",
        "direct-sequence:1:action:4",
    ]
    assert [action[0] for action in harness.actions].count("stop") == 0
    assert harness.statuses[-1].completed_blocks == 8


@pytest.mark.parametrize("busy_before_ack", [True, False], ids=["pre-ack", "post-ack"])
@pytest.mark.parametrize("idle_before_done", [True, False], ids=["idle-first", "done-first"])
def test_inner_repeat_four_move_home_p1_pairs_hold_each_move_for_matching_idle(
    busy_before_ack, idle_before_done
):
    harness, runner = _start_inner_repeat_move_pair()
    expected_move_ids = ["MoveHome", "MoveP1"] * 4
    expected_wait_ids = ["wait_after_home", "wait_after_p1"] * 4

    for index, (move_id, wait_id) in enumerate(
        zip(expected_move_ids, expected_wait_ids, strict=True)
    ):
        sequence = 42 + index
        assert runner.current_block_id == move_id
        ticket = _start_current_move(
            harness, runner, sequence, busy_before_ack=busy_before_ack
        )
        if idle_before_done:
            harness.busy = False
            assert runner.on_service_idle(
                "done", motion_identity=ticket, service_session=harness.session
            )

        _publish_motion(harness, accepted_sequence=sequence, motion_state=3)
        runner.tick()

        if not idle_before_done:
            assert runner.state == "running"
            assert runner.current_block_id == move_id
            assert len(harness.actions) == index + 1
            harness.busy = False
            assert runner.on_service_idle(
                "done", motion_identity=ticket, service_session=harness.session
            )
            runner.tick()

        assert runner.state == "running"
        assert runner.current_block_id == wait_id
        assert len(harness.actions) == index + 1
        harness.now += 0.002
        runner.tick()

        if index < 7:
            assert runner.state == "running"
            assert runner.current_block_id == expected_move_ids[index + 1]
            assert len(harness.actions) == index + 2

    assert runner.state == "completed"
    assert [action[0] for action in harness.actions] == ["move_counts"] * 8
    assert harness.statuses[-1].completed_blocks == 16
    assert harness.statuses[-1].total_blocks == 16
    assert [action[0] for action in harness.actions].count("stop") == 0


def test_stale_idle_from_previous_same_id_occurrence_cannot_release_next_move():
    harness, runner = _start_four_move_cycles()
    previous = _start_current_move(harness, runner, 42, busy_before_ack=True)
    _publish_motion(harness, accepted_sequence=42, motion_state=3)
    runner.tick()
    assert runner.current_block_id == "repeated_move"

    harness.busy = False
    assert runner.on_service_idle(
        "done", motion_identity=previous, service_session=harness.session
    )
    runner.tick()
    harness.now += 0.002
    runner.tick()
    assert len(harness.actions) == 2

    current = _MotionIdentity(43, 1, 0x03, 1)
    harness.motion_identity = current
    harness.busy = True
    assert runner.on_service_busy(
        motion_identity=current, service_session=harness.session
    )
    assert runner.on_action_finished(harness.actions[-1][2], True, "FC16 response confirmed")

    # This delayed event carries the first occurrence's identity even though
    # the repeated block ID is now executing for a later controller sequence.
    harness.busy = False
    assert not runner.on_service_idle(
        "done", motion_identity=previous, service_session=harness.session
    )
    _publish_motion(harness, accepted_sequence=43, motion_state=3)
    runner.tick()

    assert runner.state == "running"
    assert runner.current_block_id == "repeated_move"
    assert len(harness.actions) == 2
    assert [action[0] for action in harness.actions].count("stop") == 0


@pytest.mark.parametrize(
    "failure", ["foreign_busy", "settle_timeout", "stale", "fault"]
)
def test_settling_failure_uses_existing_single_stop_path(failure):
    harness, runner = _start_four_move_cycles()
    ticket = _start_current_move(harness, runner, 42, busy_before_ack=True)
    _publish_motion(harness, accepted_sequence=42, motion_state=3)
    runner.tick()

    if failure == "foreign_busy":
        foreign = _MotionIdentity(43, 1, 0x03, 1)
        assert not runner.on_service_busy(
            motion_identity=foreign, service_session=harness.session
        )
    elif failure == "settle_timeout":
        # Keep the safety snapshot fresh while the exact idle publication is
        # withheld, so this exercises the distinct bounded settle timeout.
        for _ in range(5):
            harness.now += 0.4
            harness.snapshot = type(harness.snapshot)(harness.now)
            runner.tick()
        assert "completed move block" in runner._abort_reason
        assert "next block cycle_delay" in runner._abort_reason
    elif failure == "stale":
        # The runner must continue rechecking the safety precondition while
        # waiting for idle; settling never licenses stale feedback.
        harness.precondition_error = "fresh feedback is stale"
        runner.tick()
    else:
        runner.on_service_fault("Direct service entered fault")

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1
    runner.tick()
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_idle_from_old_session_is_ignored_and_session_change_still_fails_closed():
    harness, runner = _start_four_move_cycles()
    ticket = _start_current_move(harness, runner, 42, busy_before_ack=True)
    _publish_motion(harness, accepted_sequence=42, motion_state=3)
    runner.tick()

    old_session = (harness.session[0], 0)
    assert not runner.on_service_idle(
        "done", motion_identity=ticket, service_session=old_session
    )
    assert runner.state == "running"
    assert len(harness.actions) == 1

    harness.session = (harness.session[0], 2)
    runner.tick()
    assert runner.state == "unresolved"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 0
