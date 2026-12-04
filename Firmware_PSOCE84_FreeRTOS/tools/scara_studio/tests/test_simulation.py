from __future__ import annotations

import json
from pathlib import Path

import pytest
from scara_studio.backend import ProgramBackend
from scara_studio.runtime_model import ActionPhase, ActionResult
from scara_studio.simulation import (
    ProgramState,
    RobotState,
    SimulationBackend,
    SimulationFault,
)

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


class ManualClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds: float):
        self.now += seconds


@pytest.fixture
def example():
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _cycle_program(example, action: str):
    example["blocks"] = [{
        "id": "vacuum_cycle_sim",
        "type": "vacuum_cycle",
        "action": action,
        "suction_ms": 300,
    }]
    return example


def test_step_and_pause_take_effect_at_instruction_boundary(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock, motion_duration_ms=400)
    sim.load(example)
    sim.step()
    first = sim.tick()
    assert first.state == ProgramState.RUNNING
    assert first.active_node_id == "move_above_pick"

    clock.advance(0.5)
    paused = sim.tick()
    assert paused.state == ProgramState.PAUSED
    assert paused.robot_state == RobotState.DONE
    assert paused.completed_count == 1
    assert paused.pose_mm == (-160.0, 80.0, 0.0)

    sim.step()
    sim.tick()
    assert sim.snapshot().active_node_id == "lower_to_pick"
    clock.advance(0.5)
    assert sim.tick().state == ProgramState.PAUSED
    assert sim.snapshot().pose_mm == (-160.0, 80.0, -20.0)


def test_pause_waits_for_active_motion_boundary(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock, motion_duration_ms=400)
    sim.load(example)
    sim.run()
    sim.tick()
    sim.pause()
    assert sim.snapshot().state == ProgramState.RUNNING
    clock.advance(0.5)
    assert sim.tick().state == ProgramState.PAUSED


def test_pause_waits_for_active_wait_time_instruction_to_finish(example):
    example["blocks"] = [{"id": "wait", "type": "wait_time", "duration_ms": 100}]
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.load(example)
    sim.run()
    assert sim.tick().active_node_id == "wait"

    sim.pause()
    clock.advance(0.05)
    waiting = sim.tick()
    assert waiting.state == ProgramState.RUNNING
    assert waiting.active_node_id == "wait"
    assert waiting.completed_count == 0

    clock.advance(0.06)
    paused = sim.tick()
    assert paused.state == ProgramState.PAUSED
    assert paused.completed_count == 1
    assert paused.active_node_id is None
    sim.resume()
    assert sim.tick().state == ProgramState.DONE


def test_pause_waits_for_active_wait_di_condition_and_stability(example):
    example["blocks"] = [{
        "id": "wait_di", "type": "wait_di", "channel": 1, "expected": True,
        "stable_ms": 100, "timeout_ms": 1000,
    }]
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.load(example)
    sim.run()
    assert sim.tick().active_node_id == "wait_di"

    sim.pause()
    clock.advance(0.05)
    assert sim.tick().state == ProgramState.RUNNING
    sim.set_di(1, True)
    sim.tick()
    clock.advance(0.11)
    paused = sim.tick()
    assert paused.state == ProgramState.PAUSED
    assert paused.completed_count == 1
    assert paused.active_node_id is None


def test_example_runs_to_done_using_virtual_vacuum_sensor(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock, motion_duration_ms=400, vacuum_response_ms=100)
    sim.load(example)
    sim.run()
    for _ in range(1000):
        snapshot = sim.tick()
        if snapshot.state != ProgramState.RUNNING:
            if snapshot.state == ProgramState.DONE:
                break
            pytest.fail(f"Simulation unexpectedly ended in {snapshot.state}: {snapshot.fault}")
        clock.advance(0.1)
    else:
        pytest.fail("Simulation did not reach END within 1000 ticks")

    assert snapshot.instruction_count == 31
    assert snapshot.completed_count == 31
    assert snapshot.state == ProgramState.DONE
    assert snapshot.digital_outputs[0] is False
    assert snapshot.digital_inputs[0] is False
    assert snapshot.pose_mm == (-120.0, 140.0, 0.0)


def test_vacuum_cycle_simulation_leaves_suction_outputs_latched_after_dwell(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.load(_cycle_program(example, "suction"))
    sim.run()

    for _ in range(100):
        snapshot = sim.tick()
        if snapshot.completed_count == 3 and snapshot.active_node_id == "vacuum_cycle_sim":
            break
        if snapshot.state != ProgramState.RUNNING:
            pytest.fail(f"Suction simulation ended before its dwell: {snapshot.state}: {snapshot.fault}")
        clock.advance(0.01)
    else:
        pytest.fail("Suction simulation did not reach its WAIT_MS dwell")

    assert snapshot.digital_outputs[:3] == (True, True, False)
    assert snapshot.active_node_id == "vacuum_cycle_sim"
    assert snapshot.completed_count == 3

    clock.advance(0.299)
    before_dwell = sim.tick()
    assert before_dwell.state == ProgramState.RUNNING
    assert before_dwell.active_node_id == "vacuum_cycle_sim"
    assert before_dwell.digital_outputs[:3] == (True, True, False)

    clock.advance(0.002)
    after_dwell = sim.tick()
    assert after_dwell.state == ProgramState.DONE
    assert after_dwell.digital_outputs[:3] == (True, True, False)
    assert after_dwell.completed_count == 5
    assert all(event.node_id in (None, "vacuum_cycle_sim") for event in after_dwell.events)


@pytest.mark.parametrize(
    ("action", "expected"),
    [("hold", (False, False, False)), ("release", (False, False, True))],
)
def test_vacuum_cycle_simulation_applies_hold_and_release_outputs(example, action, expected):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.load(_cycle_program(example, action))
    sim.run()

    for _ in range(100):
        snapshot = sim.tick()
        if snapshot.state == ProgramState.DONE:
            break
        if snapshot.state != ProgramState.RUNNING:
            pytest.fail(f"{action} simulation ended unexpectedly: {snapshot.state}: {snapshot.fault}")
        clock.advance(0.01)
    else:
        pytest.fail(f"{action} simulation did not complete")

    assert snapshot.digital_outputs[:3] == expected
    assert snapshot.completed_count == 4
    assert all(event.node_id in (None, "vacuum_cycle_sim") for event in snapshot.events)


@pytest.mark.parametrize(
    ("action", "expected", "expected_explicit_transitions"),
    [
        ("hold", (False, False, False), [(False, True, False), (False, False, False)]),
        (
            "release",
            (False, False, True),
            [(False, True, False), (False, False, False), (False, False, True)],
        ),
    ],
)
def test_latched_suction_changes_only_when_explicit_hold_or_release_runs(
    example, action, expected, expected_explicit_transitions,
):
    clock = ManualClock()
    program = _cycle_program(example, "suction")
    program["blocks"].append({
        "id": "explicit_final_action",
        "type": "vacuum_cycle",
        "action": action,
        "suction_ms": 300,
    })
    sim = SimulationBackend(clock=clock)
    sim.load(program)
    sim.run()

    previous_outputs = (False, False, False)
    transitions = []
    saw_latched_state_before_final_action = False
    for _ in range(200):
        snapshot = sim.tick()
        current_outputs = snapshot.digital_outputs[:3]
        if (
            snapshot.active_node_id == "explicit_final_action"
            and snapshot.completed_count == 4
            and current_outputs == (True, True, False)
        ):
            saw_latched_state_before_final_action = True
        if current_outputs != previous_outputs:
            transitions.append((snapshot.active_node_id, current_outputs))
            previous_outputs = current_outputs
        if snapshot.state == ProgramState.DONE:
            break
        if snapshot.state != ProgramState.RUNNING:
            pytest.fail(f"{action} simulation ended unexpectedly: {snapshot.state}: {snapshot.fault}")
        clock.advance(0.01)
    else:
        pytest.fail(f"Suction followed by {action} did not complete")

    assert saw_latched_state_before_final_action
    assert snapshot.digital_outputs[:3] == expected
    latched_index = next(
        index for index, (_, outputs) in enumerate(transitions)
        if outputs == (True, True, False)
    )
    post_suction_transitions = transitions[latched_index + 1:]
    assert post_suction_transitions == [
        ("explicit_final_action", outputs) for outputs in expected_explicit_transitions
    ]


def test_wait_di_times_out_and_requires_explicit_reset(example):
    clock = ManualClock()
    example["blocks"] = [{
        "id": "sensor_wait",
        "type": "wait_di",
        "channel": 2,
        "expected": True,
        "stable_ms": 0,
        "timeout_ms": 1000,
    }]
    sim = SimulationBackend(clock=clock)
    sim.load(example)
    sim.run()
    sim.tick()
    clock.advance(1.1)
    snapshot = sim.tick()
    assert snapshot.state == ProgramState.FAULT
    assert "timed out on DI2" in snapshot.fault
    with pytest.raises(RuntimeError, match="terminal"):
        sim.run()
    sim.reset()
    assert sim.snapshot().state == ProgramState.READY


def test_stop_aborts_without_replaying_on_run(example):
    sim = SimulationBackend(clock=ManualClock())
    sim.load(example)
    sim.run()
    sim.tick()
    sim.stop()
    assert sim.snapshot().state == ProgramState.ABORTED
    with pytest.raises(RuntimeError, match="Run is not allowed"):
        sim.run()


def test_simulation_implements_offline_backend_service(example):
    sim = SimulationBackend(clock=ManualClock())
    assert isinstance(sim, ProgramBackend)
    assert sim.mode == "simulation"
    assert sim.connect() is None

    compiled = sim.upload(example)
    assert compiled.instruction_count == sim.status().instruction_count
    loaded_events = sim.events()
    assert loaded_events[-1].run_id == 0
    assert "physical I/O is disabled" in loaded_events[-1].message


def test_simulation_rejects_nondefault_sequence_loop_count(example):
    example["sequence_loop_count"] = 0
    with pytest.raises(ValueError, match="sequence_loop_count"):
        SimulationBackend(clock=ManualClock()).upload(example)


@pytest.mark.parametrize(
    "node",
    [
        {"id": "group_do", "type": "set_do_group", "channels": [9], "value": True, "timeout_ms": 1000},
        {"id": "xy_counts", "type": "move_xy_counts", "point_id": "point_above_pick", "speed_rpm": 200, "acceleration": 100, "timeout_ms": 5000},
        {"id": "z_counts", "type": "move_z_counts", "point_id": "point_above_pick", "speed_rpm": 100, "acceleration": 80, "timeout_ms": 5000},
    ],
)
def test_simulation_rejects_direct_only_nodes_instead_of_ignoring_them(example, node):
    example["sequence_loop_count"] = 1
    example["points"][0]["encoder_counts"] = [-10, 20, 30]
    example["blocks"] = [node]
    with pytest.raises(ValueError, match="Direct PSoC node"):
        SimulationBackend(clock=ManualClock()).upload(example)


def test_run_identity_is_stable_for_resume_and_changes_for_next_run(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock, motion_duration_ms=10)
    sim.upload(example)
    sim.run()
    first_run_id = sim.status().run_id
    assert first_run_id > 0

    sim.tick()
    sim.pause()
    clock.advance(0.03)
    assert sim.tick().state == ProgramState.PAUSED
    sim.resume()
    assert sim.status().run_id == first_run_id

    sim.stop()
    sim.reset()
    sim.run()
    assert sim.status().run_id > first_run_id


def test_event_cursor_delivers_only_new_events_after_buffer_trimming(example):
    sim = SimulationBackend(clock=ManualClock(), event_limit=3)
    sim.upload(example)
    cursor = sim.events()[-1].sequence
    for channel in range(1, 8):
        sim.set_di(channel, True)

    current = sim.events(cursor)
    assert current
    assert all(event.sequence > cursor for event in current)
    assert [event.sequence for event in current] == sorted(event.sequence for event in current)
    assert len(sim.events()) == 3


def test_simulation_run_id_refuses_u32_rollover(example):
    sim = SimulationBackend(clock=ManualClock())
    sim.upload(example)
    sim._next_run_id = 0x1_0000_0000
    with pytest.raises(RuntimeError, match="run ID exhausted"):
        sim.run()


def test_program_can_wait_while_robot_state_is_done(example):
    move = example["blocks"][0]["children"][0]
    example["blocks"] = [move, {
        "id": "wait_sensor",
        "type": "wait_di",
        "channel": 2,
        "expected": True,
        "stable_ms": 0,
        "timeout_ms": 5000,
    }]
    clock = ManualClock()
    sim = SimulationBackend(clock=clock, motion_duration_ms=10)
    sim.upload(example)
    sim.run()
    sim.tick()
    clock.advance(0.03)

    waiting = sim.tick()
    assert waiting.state == ProgramState.RUNNING
    assert waiting.active_node_id == "wait_sensor"
    assert waiting.robot_state == RobotState.DONE


def test_draft_upload_cannot_replace_an_active_simulation_snapshot(example):
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.upload(example)
    original_nodes = sim.source_node_ids
    sim.run()
    active = sim.tick()
    assert active.active_node_id == "move_above_pick"

    changed_draft = json.loads(json.dumps(example))
    changed_draft["blocks"] = [{"id": "new_wait", "type": "wait_time", "duration_ms": 10}]
    changed_draft["revision"] += 1
    with pytest.raises(RuntimeError, match="Cannot replace the uploaded simulation snapshot"):
        sim.upload(changed_draft)

    unchanged = sim.status()
    assert unchanged.state == ProgramState.RUNNING
    assert unchanged.active_node_id == "move_above_pick"
    assert sim.source_node_ids == original_nodes


def _single_move(example):
    move = example["blocks"][0]["children"][0]
    example["blocks"] = [move]
    return move


def test_motion_acceptance_ack_is_separate_from_correlated_terminal_result(example):
    clock = ManualClock()
    _single_move(example)
    sim = SimulationBackend(clock=clock, action_ack_delay_ms=50, motion_duration_ms=100)
    sim.upload(example)
    sim.run()

    dispatched = sim.tick()
    action_id = dispatched.action_id
    assert action_id > 0
    assert dispatched.action_phase == ActionPhase.WAIT_ACCEPT
    assert dispatched.action_result == ActionResult.NONE

    clock.advance(0.06)
    accepted = sim.tick()
    assert accepted.state == ProgramState.RUNNING
    assert accepted.action_id == action_id
    assert accepted.action_phase == ActionPhase.WAIT_TERMINAL
    assert accepted.action_result == ActionResult.NONE
    assert accepted.robot_state == RobotState.MOVING

    clock.advance(0.11)
    terminal = sim.tick()
    assert terminal.state == ProgramState.DONE
    assert terminal.action_id == action_id
    assert terminal.action_phase == ActionPhase.SUCCESS
    assert terminal.action_result == ActionResult.SUCCESS
    correlated = [event for event in terminal.events if event.action_id == action_id]
    assert [event.level for event in correlated] == ["dispatch", "accepted", "terminal"]
    assert all(event.node_id == "move_above_pick" for event in correlated)


def test_rejected_action_is_reported_on_its_source_node(example):
    clock = ManualClock()
    _single_move(example)
    sim = SimulationBackend(clock=clock, action_ack_delay_ms=10)
    sim.load(example)
    sim.inject_fault("move_above_pick", SimulationFault.REJECT)
    sim.run()
    sim.tick()
    clock.advance(0.02)

    snapshot = sim.tick()
    assert snapshot.state == ProgramState.FAULT
    assert snapshot.action_phase == ActionPhase.FAILURE
    assert snapshot.action_result == ActionResult.REJECTED
    assert snapshot.robot_state == RobotState.IDLE
    error = next(event for event in snapshot.events if event.level == "error")
    assert error.node_id == "move_above_pick"
    assert error.action_id == snapshot.action_id


def test_terminal_timeout_and_stale_feedback_fault_are_not_success(example):
    clock = ManualClock()
    move = _single_move(example)
    move["timeout_ms"] = 1000
    sim = SimulationBackend(clock=clock, action_ack_delay_ms=1, motion_duration_ms=10)
    sim.load(example)
    sim.inject_fault("move_above_pick", SimulationFault.TIMEOUT)
    sim.run()
    sim.tick()
    clock.advance(0.002)
    accepted = sim.tick()
    assert accepted.action_phase == ActionPhase.WAIT_TERMINAL
    clock.advance(1.01)
    timed_out = sim.tick()
    assert timed_out.state == ProgramState.FAULT
    assert timed_out.action_result == ActionResult.TIMEOUT
    assert "terminal result" in timed_out.fault

    sim.reset()
    sim.inject_fault("move_above_pick", SimulationFault.STALE_FEEDBACK)
    sim.run()
    sim.tick()
    clock.advance(0.002)
    assert sim.tick().action_phase == ActionPhase.WAIT_TERMINAL
    clock.advance(0.02)
    stale = sim.tick()
    assert stale.state == ProgramState.FAULT
    assert stale.action_result == ActionResult.FAULT
    assert "stale feedback" in stale.fault
    assert "move_above_pick" == next(event.node_id for event in stale.events if event.level == "error")


def test_link_loss_prevents_acceptance_and_late_ack_is_ignored(example):
    clock = ManualClock()
    move = _single_move(example)
    move["timeout_ms"] = 100
    sim = SimulationBackend(clock=clock, action_ack_delay_ms=10)
    sim.load(example)
    sim.inject_fault("move_above_pick", SimulationFault.LINK_LOSS)
    sim.run()
    sim.tick()
    lost = sim.tick()
    assert lost.state == ProgramState.FAULT
    assert lost.action_phase == ActionPhase.FAILURE
    assert lost.action_result == ActionResult.FAULT
    assert not any(event.level == "accepted" for event in lost.events)

    sim.reset()
    sim.inject_fault("move_above_pick", SimulationFault.LATE_ACK, late_ack_delay_ms=50)
    sim.run()
    sim.tick()
    clock.advance(0.101)
    timed_out = sim.tick()
    action_id = timed_out.action_id
    assert timed_out.state == ProgramState.FAULT
    assert timed_out.action_result == ActionResult.TIMEOUT
    assert not any(event.action_id == action_id and event.level == "warning" for event in timed_out.events)

    clock.advance(0.05)
    after_late_ack = sim.tick()
    late_ack = next(event for event in after_late_ack.events if "Late acceptance ACK" in event.message)
    assert late_ack.action_id == action_id
    assert late_ack.node_id == "move_above_pick"
    assert after_late_ack.state == ProgramState.FAULT


def test_controller_restart_after_ack_invalidates_pending_terminal(example):
    clock = ManualClock()
    _single_move(example)
    sim = SimulationBackend(clock=clock, action_ack_delay_ms=1)
    sim.load(example)
    sim.inject_fault("move_above_pick", SimulationFault.RESTART)
    sim.run()
    sim.tick()
    clock.advance(0.002)

    restarted = sim.tick()
    assert restarted.state == ProgramState.FAULT
    assert restarted.action_phase == ActionPhase.FAILURE
    assert restarted.action_result == ActionResult.FAULT
    assert restarted.robot_state == RobotState.FAULT
    assert any(event.level == "accepted" for event in restarted.events)
    error = next(event for event in restarted.events if event.level == "error")
    assert error.node_id == "move_above_pick"
    assert error.action_id == restarted.action_id


def test_virtual_di_can_be_changed_during_wait_di(example):
    example["blocks"] = [{
        "id": "wait_for_part",
        "type": "wait_di",
        "channel": 3,
        "expected": True,
        "stable_ms": 0,
        "timeout_ms": 1000,
    }]
    clock = ManualClock()
    sim = SimulationBackend(clock=clock)
    sim.upload(example)
    sim.run()
    assert sim.tick().active_node_id == "wait_for_part"
    sim.set_di(3, True)
    done = sim.tick()
    assert done.digital_inputs[2] is True
    assert done.state == ProgramState.DONE


def test_fault_injection_rejects_unknown_node_and_clears_explicitly(example):
    sim = SimulationBackend(clock=ManualClock())
    with pytest.raises(RuntimeError, match="Load a simulation program"):
        sim.inject_fault("move_above_pick", SimulationFault.REJECT)
    sim.load(example)
    with pytest.raises(ValueError, match="Unknown simulation source node"):
        sim.inject_fault("not_a_node", SimulationFault.REJECT)
    sim.inject_fault("move_above_pick", SimulationFault.REJECT)
    sim.clear_fault_injections()
    sim.run()
    assert sim.tick().action_phase == ActionPhase.WAIT_ACCEPT
