from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner


def _document(blocks, *, tools=(), points=(), simulation_only=False, mode="direct_psoc"):
    value = {
        "schema_version": 1,
        "document_id": "direct_sequence_test",
        "name": "Direct sequence test",
        "revision": 1,
        "simulation_only": simulation_only,
        "machine_binding": {
            "machine_id": "unit100",
            "calibration_fingerprint": "00000000",
            "tool_fingerprint": "00000000",
            "verified_at": "2026-10-12T00:00:00Z",
        },
        "points": list(points),
        "tools": list(tools),
        "blocks": list(blocks),
    }
    if mode is not None:
        value["execution_mode"] = mode
    return value


def _do(node_id="do_1", channel=1, value=True, timeout_ms=1000):
    return {
        "id": node_id,
        "type": "set_do",
        "channel": channel,
        "value": value,
        "timeout_ms": timeout_ms,
    }


def _do_group(node_id="do_group", channels=(1, 2), value=True, timeout_ms=1000):
    return {
        "id": node_id,
        "type": "set_do_group",
        "channels": list(channels),
        "value": value,
        "timeout_ms": timeout_ms,
    }


def _encoder_point(counts=(100, 200, 300)):
    return {
        "id": "encoder_target",
        "name": "Encoder target",
        "encoder_counts": list(counts),
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }


def _move(kind="move_xy_counts", *, timeout_ms=1000):
    return {
        "id": "move",
        "type": kind,
        "point_id": "encoder_target",
        "speed_rpm": 120,
        "acceleration": 10,
        "timeout_ms": timeout_ms,
    }


class _Quality:
    available = True
    valid = True
    stale = False
    fresh = True
    sample_age_ms = 0


@dataclass
class _Snapshot:
    received_monotonic_s: float
    digital_inputs: int = 0
    map_supported: bool = True
    quality_valid: bool = True
    gateway_status: int = 0x0080

    @property
    def digital_input_quality(self):
        return _Quality() if self.quality_valid else _BadQuality()

    @property
    def input_word_received_monotonic_s(self):
        return (self.received_monotonic_s,) * 125

    def received_fresh(self, now, *, max_age_ms=700):
        return 0 <= (now - self.received_monotonic_s) * 1000 < max_age_ms

    def input_word_fresh(self, offset, now, max_age_ms=700):
        return offset in (4, 71, 80, 81, 90) and self.received_fresh(now, max_age_ms=max_age_ms)

    def effective_source_age_ms(self, offset, now):
        return int((now - self.received_monotonic_s) * 1000)


class _BadQuality:
    available = True
    valid = False
    stale = False
    fresh = False
    sample_age_ms = 0


@dataclass(frozen=True)
class _MotionIdentity:
    sequence: int
    command_code: int
    axis_mask: int
    session_generation: int


@dataclass
class _MotionSnapshot:
    received_monotonic_s: float
    accepted_sequence: int = 42
    active_command: int = 1
    motion_state: int = 3
    motion_fault: int = 0
    online_mask: int = 0b111
    axis_status: tuple[int, int, int] = (1, 1, 1)
    actual_counts: tuple[int, int, int] = (100, 200, 300)
    map_supported: bool = True
    input_word_received_monotonic_s: tuple[float | None, ...] = ()
    source_age_ms: dict[int, int] = field(default_factory=dict)

    def __post_init__(self):
        if not self.input_word_received_monotonic_s:
            self.input_word_received_monotonic_s = (self.received_monotonic_s,) * 125

    def input_word_fresh(self, offset, now, *, max_age_ms=700):
        received = self.input_word_received_monotonic_s[offset]
        return received is not None and 0 <= (now - received) * 1000 < max_age_ms

    def effective_source_age_ms(self, offset, now):
        received = self.input_word_received_monotonic_s[offset]
        if received is None:
            return None
        age = self.source_age_ms.get(offset, 0)
        if age == 0xFFFF:
            return None
        return age + int((now - received) * 1000)

    def axis_status_fresh(self, axis, now):
        age = self.effective_source_age_ms(91 + axis, now)
        return bool(
            self.map_supported
            and self.input_word_fresh(80, now)
            and self.input_word_fresh(99, now)
            and self.input_word_fresh(106 + axis, now)
            and age is not None
            and age < 700
        )

    def motion_fresh(self, axis, now):
        age = self.effective_source_age_ms(120, now)
        return bool(
            self.map_supported
            and all(self.input_word_fresh(offset, now) for offset in range(100, 106))
            and self.input_word_fresh(99, now)
            and age is not None
            and age < 700
            and self.axis_status_fresh(axis, now)
            and self.online_mask & (1 << axis)
        )


class _Harness:
    def __init__(self):
        self.now = 10.0
        self.snapshot = _Snapshot(self.now)
        self.actions = []
        self.statuses = []
        self.connected = True
        self.armed = True
        self.session = (object(), 1)
        self.motion_identity = None
        self.precondition_error = None
        self.reject_next = False

    def queue(self, kind, *args, token=""):
        if self.reject_next:
            self.reject_next = False
            return False
        self.actions.append((kind, args, token))
        return True

    def precondition(self, *, for_pending=False):
        del for_pending
        return self.precondition_error

    def runner(self):
        return DirectPsocSequenceRunner(
            queue_action=self.queue,
            snapshot_supplier=lambda: self.snapshot,
            precondition=self.precondition,
            stop_allowed=lambda: self.connected and self.armed,
            disarm_allowed=lambda: self.connected and self.session is not None,
            session_supplier=lambda: self.session if self.connected else None,
            motion_identity_supplier=lambda: self.motion_identity,
            armed_supplier=lambda: self.armed,
            monotonic=lambda: self.now,
            status_changed=self.statuses.append,
        )

    def complete_last(self, runner, *, ok=True, message="write confirmed"):
        kind, _args, token = self.actions[-1]
        runner.on_action_finished(token, ok, message)
        runner.tick()
        return kind


def test_start_requires_exclusive_confirmation_fresh_gate_and_non_simulation_document():
    harness = _Harness()
    runner = harness.runner()

    assert not runner.start(_document([_do()]), confirmed_exclusive_control=False)
    assert harness.actions == []
    assert "other command producers" in harness.statuses[-1].message.lower()

    harness.precondition_error = "PSoC service is not armed"
    assert not runner.start(_document([_do()]), confirmed_exclusive_control=True)
    assert harness.actions == []
    assert "not armed" in harness.statuses[-1].message.lower()

    harness.precondition_error = None
    assert not runner.start(
        _document([_do()], simulation_only=True), confirmed_exclusive_control=True
    )
    assert harness.actions == []
    assert "simulation-only" in harness.statuses[-1].message.lower()


def test_start_allows_explicitly_enabled_direct_io_without_codesys_binding():
    harness = _Harness()
    runner = harness.runner()
    document = _document([_do()])
    document["machine_binding"] = None

    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.actions[0][:2] == ("write_do", (0, True))


@pytest.mark.parametrize("channel", range(1, 5))
def test_damaged_do_is_rejected_before_any_action(channel):
    harness = _Harness()
    runner = harness.runner()
    runner.set_damaged_do_channels((channel,))

    assert not runner.start(
        _document([_do(channel=channel)]), confirmed_exclusive_control=True
    )
    assert harness.actions == []
    assert "damaged" in harness.statuses[-1].message.lower()


@pytest.mark.parametrize("channel", range(5, 17))
def test_unavailable_do_is_rejected_before_any_action(channel):
    harness = _Harness()
    runner = harness.runner()

    assert not runner.start(
        _document([_do(channel=channel)]), confirmed_exclusive_control=True
    )
    assert harness.actions == []
    assert "unavailable" in harness.statuses[-1].message.lower()


@pytest.mark.parametrize("channel", [0, -1], ids=["below-minimum", "negative"])
def test_nonpositive_do_is_rejected_before_any_action(channel):
    harness = _Harness()
    runner = harness.runner()

    assert not runner.start(
        _document([_do(channel=channel)]), confirmed_exclusive_control=True
    )
    assert harness.actions == []


@pytest.mark.parametrize("unsupported", [
    {"id": "ao", "type": "set_ao", "channel": 1, "value": 1000, "timeout_ms": 1000},
    {"id": "wait_di", "type": "wait_di", "channel": 2, "expected": True,
     "stable_ms": 0, "timeout_ms": 1000},
    {"id": "vacuum", "type": "vacuum", "tool_id": "vacuum_tool",
     "enabled": True, "timeout_ms": 1000},
    {"id": "move_z", "type": "move_z", "z_mm": 0, "speed_rpm": 1,
     "acceleration": 1, "timeout_ms": 1000},
    {"id": "vacuum_cycle", "type": "vacuum_cycle", "action": "release",
     "suction_ms": 100},
])
def test_unsupported_direct_blocks_are_rejected_before_first_write(unsupported):
    harness = _Harness()
    runner = harness.runner()

    assert not runner.start(
        _document([_do(), unsupported]), confirmed_exclusive_control=True
    )
    assert harness.actions == []


def test_default_codesys_mode_is_not_accepted_by_direct_runner():
    harness = _Harness()
    runner = harness.runner()

    assert not runner.start(
        _document([_do()], mode=None), confirmed_exclusive_control=True
    )
    assert harness.actions == []
    assert "codesys" in harness.statuses[-1].message.lower()


def test_action_advances_only_for_exact_matching_token_and_maps_one_based_channels():
    harness = _Harness()
    runner = harness.runner()
    document = _document([
        _do(channel=1),
        _do_group("do_group_2", channels=(2, 4), value=False),
    ])

    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.actions[0][:2] == ("write_do", (0, True))
    first_token = harness.actions[0][2]

    runner.on_action_finished("direct-sequence:stale:action:1", True, "DO written")
    runner.tick()
    assert len(harness.actions) == 1

    runner.on_action_finished(first_token, True, "DO written")
    runner.tick()
    assert harness.actions[1][:2] == ("write_do_group", ((1, 3), False))
    runner.on_action_finished(harness.actions[1][2], True, "AO written")
    runner.tick()

    assert runner.state == "completed"
    assert harness.statuses[-1].completed_blocks == 2
    assert "do not prove" in harness.statuses[-1].message.lower()


def test_wait_time_is_nonblocking_and_finishes_after_timer_deadline():
    harness = _Harness()
    runner = harness.runner()
    wait = {"id": "wait", "type": "wait_time", "duration_ms": 100}

    assert runner.start(_document([wait, _do()]), confirmed_exclusive_control=True)
    assert harness.actions == []
    harness.now += 0.099
    runner.tick()
    assert harness.actions == []
    harness.now += 0.001
    runner.tick()
    assert harness.actions[0][:2] == ("write_do", (0, True))


def test_grouped_do_repeat_and_delay_replays_for_each_root_cycle():
    harness = _Harness()
    runner = harness.runner()
    delay_and_off = {
        "id": "off_twice",
        "type": "repeat",
        "count": 2,
        "children": [
            {"id": "delay", "type": "wait_time", "duration_ms": 1},
            _do_group("off", channels=(1, 2), value=False),
        ],
    }
    document = _document([_do_group("on", channels=(1, 2), value=True), delay_and_off])
    document["sequence_loop_count"] = 2

    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.actions[0][:2] == ("write_do_group", ((0, 1), True))
    assert harness.statuses[-1].total_blocks == 10
    assert "cycle 1 of 2" in harness.statuses[-1].message.lower()

    observed = []
    processed_actions = 0
    while runner.active and len(observed) < 10:
        if len(harness.actions) > processed_actions:
            kind, args, token = harness.actions[processed_actions]
            processed_actions += 1
            observed.append((kind, args))
            runner.on_action_finished(token, True, "group write confirmed")
            runner.tick()
        else:
            harness.now += 0.001
            runner.tick()

    assert observed == [
        ("write_do_group", ((0, 1), True)),
        ("write_do_group", ((0, 1), False)),
        ("write_do_group", ((0, 1), False)),
        ("write_do_group", ((0, 1), True)),
        ("write_do_group", ((0, 1), False)),
        ("write_do_group", ((0, 1), False)),
    ]
    assert runner.state == "completed"
    assert harness.statuses[-1].completed_blocks == 10
    assert harness.statuses[-1].total_blocks == 10
    assert "cycle 2 of 2" in harness.statuses[-1].message.lower()


def test_finite_cycle_total_uses_bounded_counting_not_expansion():
    harness = _Harness()
    runner = harness.runner()
    child = _do()
    for depth in range(4):
        child = {
            "id": f"repeat_{depth}",
            "type": "repeat",
            "count": 100,
            "children": [child],
        }
    document = _document([child])
    document["sequence_loop_count"] = 1000

    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.statuses[-1].total_blocks == 1000 * (100 ** 4)
    assert len(harness.actions) == 1


def test_continuous_root_loop_is_fair_and_operator_stop_preempts_it():
    harness = _Harness()
    runner = harness.runner()
    document = _document([
        {"id": "tiny_delay", "type": "wait_time", "duration_ms": 1},
        _do_group("do", channels=(1, 2), value=True),
    ])
    document["sequence_loop_count"] = 0

    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.statuses[-1].total_blocks == 0
    assert "cycle 1" in harness.statuses[-1].message.lower()

    for _ in range(8):
        harness.now += 0.001
        runner.tick()
        if harness.actions and harness.actions[-1][0] == "write_do_group":
            token = harness.actions[-1][2]
            runner.on_action_finished(token, True, "group write confirmed")
            runner.tick()

    assert runner.state == "running"
    assert any("cycle 2" in status.message.lower() for status in harness.statuses)
    assert runner.request_stop()
    stop_token = harness.actions[-1][2]
    assert harness.actions[-1][0] == "stop"
    assert runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = harness.actions[-1][2]
    assert harness.actions[-1][0] == "disarm"
    assert runner.on_action_finished(disarm_token, True, "disarmed")
    runner.tick()

    action_count = len(harness.actions)
    assert runner.state == "stopped"
    assert not runner.active
    runner.tick()
    assert len(harness.actions) == action_count


def test_grouped_do_uses_exact_action_timeout_and_ignores_late_confirmation():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(
        _document([_do_group(timeout_ms=100)]), confirmed_exclusive_control=True
    )
    group_token = harness.actions[0][2]

    harness.now += 0.101
    runner.tick()
    assert harness.actions[-1][0] == "stop"
    assert not runner.on_action_finished(group_token, True, "late group echo")
    assert [action[0] for action in harness.actions].count("write_do_group") == 1

    stop_token = harness.actions[-1][2]
    runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = harness.actions[-1][2]
    runner.on_action_finished(disarm_token, True, "disarmed")
    runner.tick()
    assert runner.state == "failed"
    assert [action[0] for action in harness.actions].count("write_do_group") == 1


def test_pending_group_keeps_safety_precondition_checks_enabled():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do_group(), _do("later")]),
                        confirmed_exclusive_control=True)
    token = harness.actions[0][2]

    harness.precondition_error = "fresh supported map is unavailable"
    runner.tick()
    assert runner.state == "stopping"
    assert harness.actions[-1][0] == "stop"
    assert not runner.on_action_finished(token, True, "late group echo")
    assert [action[0] for action in harness.actions].count("write_do") == 0


def test_nested_repeat_traverses_children_in_order_with_schema_bounded_counts():
    harness = _Harness()
    runner = harness.runner()
    inner = {"id": "inner", "type": "repeat", "count": 2,
             "children": [_do_group("group_inner", channels=(2, 4))]}
    outer = {"id": "outer", "type": "repeat", "count": 2,
             "children": [_do(), inner]}

    assert runner.start(_document([outer]), confirmed_exclusive_control=True)
    observed = []
    while runner.active and len(observed) < 10:
        kind, args, token = harness.actions[-1]
        observed.append((kind, args))
        runner.on_action_finished(token, True, "Modbus write confirmed")
        runner.tick()

    assert observed == [
        ("write_do", (0, True)),
        ("write_do_group", ((1, 3), True)),
        ("write_do_group", ((1, 3), True)),
        ("write_do", (0, True)),
        ("write_do_group", ((1, 3), True)),
        ("write_do_group", ((1, 3), True)),
    ]
    assert runner.state == "completed"
    assert harness.statuses[-1].completed_blocks == 6


def test_queue_rejection_action_failure_timeout_and_session_loss_stop_once():
    harness = _Harness()
    runner = harness.runner()
    harness.reject_next = True
    assert not runner.start(_document([_do()]), confirmed_exclusive_control=True)
    assert [item[0] for item in harness.actions] == ["stop"]

    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do(timeout_ms=100)]), confirmed_exclusive_control=True)
    first_token = harness.actions[0][2]
    harness.now += 0.101
    runner.tick()
    runner.on_action_finished(first_token, True, "late echo")
    harness.now += 5
    runner.tick()
    assert [item[0] for item in harness.actions].count("stop") == 1
    assert runner.state == "unresolved"
    assert "unknown" in harness.statuses[-1].message.lower()


def test_exact_relay_rejection_waits_without_dispatch_until_operator_resumes_same_do():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    first_kind, first_args, first_token = harness.actions[0]

    assert runner.on_action_finished(
        first_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    assert runner.state == "running"
    assert runner.active
    assert runner.relay_recovery_pending
    assert [action[0] for action in harness.actions] == ["write_do"]
    assert runner.current_block_id == "do_1"
    assert harness.statuses[-1].current_block_id == "do_1"
    assert harness.statuses[-1].completed_blocks == 0
    assert "LAN RELAY RECOVERY:" in harness.statuses[-1].message

    # A newly ready bit never causes an automatic resend.
    harness.snapshot.gateway_status = 0x0080
    runner.tick()
    assert [action[0] for action in harness.actions] == ["write_do"]

    assert runner.resume_relay_recovery()
    assert not runner.relay_recovery_pending
    assert [action[0] for action in harness.actions] == ["write_do", "write_do"]
    resumed_kind, resumed_args, resumed_token = harness.actions[-1]
    assert (resumed_kind, resumed_args) == (first_kind, first_args)
    assert resumed_token != first_token
    assert runner.current_block_id == "do_1"
    assert harness.statuses[-1].completed_blocks == 0

    assert runner.on_action_finished(resumed_token, True, "write confirmed")
    runner.tick()
    assert runner.state == "completed"
    assert harness.statuses[-1].completed_blocks == 1


@pytest.mark.parametrize(
    "message",
    [
        "LAN relay synchronization status IR81.7 is stale or unavailable",
        "transport uncertain",
        "Timed out waiting for the DO write response",
        "LAN relay is not synchronized (IR81.7); DO command is blocked ",
    ],
)
def test_ambiguous_or_stale_do_failure_does_not_enter_relay_recovery(message: str):
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]

    assert runner.on_action_finished(action_token, False, message)

    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_relay_recovery_requires_fresh_ready_snapshot_and_never_resumes_after_expiry():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]
    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    harness.snapshot.gateway_status = 0
    assert not runner.resume_relay_recovery()
    assert runner.relay_recovery_pending
    assert [action[0] for action in harness.actions].count("write_do") == 1

    # Missing/stale status is not treated as a ready relay.
    harness.snapshot.received_monotonic_s = harness.now - 1.0
    harness.snapshot.gateway_status = 0x0080
    assert not runner.resume_relay_recovery()
    assert runner.relay_recovery_pending
    assert [action[0] for action in harness.actions].count("write_do") == 1

    harness.now += 120.0
    harness.snapshot.received_monotonic_s = harness.now
    assert not runner.resume_relay_recovery()
    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_late_exact_relay_failure_after_do_timeout_is_not_recoverable():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(
        _document([_do(timeout_ms=100)]), confirmed_exclusive_control=True
    )
    action_token = harness.actions[0][2]
    harness.now += 0.1

    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_runner_tick_aborts_after_relay_recovery_deadline():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]
    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    harness.now += 120.0
    runner.tick()

    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_hosted_direct_child_does_not_enter_hidden_relay_recovery_wait():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    session = harness.session
    assert runner.start(
        _document([_do()]),
        confirmed_exclusive_control=True,
        expected_session=session,
        expected_connection_session=session,
    )
    action_token = harness.actions[0][2]

    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_grouped_do_recovery_requeues_same_group_once():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    assert runner.start(
        _document([_do_group(channels=(1, 3), value=False)]),
        confirmed_exclusive_control=True,
    )
    original_kind, original_args, action_token = harness.actions[0]
    assert original_kind == "write_do_group"
    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )
    harness.snapshot.gateway_status = 0x0080

    assert runner.resume_relay_recovery()

    assert [action[0] for action in harness.actions] == [
        "write_do_group",
        "write_do_group",
    ]
    assert harness.actions[-1][1] == original_args
    assert harness.actions[-1][2] != action_token
    assert harness.statuses[-1].completed_blocks == 0


def test_retried_do_cannot_enter_a_second_recovery_window():
    harness = _Harness()
    harness.snapshot.gateway_status = 0
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    first_token = harness.actions[0][2]
    assert runner.on_action_finished(
        first_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    harness.snapshot.gateway_status = 0x0080
    assert runner.resume_relay_recovery()
    retry_token = harness.actions[-1][2]
    assert runner.on_action_finished(
        retry_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    assert not runner.relay_recovery_pending
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("write_do") == 2
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_stop_or_session_change_cancels_pending_relay_recovery():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]
    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )

    assert runner.request_stop("Operator canceled relay recovery")
    assert not runner.relay_recovery_pending
    harness.snapshot.gateway_status = 0x0080
    assert not runner.resume_relay_recovery()
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1

    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]
    assert runner.on_action_finished(
        action_token,
        False,
        "LAN relay is not synchronized (IR81.7); DO command is blocked",
    )
    harness.session = (object(), 2)
    assert not runner.resume_relay_recovery()
    assert not runner.relay_recovery_pending
    assert runner.state == "unresolved"
    assert "unknown" in harness.statuses[-1].message.lower()
    assert [action[0] for action in harness.actions].count("write_do") == 1
    assert [action[0] for action in harness.actions].count("stop") == 0

    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]
    runner.on_action_finished(action_token, False, "transport uncertain")
    assert [item[0] for item in harness.actions].count("stop") == 1
    harness.connected = False
    harness.session = None
    runner.tick()
    assert [item[0] for item in harness.actions].count("stop") == 1
    assert runner.state == "unresolved"
    assert "unknown" in harness.statuses[-1].message.lower()


def test_unknown_stop_and_disarm_outcomes_remain_locked_and_are_never_retried():
    # STOP queue rejection.
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    harness.reject_next = True
    assert runner.request_stop()
    assert runner.state == "unresolved"

    # A later start is refused and does not issue another command.
    action_count = len(harness.actions)
    assert not runner.start(_document([_do("second")]), confirmed_exclusive_control=True)
    assert len(harness.actions) == action_count
    assert runner.active

    # Disarm queue rejection after a confirmed STOP is also unresolved.
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    assert runner.request_stop()
    stop_token = harness.actions[-1][2]
    harness.reject_next = True
    assert runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    assert runner.state == "unresolved"
    assert [item[0] for item in harness.actions].count("stop") == 1
    assert [item[0] for item in harness.actions].count("disarm") == 0


@pytest.mark.parametrize("rejection", ["precondition", "identity"])
def test_rejected_hosted_restart_preserves_confirmed_stop_and_prior_identity(
    rejection: str,
) -> None:
    harness = _Harness()
    runner = harness.runner()
    stopped_session = harness.session

    assert runner.start(
        _document([_do()]),
        confirmed_exclusive_control=True,
        expected_session=stopped_session,
        expected_connection_session=stopped_session,
    )
    assert runner.request_stop("confirmed prior stop")
    stop_token = harness.actions[-1][2]
    assert runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = harness.actions[-1][2]
    assert runner.on_action_finished(disarm_token, True, "service disarmed")
    runner.tick()
    assert runner.state == "stopped"
    assert runner.stop_terminal_confirmed

    if rejection == "precondition":
        harness.precondition_error = "fresh admission precondition unavailable"
    else:
        harness.session = (object(), 2)
    actions_before = list(harness.actions)

    assert not runner.start(
        _document([_do("newChild")]),
        confirmed_exclusive_control=True,
        expected_session=stopped_session,
        expected_connection_session=stopped_session,
    )

    assert runner.state == "stopped"
    assert runner.stop_terminal_confirmed
    assert runner._session is stopped_session
    assert runner._connection_session is stopped_session
    assert harness.actions == actions_before
    if rejection == "precondition":
        assert "precondition unavailable" in harness.statuses[-1].message
    else:
        assert "identities no longer match" in harness.statuses[-1].message


def test_rejected_hosted_admission_does_not_change_legacy_identity_mode():
    harness = _Harness()
    runner = harness.runner()
    stopped_session = harness.session

    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    assert runner._require_connection_session is False
    assert runner.request_stop("confirmed legacy stop")
    stop_token = harness.actions[-1][2]
    assert runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = harness.actions[-1][2]
    assert runner.on_action_finished(disarm_token, True, "service disarmed")
    runner.tick()
    assert runner.stop_terminal_confirmed

    harness.precondition_error = "hosted admission gate closed"
    assert not runner.start(
        _document([_do("newChild")]),
        confirmed_exclusive_control=True,
        expected_session=stopped_session,
        expected_connection_session=stopped_session,
    )

    assert runner.stop_terminal_confirmed
    assert runner._require_connection_session is False
    assert runner._session is stopped_session
    assert runner._connection_session is stopped_session


def test_transport_loss_and_failed_disarm_keep_sequence_unresolved():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    runner.on_transport_ending("Transport ended")
    assert runner.state == "unresolved"
    assert runner.active
    assert not runner.start(_document([_do("second")]), confirmed_exclusive_control=True)
    assert [item[0] for item in harness.actions].count("write_do") == 1

    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do()]), confirmed_exclusive_control=True)
    assert runner.request_stop()
    stop_token = harness.actions[-1][2]
    runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = harness.actions[-1][2]
    runner.on_action_finished(disarm_token, False, "disarm response lost")
    assert runner.state == "unresolved"
    assert runner.active
    assert not runner.start(_document([_do("second")]), confirmed_exclusive_control=True)


def test_stop_preempts_sequence_once_then_disarms_through_service_queue():
    harness = _Harness()
    runner = harness.runner()
    assert runner.start(_document([_do(), _do("later")]), confirmed_exclusive_control=True)
    action_token = harness.actions[0][2]

    assert runner.request_stop()
    assert [item[0] for item in harness.actions].count("stop") == 1
    runner.on_action_finished(action_token, False, "Canceled by STOP")
    stop_token = harness.actions[-1][2]
    runner.on_action_finished(stop_token, True, "STOP ALL")
    runner.tick()
    assert harness.actions[-1][0] == "disarm"
    disarm_token = harness.actions[-1][2]
    runner.on_action_finished(disarm_token, True, "disarmed")
    runner.tick()

    assert runner.state == "stopped"
    assert [item[0] for item in harness.actions].count("stop") == 1
    assert [item[0] for item in harness.actions].count("disarm") == 1


def _start_motion(harness, *, kind="move_xy_counts", timeout_ms=1000):
    axis_mask = 0x03 if kind == "move_xy_counts" else 0x04
    harness.snapshot = _MotionSnapshot(harness.now)
    harness.motion_identity = _MotionIdentity(41, 1, axis_mask, 1)
    runner = harness.runner()
    document = _document([_move(kind, timeout_ms=timeout_ms)], points=[_encoder_point()])
    assert runner.start(document, confirmed_exclusive_control=True)
    assert harness.actions[0][:2] == (
        "move_counts", (axis_mask, (100, 200, 300), 120, 10, timeout_ms)
    )
    return runner


def _ack_motion(harness, runner, *, sequence=42, command_code=1, axis_mask=0x03, generation=1):
    harness.motion_identity = _MotionIdentity(sequence, command_code, axis_mask, generation)
    token = harness.actions[-1][2]
    assert runner.on_action_finished(token, True, "FC16 response confirmed")


def _publish_motion(harness, **changes):
    harness.now += 0.001
    harness.snapshot = _MotionSnapshot(harness.now, **changes)


def test_motion_ack_does_not_complete_until_fresh_matching_done():
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)

    runner.tick()  # The pre-ACK snapshot cannot satisfy the motion ticket.
    assert runner.state == "running"
    _publish_motion(harness, motion_state=2)
    runner.tick()
    assert runner.state == "running"
    _publish_motion(harness, motion_state=3)
    runner.on_service_idle("done", motion_identity=harness.motion_identity,
                           service_session=harness.session)
    runner.tick()

    assert runner.state == "completed"
    assert [action[0] for action in harness.actions] == ["move_counts"]
    assert any(
        "fresh controller feedback confirmed sequence 42" in status.message.lower()
        for status in harness.statuses
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"accepted_sequence": 41},
        {"active_command": 2},
    ],
    ids=["wrong-sequence", "wrong-command"],
)
def test_motion_requires_matching_sequence_and_active_command(changes):
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)

    _publish_motion(harness, **changes)
    runner.tick()
    assert runner.state == "running"
    assert [action[0] for action in harness.actions] == ["move_counts"]

    _publish_motion(harness)
    runner.on_service_idle("done", motion_identity=harness.motion_identity,
                           service_session=harness.session)
    runner.tick()
    assert runner.state == "completed"


def test_z_motion_uses_z_mask_and_waits_through_wrong_sequence_and_command():
    harness = _Harness()
    runner = _start_motion(harness, kind="move_z_counts")
    _ack_motion(harness, runner, axis_mask=0x04)

    _publish_motion(harness, accepted_sequence=41)
    runner.tick()
    assert runner.state == "running"
    _publish_motion(harness, active_command=2)
    runner.tick()
    assert runner.state == "running"

    _publish_motion(harness)
    runner.on_service_idle("done", motion_identity=harness.motion_identity,
                           service_session=harness.session)
    runner.tick()
    assert runner.state == "completed"
    assert harness.actions[0][:2] == (
        "move_counts", (0x04, (100, 200, 300), 120, 10, 1000)
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sequence", 41),
        ("command_code", 2),
        ("axis_mask", 0x04),
        ("generation", 2),
    ],
    ids=["old-ticket", "wrong-command-ticket", "wrong-axis-ticket", "old-session-ticket"],
)
def test_motion_ack_requires_new_ticket_for_this_command_and_session(field, value):
    harness = _Harness()
    runner = _start_motion(harness)
    ticket = {"sequence": 42, "command_code": 1, "axis_mask": 0x03, "generation": 1}
    ticket[field] = value
    _ack_motion(harness, runner, **ticket)

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


@pytest.mark.parametrize(
    ("age_offset", "age_ms"),
    [(91, 700), (92, 900), (120, 700)],
    ids=["x-status-source-stale", "y-status-source-stale", "position-source-stale"],
)
def test_motion_rejects_stale_status_or_position_source_age_with_fresh_transport(
    age_offset, age_ms
):
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    _publish_motion(harness, source_age_ms={age_offset: age_ms})
    assert harness.snapshot.input_word_fresh(age_offset, harness.now)

    runner.tick()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_motion_rejects_axis_status_outside_unsigned_word_range():
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    _publish_motion(harness, axis_status=(0x10000, 1, 1))

    runner.tick()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_motion_requires_fresh_active_command_word_after_ack():
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    _publish_motion(harness)
    received = list(harness.snapshot.input_word_received_monotonic_s)
    received[113] = harness.now - 0.701
    harness.snapshot.input_word_received_monotonic_s = tuple(received)

    runner.tick()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_motion_session_change_and_controller_fault_stop_without_advancing():
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    harness.session = (harness.session[0], 2)
    runner.tick()
    assert runner.state == "unresolved"
    assert [action[0] for action in harness.actions].count("move_counts") == 1

    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    _publish_motion(harness, motion_fault=1)
    runner.tick()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("stop") == 1


def test_motion_timeout_and_operator_stop_preempt_pending_done():
    harness = _Harness()
    runner = _start_motion(harness, timeout_ms=100)
    _ack_motion(harness, runner)
    harness.now += 0.101
    _publish_motion(harness)
    runner.tick()
    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("stop") == 1

    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    old_token = harness.actions[0][2]
    assert runner.request_stop()
    assert not runner.on_action_finished(old_token, True, "late motion ACK")
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1
