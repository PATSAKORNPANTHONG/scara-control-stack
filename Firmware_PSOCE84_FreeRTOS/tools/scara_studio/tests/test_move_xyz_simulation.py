from __future__ import annotations

from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.events import ActionResult, RuntimeEventKind
from scara_studio.sfc.simulation import SfcSimulation


def _point(point_id: str, counts: tuple[int, int, int]) -> dict[str, object]:
    return {
        "id": point_id,
        "name": point_id,
        "encoder_counts": list(counts),
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }


def _xyz(point_id: str, action_id: str) -> dict[str, object]:
    return {
        "id": action_id,
        "type": "move_xyz_counts",
        "point_id": point_id,
        "speed_rpm": 100,
        "acceleration": 10,
        "timeout_ms": 1000,
    }


def _chart(action: dict[str, object], points: list[dict[str, object]]) -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "xyzSimulation",
            "name": "XYZ simulation",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": points,
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Move XYZ",
                    "entry_actions": [action],
                    "step_timeout_ms": 10000,
                }
            ],
            "transitions": [],
        }
    )


def _finish_action(simulation: SfcSimulation, *, end_ms: int) -> None:
    simulation.start(0)
    simulation.tick(2)  # Accept the action ACK before its motion endpoint is due.
    simulation.tick(end_ms)


def test_xyz_count_move_updates_all_three_encoder_axes() -> None:
    target = (-123, 456, -789)
    simulation = SfcSimulation(
        _chart(_xyz("target", "moveXYZ"), [_point("target", target)]),
        motion_duration_ms=5,
        action_ack_delay_ms=2,
        action_terminal_delay_ms=3,
    )

    _finish_action(simulation, end_ms=10)
    snapshot = simulation.snapshot()

    assert snapshot.encoder_counts == target
    assert any(
        event.kind is RuntimeEventKind.ACTION_COMPLETED
        and event.action_result is ActionResult.MOTION_DONE
        for event in snapshot.runtime.events
    )


def test_xyz_count_moves_inside_repeat_are_scheduled_and_apply_all_axes() -> None:
    first = (-10, 20, -30)
    last = (40, -50, 60)
    repeat = {
        "id": "repeatXYZ",
        "type": "repeat",
        "count": 2,
        "children": [
            _xyz("first", "moveFirst"),
            _xyz("last", "moveLast"),
        ],
    }
    simulation = SfcSimulation(
        _chart(repeat, [_point("first", first), _point("last", last)]),
        motion_duration_ms=5,
        action_ack_delay_ms=2,
        action_terminal_delay_ms=3,
    )

    _finish_action(simulation, end_ms=34)
    snapshot = simulation.snapshot()

    assert snapshot.encoder_counts == last
    assert any(
        event.kind is RuntimeEventKind.ACTION_COMPLETED
        and event.action_ticket is not None
        and event.action_ticket.action_id == "repeatXYZ"
        and event.action_result is ActionResult.MOTION_DONE
        for event in snapshot.runtime.events
    )
