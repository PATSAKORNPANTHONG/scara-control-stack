from __future__ import annotations

import pytest

from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.events import ActionResult, RuntimeSnapshot, RuntimeState
from scara_studio.sfc.inputs import DIObservation, ObservationStatus
from scara_studio.sfc.predicates import PredicateState
from scara_studio.sfc.runtime import SfcRuntime


def _chart(
    *,
    guard: dict,
    stable_ms: int = 0,
    wait_timeout_ms: int = 1000,
    step_timeout_ms: int = 5000,
) -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "runtimeDiagnostics",
            "name": "Runtime diagnostics test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": [],
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Step A",
                    "entry_actions": [],
                    "step_timeout_ms": step_timeout_ms,
                },
                {
                    "id": "stepB",
                    "name": "Step B",
                    "entry_actions": [],
                    "step_timeout_ms": step_timeout_ms,
                },
            ],
            "transitions": [
                {
                    "id": "advance",
                    "from": "stepA",
                    "to": "stepB",
                    "guard": guard,
                    "stable_ms": stable_ms,
                    "wait_timeout_ms": wait_timeout_ms,
                    "priority": 0,
                }
            ],
        }
    )


def _runtime(
    *,
    guard: dict,
    stable_ms: int = 0,
    wait_timeout_ms: int = 1000,
    step_timeout_ms: int = 5000,
    max_gap_ms: int = 250,
) -> SfcRuntime:
    return SfcRuntime(
        _chart(
            guard=guard,
            stable_ms=stable_ms,
            wait_timeout_ms=wait_timeout_ms,
            step_timeout_ms=step_timeout_ms,
        ),
        session_id="runtime-session",
        expected_map_version=8,
        max_gap_ms=max_gap_ms,
    )


def _payload_result_runtime(*, guard: dict, wait_timeout_ms: int = 1000) -> SfcRuntime:
    mapping = _chart(
        guard={"kind": "always"}, wait_timeout_ms=wait_timeout_ms
    ).to_mapping()
    mapping["transitions"][0]["guard"] = guard
    if guard.get("result") == "overload":
        mapping["schema_version"] = 3
    mapping["points"] = [
        {
            "id": "liftPoint",
            "name": "Lift point",
            "encoder_counts": [10, 20, 30],
            "provenance": {"source": "manual", "calibration_fingerprint": None},
        }
    ]
    mapping["steps"][0]["entry_actions"] = [
        {
            "id": "estimateLift",
            "type": "move_z_counts",
            "point_id": "liftPoint",
            "speed_rpm": 100,
            "acceleration": 80,
            "timeout_ms": 1000,
            "payload_estimate": True,
        }
    ]
    return SfcRuntime(
        SFCChart.from_mapping(mapping),
        session_id="runtime-session",
        expected_map_version=8,
    )


def _complete_initial_action(runtime: SfcRuntime) -> None:
    runtime.start(0, "runtime-session")
    dispatched = runtime.tick(0)
    ticket = dispatched.active_action_ticket
    assert ticket is not None
    assert runtime.accept(ticket, now_ms=0)
    assert runtime.complete(
        ticket,
        now_ms=1,
        result=ActionResult.MOTION_DONE,
        settled_idle=True,
    )


def _observation(
    *,
    sequence: int,
    source_timestamp_ms: int,
    image: int,
    received_at_ms: int,
    source_age_ms: int = 0,
) -> DIObservation:
    return DIObservation(
        session_id="runtime-session",
        boot_epoch="producer-boot-1",
        sample_sequence=sequence,
        source_timestamp_ms=source_timestamp_ms,
        image=image,
        valid=True,
        source_age_ms=source_age_ms,
        received_at_ms=received_at_ms,
        map_version=8,
    )


def test_snapshot_diagnostics_start_unknown_then_report_current_evaluation_time() -> None:
    runtime = _runtime(guard={"kind": "level", "channel": 1, "expected": True})

    before_start = runtime.snapshot()
    assert before_start.evaluated_at_ms is None
    assert before_start.input_age_ms is None
    assert before_start.input_valid is None
    assert before_start.input_sample_sequence is None

    started = runtime.start(1000, "runtime-session")

    assert started.evaluated_at_ms == 1000
    assert started.input_age_ms is None
    assert started.input_valid is None
    assert started.input_sample_sequence is None
    assert started.input_status is None


def test_new_and_duplicate_samples_report_age_without_restamping_the_source() -> None:
    runtime = _runtime(
        guard={"kind": "level", "channel": 1, "expected": False},
        stable_ms=100,
    )
    runtime.start(1000, "runtime-session")
    sample = _observation(
        sequence=41,
        source_timestamp_ms=1005,
        image=0x0001,
        received_at_ms=1010,
        source_age_ms=7,
    )

    fresh = runtime.tick(1010, sample)
    duplicate = runtime.tick(1023, sample)

    assert fresh.evaluated_at_ms == 1010
    assert fresh.input_status is ObservationStatus.NEW
    assert fresh.input_age_ms == 7
    assert fresh.input_valid is True
    assert fresh.input_sample_sequence == 41
    assert fresh.active_step_id == "stepA"
    assert fresh.transitions[0].state is PredicateState.FALSE

    assert duplicate.evaluated_at_ms == 1023
    assert duplicate.input_status is ObservationStatus.DUPLICATE
    assert duplicate.input_age_ms == 20
    assert duplicate.input_valid is True
    assert duplicate.input_sample_sequence == 41
    assert duplicate.active_step_id == fresh.active_step_id
    assert duplicate.state == fresh.state
    assert duplicate.transitions[0].state is fresh.transitions[0].state


def test_expired_input_is_invalid_at_exact_age_limit_and_deadline_remains_derivable() -> None:
    runtime = _runtime(
        guard={"kind": "level", "channel": 1, "expected": True},
        wait_timeout_ms=4000,
        step_timeout_ms=4000,
        max_gap_ms=1000,
    )
    runtime.start(1000, "runtime-session")
    accepted = _observation(
        sequence=12,
        source_timestamp_ms=1000,
        image=0x0001,
        received_at_ms=1000,
    )
    runtime.tick(1000, accepted)

    expired = runtime.tick(1700)

    assert expired.evaluated_at_ms == 1700
    assert expired.input_status is ObservationStatus.UNAVAILABLE
    assert expired.input_age_ms == 700
    assert expired.input_valid is False
    assert expired.input_sample_sequence == 12
    assert expired.state is RuntimeState.FAULTED
    assert expired.limiting_deadline_ms == 5000
    assert expired.limiting_deadline_ms - expired.evaluated_at_ms == 3300


def test_exact_transition_deadline_is_still_reported_as_expired_at_boundary() -> None:
    runtime = _runtime(
        guard={"kind": "timer", "duration_ms": 1000},
        wait_timeout_ms=50,
        step_timeout_ms=500,
    )
    runtime.start(2000, "runtime-session")

    at_deadline = runtime.tick(2050)

    assert at_deadline.evaluated_at_ms == 2050
    assert at_deadline.state is RuntimeState.FAULTED
    assert at_deadline.transitions[0].state is PredicateState.EXPIRED
    assert at_deadline.transitions[0].deadline_ms == 2050
    assert at_deadline.limiting_deadline_ms == 2050
    assert at_deadline.limiting_deadline_ms - at_deadline.evaluated_at_ms == 0
    assert at_deadline.input_valid is None


@pytest.mark.parametrize("payload_result", ("underload", "good", "oversize", "overload"))
def test_payload_result_guard_takes_only_the_matching_class(payload_result: str) -> None:
    runtime = _payload_result_runtime(
        guard={"kind": "payload_result", "result": payload_result},
        wait_timeout_ms=10,
    )
    _complete_initial_action(runtime)

    matched = runtime.tick(2, payload_result=payload_result)

    assert matched.active_step_id == "stepB"
    assert any(event.kind.value == "transition_taken" for event in matched.events)


def test_missing_payload_result_stays_unavailable_then_faults_for_controlled_stop() -> None:
    runtime = _payload_result_runtime(
        guard={"kind": "payload_result", "result": "good"},
        wait_timeout_ms=10,
    )
    _complete_initial_action(runtime)

    unavailable = runtime.tick(2)
    timed_out = runtime.tick(11)

    assert unavailable.active_step_id == "stepA"
    assert unavailable.transitions[0].state is PredicateState.UNAVAILABLE
    assert timed_out.active_step_id == "stepA"
    assert timed_out.state is RuntimeState.FAULTED
    assert timed_out.reason is not None and "transition" in timed_out.reason.lower()
    assert any(event.kind.value == "controlled_stop_required" for event in timed_out.events)


def test_invalid_payload_result_value_is_rejected_instead_of_matching_a_branch() -> None:
    runtime = _payload_result_runtime(guard={"kind": "payload_result", "result": "good"})
    _complete_initial_action(runtime)

    with pytest.raises(ValueError, match="payload_result"):
        runtime.tick(2, payload_result=["invalid"])


def test_diagnostic_fields_preserve_runtime_constructor_compatibility() -> None:
    snapshot = RuntimeSnapshot(
        state=RuntimeState.IDLE,
        run_id=None,
        session_id=None,
        boot_epoch=None,
        active_step_id=None,
        step_visit_id=None,
        active_action_id=None,
        active_action_ticket=None,
        action_phase=None,
        actions_done=False,
        eligible_transition_ids=(),
        transitions=(),
        step_deadline_ms=None,
        limiting_deadline_ms=None,
        input_status=None,
        input_reason=None,
        reason=None,
        events=(),
    )

    assert snapshot.evaluated_at_ms is None
    assert snapshot.input_age_ms is None
    assert snapshot.input_valid is None
    assert snapshot.input_sample_sequence is None
