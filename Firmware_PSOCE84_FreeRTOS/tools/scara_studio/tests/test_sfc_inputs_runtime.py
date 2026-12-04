"""Offline contract tests for SFC DI admission and runtime progression."""

from __future__ import annotations

import json

import pytest

from scara_studio.sfc.contract import SFCChart, loads_chart
from scara_studio.sfc.events import ActionResult, RuntimeEventKind, RuntimeState
from scara_studio.sfc.inputs import DIObservation, InputTracker, ObservationStatus
from scara_studio.sfc.predicates import PredicateState
from scara_studio.sfc.runtime import SfcRuntime


SESSION_ID = "test-session"
MAP_VERSION = 8
LEGACY_MAP_VERSION = 7


def _transition(
    transition_id: str,
    from_step: str,
    to_step: str,
    guard: dict[str, object],
    *,
    stable_ms: int = 0,
    wait_timeout_ms: int = 100,
    priority: int = 0,
) -> dict[str, object]:
    return {
        "id": transition_id,
        "from": from_step,
        "to": to_step,
        "guard": guard,
        "stable_ms": stable_ms,
        "wait_timeout_ms": wait_timeout_ms,
        "priority": priority,
    }


def _chart_mapping(
    *,
    guard: dict[str, object] | None = None,
    stable_ms: int = 0,
    wait_timeout_ms: int = 100,
    step_timeout_ms: int = 500,
    initial_actions: tuple[dict[str, object], ...] = (),
    two_transitions: bool = False,
) -> dict[str, object]:
    if guard is None:
        guard = {"kind": "always"}
    transitions = [
        _transition("transition-ab", "step-a", "step-b", guard,
                    stable_ms=stable_ms, wait_timeout_ms=wait_timeout_ms),
    ]
    if two_transitions:
        transitions.append(
            _transition("transition-bc", "step-b", "step-c", guard,
                        stable_ms=stable_ms, wait_timeout_ms=wait_timeout_ms)
        )
    steps = [
        {
            "id": "step-a",
            "name": "First Step",
            "entry_actions": list(initial_actions),
            "step_timeout_ms": step_timeout_ms,
        },
        {"id": "step-b", "name": "Second Step", "entry_actions": [], "step_timeout_ms": step_timeout_ms},
        {"id": "step-c", "name": "Terminal Step", "entry_actions": [], "step_timeout_ms": step_timeout_ms},
    ]
    return {
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "test-chart",
        "name": "Offline Runtime Test",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "step-a",
        "points": [],
        "tools": [],
        "steps": steps,
        "transitions": transitions,
    }


def _runtime(mapping: dict[str, object], *, max_age_ms: int = 700, max_gap_ms: int = 250) -> SfcRuntime:
    return SfcRuntime(
        SFCChart.from_mapping(mapping),
        session_id=SESSION_ID,
        expected_map_version=MAP_VERSION,
        max_age_ms=max_age_ms,
        max_gap_ms=max_gap_ms,
    )


def _observation(
    sequence: int,
    source_timestamp_ms: int,
    received_at_ms: int,
    *,
    image: int = 0,
    session_id: str = SESSION_ID,
    boot_epoch: str = "test-boot",
    valid: bool = True,
    source_age_ms: int = 0,
    map_version: int = MAP_VERSION,
) -> DIObservation:
    return DIObservation(
        session_id=session_id,
        boot_epoch=boot_epoch,
        sample_sequence=sequence,
        source_timestamp_ms=source_timestamp_ms,
        image=image,
        valid=valid,
        source_age_ms=source_age_ms,
        received_at_ms=received_at_ms,
        map_version=map_version,
    )


def _transition_status(snapshot, transition_id: str = "transition-ab"):
    return next(status for status in snapshot.transitions if status.transition_id == transition_id)


def _last_dispatched_ticket(snapshot):
    return next(
        event.action_ticket
        for event in reversed(snapshot.events)
        if event.kind is RuntimeEventKind.ACTION_DISPATCHED
    )


def _motion_action(action_id: str) -> dict[str, object]:
    return {
        "id": action_id,
        "type": "move_z",
        "z_mm": 10.0,
        "speed_rpm": 100,
        "acceleration": 10,
        "timeout_ms": 200,
    }


def _set_do_action(action_id: str, channel: int) -> dict[str, object]:
    return {
        "id": action_id,
        "type": "set_do",
        "channel": channel,
        "value": True,
        "timeout_ms": 200,
    }


def test_chart_loader_rejects_unknown_schema_fields() -> None:
    mapping = _chart_mapping()
    mapping["unrecognized"] = True

    with pytest.raises(ValueError, match=r"chart has unknown field\(s\): unrecognized"):
        loads_chart(json.dumps(mapping))


def test_chart_loader_rejects_transition_links_to_unknown_steps() -> None:
    mapping = _chart_mapping()
    mapping["transitions"][0]["from"] = "missing-step"

    with pytest.raises(ValueError, match="references an unknown Step"):
        SFCChart.from_mapping(mapping)


@pytest.mark.parametrize("channel", [0, 17], ids=["below-minimum", "above-maximum"])
def test_chart_rejects_di_channels_outside_physical_map(channel: int) -> None:
    mapping = _chart_mapping(
        guard={"kind": "level", "channel": channel, "expected": True}
    )

    with pytest.raises(ValueError, match="SFC schema validation failed"):
        SFCChart.from_mapping(mapping)


@pytest.mark.parametrize("channel", [0, 5], ids=["below-minimum", "above-maximum"])
def test_chart_rejects_do_channels_outside_physical_map(channel: int) -> None:
    mapping = _chart_mapping(initial_actions=(_set_do_action("invalid-do", channel),))

    with pytest.raises(ValueError, match="SFC schema validation failed"):
        SFCChart.from_mapping(mapping)


def test_chart_accepts_di16_and_physical_do4_boundaries() -> None:
    chart = SFCChart.from_mapping(
        _chart_mapping(
            guard={"kind": "level", "channel": 16, "expected": True},
            initial_actions=(_set_do_action("last-physical-do", 4),),
        )
    )

    assert chart.transitions[0].guard.channel == 16
    assert chart.steps[0].entry_actions[0].channel == 4


def test_input_tracker_accepts_forward_sequence_and_timestamp_wrap() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION)

    before_wrap = tracker.accept(
        _observation(0xFFFFFFFE, 0xFFFFFFFE, 1), now_ms=1
    )
    at_wrap = tracker.accept(
        _observation(0xFFFFFFFF, 0xFFFFFFFF, 2), now_ms=2
    )
    after_wrap = tracker.accept(_observation(0, 0, 3), now_ms=3)

    assert before_wrap.status is ObservationStatus.NEW
    assert at_wrap.status is ObservationStatus.NEW
    assert after_wrap.status is ObservationStatus.NEW


def test_input_tracker_rejects_legacy_map_version_against_physical_map() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION)

    result = tracker.accept(
        _observation(1, 1, 1, map_version=LEGACY_MAP_VERSION), now_ms=1
    )

    assert result.status is ObservationStatus.UNAVAILABLE
    assert "map/source schema version mismatch" in result.reason


@pytest.mark.parametrize(
    ("source_age_ms", "expected_status"),
    [(699, ObservationStatus.NEW), (700, ObservationStatus.UNAVAILABLE),
     (701, ObservationStatus.UNAVAILABLE)],
)
def test_input_tracker_uses_strict_700ms_di_age_limit(source_age_ms, expected_status):
    tracker = InputTracker(expected_map_version=MAP_VERSION, max_gap_ms=1000)

    result = tracker.accept(
        _observation(1, 1000, 1000, source_age_ms=source_age_ms), now_ms=1000
    )

    assert result.status is expected_status


@pytest.mark.parametrize("bad_sequence", [9, 0x8000000A], ids=["old", "ambiguous-half-range"])
def test_input_tracker_rejects_old_or_ambiguous_sequence(bad_sequence: int) -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION)
    assert tracker.accept(_observation(10, 10, 1), now_ms=1).status is ObservationStatus.NEW

    result = tracker.accept(_observation(bad_sequence, 11, 2), now_ms=2)

    assert result.status is ObservationStatus.UNAVAILABLE
    assert tracker.check(now_ms=2).status is ObservationStatus.UNAVAILABLE


def test_input_failure_reason_includes_bounded_quality_continuity_context() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION, max_age_ms=100, max_gap_ms=20)
    tracker.accept(_observation(10, 100, 100), now_ms=100)

    result = tracker.accept(
        _observation(11, 110, 105, image=0xFFFF, valid=False, source_age_ms=7),
        now_ms=110,
    )

    assert result.status is ObservationStatus.UNAVAILABLE
    assert "cause=quality" in result.reason
    assert "old_seq=10" in result.reason
    assert "new_seq=11" in result.reason
    assert "old_source_ms=100" in result.reason
    assert "new_source_ms=110" in result.reason
    assert "old_age_ms=10" in result.reason
    assert "new_age_ms=12" in result.reason
    assert "receipt_gap_ms=5" in result.reason
    assert "new_elapsed_ms=5" in result.reason
    assert "receipt_gap_limit_ms=20" in result.reason
    assert "age_limit_ms=100" in result.reason
    assert "image=" not in result.reason
    assert len(result.reason) < 600


def test_input_failure_reason_marks_modular_wrap_and_receipt_gap() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION, max_age_ms=200, max_gap_ms=10)
    tracker.accept(_observation(0xFFFFFFFF, 0xFFFFFFFF, 10), now_ms=10)

    result = tracker.accept(_observation(0, 0, 21), now_ms=21)

    assert result.status is ObservationStatus.UNAVAILABLE
    assert "cause=receipt_gap" in result.reason
    assert "old_seq=4294967295" in result.reason
    assert "new_seq=0" in result.reason
    assert "seq_delta=1" in result.reason
    assert "seq_wrap=1" in result.reason
    assert "old_source_ms=4294967295" in result.reason
    assert "new_source_ms=0" in result.reason
    assert "source_gap_ms=1" in result.reason
    assert "source_wrap=1" in result.reason
    assert "receipt_gap_ms=11" in result.reason


def test_input_failure_reason_distinguishes_source_gap_and_duplicate_conflict() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION, max_age_ms=1000, max_gap_ms=50)
    tracker.accept(_observation(1, 100, 1), now_ms=1)

    source_gap = tracker.accept(_observation(2, 200, 2), now_ms=2)

    assert source_gap.status is ObservationStatus.UNAVAILABLE
    assert "cause=source_gap" in source_gap.reason
    assert "source_gap_ms=100" in source_gap.reason
    assert "source_gap_limit_ms=50" in source_gap.reason

    tracker.reset()
    tracker.accept(_observation(1, 100, 1), now_ms=1)
    conflict = tracker.accept(_observation(1, 101, 2, image=0x8000), now_ms=2)

    assert conflict.status is ObservationStatus.UNAVAILABLE
    assert "cause=duplicate_conflict" in conflict.reason
    assert "seq_delta=0" in conflict.reason
    assert "old_source_ms=100" in conflict.reason
    assert "new_source_ms=101" in conflict.reason
    assert "image=" not in conflict.reason


def test_nonfailing_duplicate_reason_has_no_failure_diagnostics() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION)
    sample = _observation(1, 1, 1)
    tracker.accept(sample, now_ms=1)

    result = tracker.accept(sample, now_ms=2)

    assert result.status is ObservationStatus.DUPLICATE
    assert "repeated acquisition" in result.reason
    assert "old_seq=" not in result.reason
    assert "cause=" not in result.reason


def test_input_failure_context_distinguishes_age_and_duplicate_timeout() -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION, max_age_ms=30, max_gap_ms=20)
    tracker.accept(_observation(1, 1, 1), now_ms=1)

    stale = tracker.accept(_observation(2, 2, 10, source_age_ms=15), now_ms=30)

    assert stale.status is ObservationStatus.UNAVAILABLE
    assert "cause=age" in stale.reason
    assert "new_source_age_ms=15" in stale.reason
    assert "new_elapsed_ms=20" in stale.reason
    assert "new_age_ms=35" in stale.reason
    assert "age_limit_ms=30" in stale.reason

    tracker = InputTracker(expected_map_version=MAP_VERSION, max_age_ms=100, max_gap_ms=10)
    repeated = _observation(1, 1, 1)
    tracker.accept(repeated, now_ms=1)
    timed_out_duplicate = tracker.accept(_observation(1, 1, 2), now_ms=12)

    assert timed_out_duplicate.status is ObservationStatus.UNAVAILABLE
    assert "cause=duplicate_timeout" in timed_out_duplicate.reason
    assert "old_seq=1" in timed_out_duplicate.reason
    assert "new_seq=1" in timed_out_duplicate.reason
    assert "seq_delta=0" in timed_out_duplicate.reason
    assert "receipt_gap_ms=1" in timed_out_duplicate.reason
    assert "new_elapsed_ms=10" in timed_out_duplicate.reason


@pytest.mark.parametrize(
    ("session_id", "boot_epoch"),
    [
        ("replacement-session", "test-boot"),
        (SESSION_ID, "replacement-boot"),
    ],
    ids=["session-change", "boot-change"],
)
def test_input_identity_change_reports_context_and_fails_closed(
    session_id: str,
    boot_epoch: str,
) -> None:
    tracker = InputTracker(expected_map_version=MAP_VERSION)
    tracker.accept(_observation(10, 100, 100), now_ms=100)

    changed = tracker.accept(
        _observation(11, 101, 101, session_id=session_id, boot_epoch=boot_epoch),
        now_ms=101,
    )

    assert changed.status is ObservationStatus.IDENTITY_CHANGED
    assert "DI boot/session changed" in changed.reason
    assert "cause=identity_change" in changed.reason
    assert "old_seq=10" in changed.reason
    assert "new_seq=11" in changed.reason
    assert "old_source_ms=100" in changed.reason
    assert "new_source_ms=101" in changed.reason
    assert "old_age_ms=1" in changed.reason
    assert "new_age_ms=0" in changed.reason
    assert "receipt_gap_ms=1" in changed.reason

    later = tracker.accept(_observation(12, 102, 102), now_ms=102)
    assert later.status is ObservationStatus.UNAVAILABLE
    assert later.reason == "input history invalidated; new run required"
    assert tracker.check(now_ms=102).status is ObservationStatus.UNAVAILABLE


def test_duplicate_di_acquisitions_do_not_advance_level_stability() -> None:
    mapping = _chart_mapping(guard={"kind": "level", "channel": 1, "expected": True}, stable_ms=50)
    runtime = _runtime(mapping)
    runtime.start(0, SESSION_ID)

    runtime.tick(1, _observation(1, 1, 1, image=0))
    high = _observation(2, 2, 2, image=1)
    pending = runtime.tick(2, high)
    assert _transition_status(pending).state is PredicateState.PENDING

    duplicate = runtime.tick(42, high)

    assert duplicate.active_step_id == "step-a"
    assert _transition_status(duplicate).state is PredicateState.PENDING
    assert _transition_status(duplicate).predicate.elapsed_ms == 0


def test_missing_initial_di_faults_at_step_deadline_boundary() -> None:
    runtime = _runtime(
        _chart_mapping(
            guard={"kind": "level", "channel": 1, "expected": True},
            step_timeout_ms=40,
            initial_actions=(_motion_action("must-wait-for-di"),),
        )
    )
    runtime.start(10, SESSION_ID)

    before_deadline = runtime.tick(49)
    at_deadline = runtime.tick(50)

    assert before_deadline.state is RuntimeState.WAITING_INPUT
    assert not any(event.kind is RuntimeEventKind.ACTION_DISPATCHED for event in before_deadline.events)
    assert at_deadline.state is RuntimeState.FAULTED
    assert at_deadline.events[-2].kind is RuntimeEventKind.FAULT
    assert at_deadline.events[-2].details["code"] == "input_admission_timeout"


def test_transition_wait_expires_at_exact_deadline() -> None:
    runtime = _runtime(
        _chart_mapping(
            guard={"kind": "level", "channel": 1, "expected": True},
            wait_timeout_ms=20,
            step_timeout_ms=100,
        )
    )
    runtime.start(0, SESSION_ID)

    before_deadline = runtime.tick(19)
    at_deadline = runtime.tick(20)

    assert _transition_status(before_deadline).state is PredicateState.UNAVAILABLE
    assert at_deadline.state is RuntimeState.FAULTED
    assert at_deadline.events[-2].kind is RuntimeEventKind.FAULT
    assert at_deadline.events[-2].details["code"] == "transition_timeout"


def test_post_eligibility_release_then_stable_rise_cannot_advance_two_steps() -> None:
    mapping = _chart_mapping(
        guard={"kind": "rising", "channel": 1},
        stable_ms=10,
        wait_timeout_ms=100,
        step_timeout_ms=500,
        two_transitions=True,
    )
    runtime = _runtime(mapping)
    runtime.start(0, SESSION_ID)

    runtime.tick(1, _observation(1, 1, 1, image=0))  # Fresh release arms Step A.
    runtime.tick(2, _observation(2, 2, 2, image=1))  # Rising candidate begins.
    entered_b = runtime.tick(12, _observation(3, 12, 12, image=1))
    assert entered_b.active_step_id == "step-b"

    # The high level that qualified Step A is not a release for Step B.
    held_high = runtime.tick(13, _observation(4, 13, 13, image=1))
    still_high = runtime.tick(23, _observation(5, 23, 23, image=1))
    assert held_high.active_step_id == "step-b"
    assert still_high.active_step_id == "step-b"
    assert _transition_status(still_high, "transition-bc").state is PredicateState.PENDING

    runtime.tick(24, _observation(6, 24, 24, image=0))  # A new post-eligibility release arms Step B.
    runtime.tick(25, _observation(7, 25, 25, image=1))
    entered_c = runtime.tick(35, _observation(8, 35, 35, image=1))

    assert entered_c.active_step_id == "step-c"


def test_motion_ack_and_done_without_settled_idle_do_not_complete_action() -> None:
    mapping = _chart_mapping(initial_actions=(_motion_action("move-z"),))
    runtime = _runtime(mapping)
    runtime.start(0, SESSION_ID)
    dispatched = runtime.tick(1)
    ticket = _last_dispatched_ticket(dispatched)

    assert runtime.accept(ticket, now_ms=2)
    assert runtime.complete(ticket, now_ms=3, result=ActionResult.WRITE_ACK)
    after_ack = runtime.snapshot()
    assert after_ack.active_action_ticket == ticket
    assert not after_ack.actions_done
    assert any(event.kind is RuntimeEventKind.ACTION_ACKNOWLEDGED for event in after_ack.events)

    assert runtime.complete(ticket, now_ms=4, result=ActionResult.MOTION_DONE, settled_idle=False)
    after_done = runtime.snapshot()
    assert after_done.active_action_ticket == ticket
    assert not after_done.actions_done
    assert any(event.kind is RuntimeEventKind.ACTION_DONE_AWAITING_IDLE for event in after_done.events)

    assert runtime.complete(ticket, now_ms=5, result=ActionResult.MOTION_DONE, settled_idle=True)
    assert runtime.snapshot().actions_done
    assert any(
        event.kind is RuntimeEventKind.ACTION_COMPLETED
        and event.action_result is ActionResult.MOTION_DONE
        for event in runtime.events
    )


def test_ticket_from_an_old_backend_session_is_ignored() -> None:
    mapping = _chart_mapping(initial_actions=(_motion_action("move-z"),))
    old_runtime = SfcRuntime(SFCChart.from_mapping(mapping), session_id="old-session", expected_map_version=MAP_VERSION)
    old_runtime.start(0, "old-session")
    old_ticket = _last_dispatched_ticket(old_runtime.tick(1))

    runtime = SfcRuntime(SFCChart.from_mapping(mapping), session_id=SESSION_ID, expected_map_version=MAP_VERSION)
    runtime.start(0, SESSION_ID)
    new_ticket = _last_dispatched_ticket(runtime.tick(1))

    assert old_ticket.run_id != new_ticket.run_id
    assert not runtime.accept(old_ticket, now_ms=2)
    assert runtime.snapshot().active_action_ticket == new_ticket
    assert runtime.events[-1].kind is RuntimeEventKind.LATE_RESPONSE_IGNORED


def test_priority_stop_suppresses_all_later_action_dispatch() -> None:
    mapping = _chart_mapping(
        initial_actions=(_motion_action("move-first"), _motion_action("move-second"))
    )
    runtime = _runtime(mapping)
    runtime.start(0, SESSION_ID)
    runtime.tick(1)
    stopped = runtime.stop(2)

    after_stop = runtime.tick(3)

    assert stopped.state is RuntimeState.STOPPED
    assert after_stop.state is RuntimeState.STOPPED
    assert sum(event.kind is RuntimeEventKind.ACTION_DISPATCHED for event in after_stop.events) == 1
    assert not runtime.accept(_last_dispatched_ticket(after_stop), now_ms=4)
    assert sum(event.kind is RuntimeEventKind.ACTION_DISPATCHED for event in runtime.events) == 1
