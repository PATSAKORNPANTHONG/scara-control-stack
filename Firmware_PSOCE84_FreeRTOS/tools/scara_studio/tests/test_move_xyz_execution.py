from __future__ import annotations

from dataclasses import dataclass, field

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.events import ActionResult, RuntimeEventKind
from scara_studio.sfc.hosted_adapter import StudioHostedSfcAdapter
from scara_studio.sfc.runtime import SfcRuntime
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


def _xyz_action() -> dict[str, object]:
    return {
        "id": "moveXYZ",
        "type": "move_xyz_counts",
        "point_id": "targetCounts",
        "speed_rpm": 120,
        "acceleration": 10,
        "timeout_ms": 1000,
    }


def _point() -> dict[str, object]:
    return {
        "id": "targetCounts",
        "name": "XYZ encoder target",
        "encoder_counts": [-100, 200, -300],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }


def _direct_document() -> dict[str, object]:
    return {
        "schema_version": 1,
        "document_id": "xyz_execution_test",
        "name": "XYZ execution test",
        "revision": 1,
        "simulation_only": False,
        "machine_binding": {
            "machine_id": "unit100",
            "calibration_fingerprint": "00000000",
            "tool_fingerprint": "00000000",
            "verified_at": "2026-10-12T00:00:00Z",
        },
        "execution_mode": "direct_psoc",
        "points": [_point()],
        "tools": [],
        "blocks": [_xyz_action()],
    }


def _chart() -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "xyzHostedChart",
            "name": "XYZ hosted chart",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": [_point()],
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Move all axes",
                    "entry_actions": [_xyz_action()],
                    "step_timeout_ms": 5000,
                }
            ],
            "transitions": [],
        }
    )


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
    online_mask: int = 0x07
    axis_status: tuple[int, int, int] = (1, 1, 1)
    actual_counts: tuple[int, int, int] = (-100, 200, -300)
    map_supported: bool = True
    input_word_received_monotonic_s: tuple[float | None, ...] = ()
    source_age_ms: dict[int, int] = field(default_factory=dict)
    checked_status_axes: list[int] = field(default_factory=list)
    checked_motion_axes: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.input_word_received_monotonic_s:
            self.input_word_received_monotonic_s = (self.received_monotonic_s,) * 125

    def input_word_fresh(self, offset: int, now: float, *, max_age_ms: int = 700) -> bool:
        received = self.input_word_received_monotonic_s[offset]
        return (
            received is not None
            and offset not in self.source_age_ms
            and 0 <= (now - received) * 1000 < max_age_ms
        )

    def effective_source_age_ms(self, offset: int, now: float) -> int | None:
        received = self.input_word_received_monotonic_s[offset]
        if received is None:
            return None
        return self.source_age_ms.get(offset, 0) + int((now - received) * 1000)

    def axis_status_fresh(self, axis: int, now: float) -> bool:
        self.checked_status_axes.append(axis)
        age = self.effective_source_age_ms(91 + axis, now)
        return bool(self.map_supported and age is not None and age < 700)

    def motion_fresh(self, axis: int, now: float) -> bool:
        self.checked_motion_axes.append(axis)
        age = self.effective_source_age_ms(120, now)
        return bool(
            self.map_supported
            and age is not None
            and age < 700
            and all(self.input_word_fresh(offset, now) for offset in range(100, 106))
            and self.axis_status_fresh(axis, now)
            and self.online_mask & (1 << axis)
        )


class _RunnerHarness:
    def __init__(self) -> None:
        self.now = 10.0
        self.snapshot = _MotionSnapshot(self.now)
        self.actions: list[tuple[str, tuple[object, ...], str]] = []
        self.statuses = []
        self.session = (object(), 1)
        self.identity: _MotionIdentity | None = _MotionIdentity(41, 1, 0x07, 1)

    def runner(self) -> DirectPsocSequenceRunner:
        return DirectPsocSequenceRunner(
            queue_action=lambda kind, *args, token: self._queue(kind, args, token),
            snapshot_supplier=lambda: self.snapshot,
            precondition=lambda **_kwargs: None,
            stop_allowed=lambda: True,
            disarm_allowed=lambda: True,
            session_supplier=lambda: self.session,
            motion_identity_supplier=lambda: self.identity,
            armed_supplier=lambda: True,
            status_changed=self.statuses.append,
            monotonic=lambda: self.now,
        )

    def _queue(self, kind: str, args: tuple[object, ...], token: str) -> bool:
        self.actions.append((kind, args, token))
        return True


def test_xyz_direct_motion_uses_mask_seven_and_requires_done_then_idle() -> None:
    harness = _RunnerHarness()
    runner = harness.runner()

    assert runner.start(_direct_document(), confirmed_exclusive_control=True)
    assert harness.actions[0][:2] == (
        "move_counts", (0x07, (-100, 200, -300), 120, 10, 1000)
    )

    harness.identity = _MotionIdentity(42, 1, 0x07, 1)
    assert runner.on_action_finished(harness.actions[0][2], True, "write confirmed")
    harness.now += 0.001
    harness.snapshot = _MotionSnapshot(harness.now)
    runner.tick()

    assert runner.state == "running"
    assert set(harness.snapshot.checked_status_axes) == {0, 1, 2}
    assert set(harness.snapshot.checked_motion_axes) == {0, 1, 2}

    assert runner.on_service_idle(
        "done", motion_identity=harness.identity, service_session=harness.session
    )
    runner.tick()

    assert runner.state == "completed"
    assert [action[0] for action in harness.actions] == ["move_counts"]


def test_xyz_direct_motion_stops_when_j3_feedback_is_stale() -> None:
    harness = _RunnerHarness()
    runner = harness.runner()
    assert runner.start(_direct_document(), confirmed_exclusive_control=True)

    harness.identity = _MotionIdentity(42, 1, 0x07, 1)
    assert runner.on_action_finished(harness.actions[0][2], True, "write confirmed")
    harness.now += 0.001
    harness.snapshot = _MotionSnapshot(harness.now, source_age_ms={93: 700})
    runner.tick()

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions] == ["move_counts", "stop"]


def test_xyz_sfc_action_is_a_motion_and_hosted_preflight_accepts_it() -> None:
    chart = _chart()
    action = chart.steps[0].entry_actions[0]
    runner = _RunnerHarness().runner()
    adapter = StudioHostedSfcAdapter(
        chart,
        runner=runner,
        session_supplier=lambda: ("control", 1),
        connection_session_supplier=lambda: ("transport", 1),
        runtime_session_id_supplier=lambda: "runtime-session",
        observation_supplier=lambda: None,
        status_changed=lambda _status: None,
        backend_mode="direct_psoc",
    )

    assert StudioHostedSfcAdapter._contains_motion(action)
    assert adapter._lower_action(action) == _xyz_action()
    assert adapter._child_documents["moveXYZ"]["blocks"] == [_xyz_action()]


def test_xyz_sfc_runtime_does_not_complete_on_ack_or_done_without_idle() -> None:
    chart = _chart()
    runtime = SfcRuntime(chart, session_id="runtime-session", expected_map_version=8)
    runtime.start(0, "runtime-session")
    dispatched = runtime.tick(1)
    ticket = dispatched.active_action_ticket
    assert ticket is not None
    assert runtime.accept(ticket, now_ms=2)

    assert runtime.complete(ticket, now_ms=3, result=ActionResult.WRITE_ACK)
    assert runtime.snapshot().active_action_ticket == ticket
    assert runtime.complete(
        ticket, now_ms=4, result=ActionResult.MOTION_DONE, settled_idle=False
    )
    assert runtime.snapshot().active_action_ticket == ticket
    assert runtime.complete(
        ticket, now_ms=5, result=ActionResult.MOTION_DONE, settled_idle=True
    )
    assert runtime.snapshot().actions_done


def test_codesys_sequence_preflight_requires_all_xyz_axes_in_nested_repeat() -> None:
    document = {
        "blocks": [
            {
                "id": "repeatXYZ",
                "type": "repeat",
                "count": 2,
                "children": [_xyz_action()],
            }
        ]
    }

    assert DirectPsocPanel._sequence_motion_mask(document) == 0x07

