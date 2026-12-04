from __future__ import annotations

import copy
import json
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from scara_studio.sfc.contract import GuardLevel, SFCChart
from scara_studio.sfc.events import RuntimeEventKind, RuntimeState
from scara_studio.sfc.import_legacy import import_legacy
from scara_studio.sfc.simulation import SfcSimulation


ROOT = Path(__file__).resolve().parents[3]
LEGACY_EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
SFC_EXAMPLE = ROOT / "tools" / "scara_studio" / "src" / "scara_studio" / "data" / "examples" / "sfc_pick_place.json"
NEXT_DI_INDEX = 0
VACUUM_OK_DI_INDEX = 1
VACUUM_DO_INDEX = 2


def _legacy_document(blocks: list[dict], *, loop_count: int = 1) -> dict:
    document = json.loads(LEGACY_EXAMPLE.read_text(encoding="utf-8"))
    document["blocks"] = blocks
    document["sequence_loop_count"] = loop_count
    return document


def _set_do(action_id: str = "writeDo", *, channel: int = 1, value: bool = True) -> dict:
    return {
        "id": action_id,
        "type": "set_do",
        "channel": channel,
        "value": value,
        "timeout_ms": 1000,
    }


def _tick_until(simulation: SfcSimulation, start_ms: int, predicate, *, limit: int = 1000):
    for now_ms in range(start_ms, start_ms + limit):
        snapshot = simulation.tick(now_ms)
        if predicate(snapshot):
            return snapshot, now_ms
    pytest.fail(f"simulation did not reach the expected state within {limit} ms")


def test_finite_import_expands_repeat_and_sequence_in_order_without_mutating_source():
    document = _legacy_document(
        [
            {
                "id": "lowerZ",
                "type": "move_z",
                "z_mm": -12.5,
                "speed_rpm": 60,
                "acceleration": 100,
                "timeout_ms": 5000,
            },
            {
                "id": "repeatGroup",
                "type": "repeat",
                "count": 2,
                "children": [
                    {"id": "waitShort", "type": "wait_time", "duration_ms": 7},
                    _set_do("repeatDo", channel=2),
                ],
            },
        ],
        loop_count=2,
    )
    original = copy.deepcopy(document)

    result = import_legacy(document)

    assert result.accepted
    assert result.chart is not None
    assert document == original
    assert result.report.sequence_loop_count == 2
    assert result.report.occurrence_count == 10
    assert result.report.repeat_occurrence_count == 8
    assert [point.to_mapping() for point in result.chart.points] == original["points"]
    assert [tool.to_mapping() for tool in result.chart.tools] == original["tools"]
    assert [item.source_block_id for item in result.occurrences] == [
        "lowerZ", "waitShort", "repeatDo", "waitShort", "repeatDo",
        "lowerZ", "waitShort", "repeatDo", "waitShort", "repeatDo",
    ]
    assert [item.sequence_iteration for item in result.occurrences] == [1] * 5 + [2] * 5
    assert [item.repeat_iterations for item in result.occurrences] == [
        (), (("repeatGroup", 1),), (("repeatGroup", 1),),
        (("repeatGroup", 2),), (("repeatGroup", 2),),
        (), (("repeatGroup", 1),), (("repeatGroup", 1),),
        (("repeatGroup", 2),), (("repeatGroup", 2),),
    ]
    assert result.occurrences[1].source_path == '$["blocks"][1]["children"][0]'

    steps_by_id = {step.id: step for step in result.chart.steps}
    emitted = [
        (item, steps_by_id[item.step_id].entry_actions[0])
        for item in result.occurrences
    ]
    assert [(item.source_type, action.type) for item, action in emitted] == [
        ("move_z", "move_z"), ("wait_time", "wait_time"), ("set_do", "set_do"),
        ("wait_time", "wait_time"), ("set_do", "set_do"),
    ] * 2
    assert emitted[0][1].z_mm == -12.5  # millimeters survive lowering unchanged
    assert emitted[1][1].duration_ms == 7  # delay is still expressed in milliseconds
    assert emitted[2][1].channel == 2 and emitted[2][1].value is True
    assert all(action.id == occurrence.action_id for occurrence, action in emitted)
    assert len(result.chart.steps) == result.report.occurrence_count + 1


def test_continuous_import_loops_back_and_zero_work_is_rejected():
    continuous = import_legacy(_legacy_document([_set_do()], loop_count=0))

    assert continuous.accepted
    assert continuous.chart is not None
    assert continuous.report.continuous is True
    assert continuous.report.sequence_loop_count == 0
    assert len(continuous.chart.steps) == 1
    assert continuous.chart.transitions[-1].to_step_id == continuous.chart.initial_step_id
    assert any("no terminal Step" in warning for warning in continuous.report.warnings)

    no_work = import_legacy(_legacy_document([], loop_count=0))
    assert not no_work.accepted
    assert no_work.chart is None
    assert no_work.report.occurrence_count == 0
    assert any(
        "blocks" in issue.lower() and ("non-empty" in issue.lower() or "at least one" in issue.lower())
        for issue in no_work.issues
    )


def test_unconditional_zero_work_cycle_is_rejected_by_chart_contract():
    mapping = {
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "emptyCycle",
        "name": "Empty cycle",
        "revision": 1,
        "execution_owner": "studio_hosted",
        "initial_step_id": "stepA",
        "points": [],
        "tools": [],
        "steps": [
            {"id": "stepA", "name": "A", "entry_actions": [], "step_timeout_ms": 1000},
            {"id": "stepB", "name": "B", "entry_actions": [], "step_timeout_ms": 1000},
        ],
        "transitions": [
            {"id": "goB", "from": "stepA", "to": "stepB", "guard": {"kind": "always"}, "stable_ms": 0, "wait_timeout_ms": 1000, "priority": 0},
            {"id": "goA", "from": "stepB", "to": "stepA", "guard": {"kind": "always"}, "stable_ms": 0, "wait_timeout_ms": 1000, "priority": 0},
        ],
    }

    with pytest.raises(ValueError, match="unconditional cycle with no Step actions"):
        SFCChart.from_mapping(mapping)


def test_expansion_limit_rejects_whole_import_without_truncating():
    result = import_legacy(_legacy_document([_set_do()], loop_count=1000), max_steps=3)

    assert not result.accepted
    assert result.chart is None
    assert result.occurrences == ()
    assert result.report.occurrence_count == 0
    assert any("rejected without truncation" in issue for issue in result.issues)


def test_wait_di_lowers_all_fields_and_reports_policy_changes():
    source_wait = {
        "id": "waitVacuum",
        "type": "wait_di",
        "channel": 7,
        "expected": False,
        "stable_ms": 123,
        "timeout_ms": 5000,
    }
    result = import_legacy(_legacy_document([source_wait]))

    assert result.accepted
    assert result.chart is not None
    assert result.report.lowered_wait_di_count == 1
    occurrence = result.occurrences[0]
    transition = next(item for item in result.chart.transitions if item.id == occurrence.transition_id)
    assert isinstance(transition.guard, GuardLevel)
    assert (transition.guard.channel, transition.guard.expected) == (7, False)
    assert (transition.stable_ms, transition.wait_timeout_ms) == (123, 5000)
    assert occurrence.source_block_id == "waitVacuum"
    assert occurrence.action_id is None
    warnings = " ".join(result.report.warnings).lower()
    assert "new valid acquisition" in warnings
    assert "already-true cached level" in warnings
    assert "input loss faults" in warnings
    assert "timeout boundary changes" in warnings


@pytest.mark.parametrize(
    ("duration_ms", "accepted"),
    [(599_000, True), (599_001, False)],
)
def test_import_delay_boundary_reserves_step_watchdog_headroom(duration_ms: int, accepted: bool):
    result = import_legacy(_legacy_document([
        {"id": "longDelay", "type": "wait_time", "duration_ms": duration_ms},
    ]))

    assert result.accepted is accepted
    if accepted:
        assert result.chart is not None
        occurrence = result.occurrences[0]
        step = next(item for item in result.chart.steps if item.id == occurrence.step_id)
        assert step.step_timeout_ms == 600_000
        assert step.entry_actions[0].duration_ms == 599_000
    else:
        assert result.chart is None
        assert "599000 ms" in result.issues[0]


def test_invalid_legacy_input_is_rejected_unchanged_and_import_models_are_immutable():
    invalid = _legacy_document([_set_do()])
    invalid["blocks"][0]["value"] = 1  # JSON booleans are not integer substitutes
    before = copy.deepcopy(invalid)

    rejected = import_legacy(invalid)

    assert not rejected.accepted
    assert rejected.chart is None
    assert invalid == before
    assert rejected.occurrences == ()

    accepted = import_legacy(_legacy_document([_set_do()]))
    assert accepted.chart is not None
    expected_mapping = accepted.chart.to_mapping()
    with pytest.raises(FrozenInstanceError):
        accepted.chart.revision = 2
    with pytest.raises(TypeError, match="tuple"):
        replace(accepted.chart, steps=list(accepted.chart.steps))
    detached_mapping = accepted.chart.to_mapping()
    detached_mapping["steps"][0]["entry_actions"].append({"mutable": True})
    assert accepted.chart.to_mapping() == expected_mapping


def test_simulation_does_not_synthesize_vacuum_sensor_di_and_requires_explicit_input():
    chart = SFCChart.from_mapping(json.loads(SFC_EXAMPLE.read_text(encoding="utf-8")))
    simulation = SfcSimulation(
        chart,
        motion_duration_ms=2,
        action_ack_delay_ms=1,
        action_terminal_delay_ms=1,
    )

    snapshot = simulation.start(0)
    assert snapshot.runtime.active_step_id == "waitStart"
    assert snapshot.digital_outputs == (False, False, False, False)
    simulation.tick(1)  # post-eligibility low sample arms the virtual Next input
    simulation.set_input(1, True)
    snapshot = simulation.tick(2)
    assert snapshot.runtime.active_step_id == "waitStart"
    snapshot = simulation.tick(32)  # 30 ms stable rising edge
    assert snapshot.runtime.active_step_id == "movePickup"
    assert snapshot.digital_inputs[NEXT_DI_INDEX] is True
    simulation.set_input(1, False)  # release Next after the qualified rising edge

    snapshot, now_ms = _tick_until(
        simulation,
        33,
        lambda current: current.runtime.active_step_id == "grip" and current.runtime.actions_done,
    )
    assert snapshot.digital_inputs[NEXT_DI_INDEX] is False
    assert snapshot.digital_inputs[VACUUM_OK_DI_INDEX] is False
    assert snapshot.encoder_counts == (12000, 8000, 0)
    assert snapshot.digital_outputs[VACUUM_DO_INDEX] is True

    # The acknowledged virtual DO3 write does not synthesize DI2. The chart
    # stays at grip until the test explicitly changes the sensor input.
    assert not any(
        event.kind is RuntimeEventKind.TRANSITION_TAKEN and event.transition_id == "vacuumConfirmed"
        for event in snapshot.runtime.events
    )

    simulation.set_input(2, True)
    snapshot, now_ms = _tick_until(
        simulation,
        now_ms + 1,
        lambda current: current.runtime.active_step_id == "movePlace",
    )
    assert snapshot.digital_inputs[NEXT_DI_INDEX] is False
    assert snapshot.digital_inputs[VACUUM_OK_DI_INDEX] is True
    assert snapshot.digital_outputs[VACUUM_DO_INDEX] is True

    snapshot, now_ms = _tick_until(
        simulation,
        now_ms + 1,
        lambda current: current.runtime.active_step_id == "release" and current.runtime.actions_done,
    )
    assert snapshot.encoder_counts == (15000, 10000, 0)
    assert snapshot.digital_outputs[VACUUM_DO_INDEX] is False
    assert snapshot.digital_inputs[VACUUM_OK_DI_INDEX] is True

    simulation.set_input(2, False)
    snapshot, _ = _tick_until(
        simulation,
        now_ms + 1,
        lambda current: current.runtime.state is RuntimeState.COMPLETED,
    )
    assert snapshot.runtime.active_step_id == "complete"
    assert snapshot.digital_inputs[NEXT_DI_INDEX] is False
    assert snapshot.digital_inputs[VACUUM_OK_DI_INDEX] is False
    assert snapshot.digital_outputs == (False, False, False, False)
    assert snapshot.analog_outputs == (0, 0, 0, 0)
    assert [
        event.step_id for event in snapshot.runtime.events
        if event.kind is RuntimeEventKind.STEP_ENTERED
    ] == ["waitStart", "movePickup", "grip", "movePlace", "release", "complete"]
    assert [
        event.transition_id for event in snapshot.runtime.events
        if event.kind is RuntimeEventKind.TRANSITION_TAKEN
    ] == ["startEdge", "pickupDone", "vacuumConfirmed", "placeDone", "releaseConfirmed"]
    assert any(event.kind is RuntimeEventKind.RUN_COMPLETED for event in snapshot.runtime.events)


@pytest.mark.parametrize("terminal_cause", ["stop", "link_loss"])
def test_stop_or_link_loss_cancels_pending_effects_and_reset_uses_fresh_identities(terminal_cause: str):
    imported = import_legacy(_legacy_document([_set_do()]))
    assert imported.chart is not None
    simulation = SfcSimulation(imported.chart, action_ack_delay_ms=20)
    started = simulation.start(0)
    old_ticket = started.runtime.active_action_ticket
    old_session = started.session_id
    old_boot = started.boot_epoch
    assert old_ticket is not None
    assert started.digital_outputs == (False, False, False, False)

    if terminal_cause == "stop":
        stopped = simulation.stop(1)
    else:
        simulation.set_link_available(False)
        stopped = simulation.tick(1)
    assert stopped.runtime.state is RuntimeState.STOPPED
    assert stopped.digital_outputs == (False, False, False, False)

    after_old_deadline = simulation.tick(25)
    assert after_old_deadline.runtime.state is RuntimeState.STOPPED
    assert after_old_deadline.digital_outputs == (False, False, False, False)

    reset = simulation.reset()
    assert reset.session_id != old_session
    assert reset.boot_epoch != old_boot
    assert reset.runtime.state is RuntimeState.IDLE
    restarted = simulation.start(26)
    new_ticket = restarted.runtime.active_action_ticket
    assert new_ticket is not None
    assert new_ticket.run_id != old_ticket.run_id
    assert new_ticket.dispatch_id != old_ticket.dispatch_id
    assert all(event.run_id != old_ticket.run_id for event in restarted.runtime.events)


@pytest.mark.parametrize("terminal_cause", ["stop", "link_loss"])
def test_stop_or_link_loss_clears_active_do_until_explicit_fresh_dispatch(terminal_cause: str):
    imported = import_legacy(_legacy_document([_set_do("vacuumOn", channel=3)]))
    assert imported.chart is not None
    simulation = SfcSimulation(
        imported.chart,
        action_ack_delay_ms=1,
        action_terminal_delay_ms=100,
    )

    started = simulation.start(0)
    old_ticket = started.runtime.active_action_ticket
    assert old_ticket is not None
    on = simulation.tick(1)
    assert on.runtime.active_action_ticket == old_ticket
    assert on.digital_outputs == (False, False, True, False)

    if terminal_cause == "stop":
        stopped = simulation.stop(2)
    else:
        simulation.set_link_available(False)
        stopped = simulation.tick(2)
    assert stopped.runtime.state is RuntimeState.STOPPED
    assert stopped.digital_outputs == (False, False, False, False)

    after_old_deadline = simulation.tick(150)
    assert after_old_deadline.runtime.state is RuntimeState.STOPPED
    assert after_old_deadline.digital_outputs == (False, False, False, False)
    assert sum(
        event.kind is RuntimeEventKind.ACTION_DISPATCHED
        for event in after_old_deadline.runtime.events
    ) == 1

    reset = simulation.reset()
    assert reset.runtime.state is RuntimeState.IDLE
    assert reset.digital_outputs == (False, False, False, False)
    assert reset.session_id != started.session_id
    assert reset.boot_epoch != started.boot_epoch

    restarted = simulation.start(151)
    new_ticket = restarted.runtime.active_action_ticket
    assert new_ticket is not None
    assert new_ticket.run_id != old_ticket.run_id
    assert new_ticket.dispatch_id != old_ticket.dispatch_id
    assert restarted.digital_outputs == (False, False, False, False)
    assert all(event.run_id != old_ticket.run_id for event in restarted.runtime.events)

    new_action_applied = simulation.tick(152)
    assert new_action_applied.runtime.active_action_ticket == new_ticket
    assert new_action_applied.digital_outputs == (False, False, True, False)

