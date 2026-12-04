from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.psoc_direct import CMD_MOVE_J
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.di_adapter import DIRECT_DI_MAP_VERSION
from scara_studio.sfc.events import RuntimeState
from scara_studio.sfc.hosted_adapter import HostedSfcState, StudioHostedSfcAdapter
from scara_studio.sfc.inputs import DIObservation
from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker


def _set_do(action_id: str, channel: int, value: bool = True) -> dict:
    return {
        "id": action_id,
        "type": "set_do",
        "channel": channel,
        "value": value,
        "timeout_ms": 1000,
    }


def _step(step_id: str, *actions: dict) -> dict:
    return {
        "id": step_id,
        "name": step_id,
        "entry_actions": list(actions),
        "step_timeout_ms": 10_000,
    }


def _point(*, counts: list[int] | None = None, pose_mm: dict | None = None) -> dict:
    point = {
        "id": "target",
        "name": "Target",
        "provenance": {"source": "simulation", "calibration_fingerprint": None},
    }
    if counts is not None:
        point["encoder_counts"] = counts
    if pose_mm is not None:
        point["pose_mm"] = pose_mm
    return point


def _chart(
    *steps: dict,
    points: tuple[dict, ...] = (),
    transitions: tuple[dict, ...] = (),
) -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "codesysHostedChart",
            "name": "CODESYS hosted service test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": steps[0]["id"],
            "points": list(points),
            "tools": [],
            "steps": list(steps),
            "transitions": list(transitions),
        }
    )


def _count_action(action_id: str, kind: str) -> dict:
    return {
        "id": action_id,
        "type": kind,
        "point_id": "target",
        "speed_rpm": 120,
        "acceleration": 45,
        "timeout_ms": 5000,
    }


def _di_chart() -> SFCChart:
    return _chart(
        _step("waitForInput"),
        _step("afterInput", _set_do("doAfterInput", 1)),
        transitions=(
            {
                "id": "advanceOnInput",
                "from": "waitForInput",
                "to": "afterInput",
                "guard": {"kind": "level", "channel": 1, "expected": True},
                "stable_ms": 0,
                "wait_timeout_ms": 5000,
                "priority": 0,
            },
        ),
    )


class _FakeOpcUaCountService:
    """Offline stand-in for the panel worker's existing OPC UA service surface."""

    def __init__(self, *, release_owner) -> None:
        self.calls: list[tuple] = []
        self.motion_identity = None
        self._release_owner = release_owner

    def write_do(self, channel: int, value: bool | int) -> None:
        self.calls.append(("write_do", channel, value))

    def move_counts(
        self,
        axis_mask: int,
        targets: tuple[int, int, int],
        rpm: int,
        acceleration: int,
        timeout_ms: int,
    ) -> None:
        self.calls.append(("move_counts", axis_mask, targets, rpm, acceleration, timeout_ms))
        self.motion_identity = SimpleNamespace(
            sequence=1,
            command_code=CMD_MOVE_J,
            axis_mask=axis_mask,
            session_generation=1,
        )

    def submit(self, command: str, axis: int = 0) -> None:
        self.calls.append(("submit", command, axis))

    def disarm(self) -> None:
        self.calls.append(("disarm",))
        self._release_owner()


class _CodesysHostedHarness:
    """Real hosted adapter, runner and worker action router; fake only the service."""

    def __init__(self) -> None:
        self.now_ms = 1000
        self.control_session: object | None = ("codesys-owner", 7)
        self.connection_session: object = ("opcua-connection", 1)
        self.runtime_session_id: str | None = "codesys-runtime-session-1"
        self.observation: DIObservation | None = None
        self.actions: list[tuple[str, tuple[object, ...], str]] = []
        self.statuses = []
        self.adapter: StudioHostedSfcAdapter | None = None
        self.worker = SimpleNamespace(_armed=True, _action_pending=False)
        self.service = _FakeOpcUaCountService(
            release_owner=lambda: setattr(self, "control_session", None)
        )
        self.runner = DirectPsocSequenceRunner(
            queue_action=self._queue_action,
            snapshot_supplier=lambda: None,
            precondition=lambda **_kwargs: None,
            stop_allowed=lambda: True,
            disarm_allowed=lambda: self.control_session is not None,
            session_supplier=lambda: self.control_session,
            connection_session_supplier=lambda: self.connection_session,
            motion_identity_supplier=lambda: self.service.motion_identity,
            armed_supplier=lambda: True,
            status_changed=self._runner_status_changed,
            backend_mode="codesys",
            monotonic=lambda: self.now_ms / 1000,
        )

    def _queue_action(self, kind: str, *args: object, token: str) -> bool:
        self.actions.append((kind, args, token))
        return True

    def _runner_status_changed(self, status) -> None:
        if self.adapter is not None:
            self.adapter.on_child_status(status)

    def make_adapter(self, chart: SFCChart) -> StudioHostedSfcAdapter:
        self.adapter = StudioHostedSfcAdapter(
            chart,
            runner=self.runner,
            session_supplier=lambda: self.control_session,
            connection_session_supplier=lambda: self.connection_session,
            runtime_session_id_supplier=lambda: self.runtime_session_id,
            observation_supplier=lambda: self.observation,
            status_changed=self.statuses.append,
            backend_mode="codesys",
            clock_ms=lambda: self.now_ms,
            physical_dispatch_authorized=True,
            authorized_backend="codesys",
        )
        return self.adapter

    def dispatch(self, queued_action: tuple[str, tuple[object, ...], str]):
        return _DirectPsocWorker._handle_action(self.worker, self.service, queued_action)

    def acknowledge(self, queued_action: tuple[str, tuple[object, ...], str]) -> bool:
        response = self.dispatch(queued_action)
        token, ok, message, _kind = response
        assert token == queued_action[2]
        assert ok, message
        return self.runner.on_action_finished(token, ok, message)


def _observation(
    harness: _CodesysHostedHarness,
    *,
    sequence: int,
    image: int,
    received_at_ms: int,
    source_age_ms: int = 0,
    session_id: str | None = None,
    boot_epoch: str = "plc-boot-1",
) -> DIObservation:
    return DIObservation(
        session_id=session_id or harness.runtime_session_id,
        boot_epoch=boot_epoch,
        sample_sequence=sequence,
        source_timestamp_ms=received_at_ms,
        image=image,
        valid=True,
        source_age_ms=source_age_ms,
        received_at_ms=received_at_ms,
        map_version=DIRECT_DI_MAP_VERSION,
    )


@pytest.mark.parametrize(
    ("action_kind", "expected_mask"),
    (("move_xy_counts", 0x03), ("move_z_counts", 0x04)),
)
def test_codesys_hosted_count_moves_use_explicit_profile_and_existing_service(
    action_kind: str, expected_mask: int
) -> None:
    harness = _CodesysHostedHarness()
    counts = [101_234, -205_678, 30_456]
    chart = _chart(
        _step("move", _count_action("countMove", action_kind)),
        points=(_point(counts=counts),),
    )
    adapter = harness.make_adapter(chart)

    child = adapter._child_documents["countMove"]
    assert child["execution_mode"] == "codesys"
    assert child["codesys_execution"] == "encoder_counts"
    assert child["points"][0]["encoder_counts"] == counts
    assert adapter.start(harness.now_ms)

    kind, args, token = harness.actions[0]
    assert kind == "move_counts"
    assert args == (expected_mask, tuple(counts), 120, 45, 5000)
    assert harness.acknowledge(harness.actions[0])
    assert harness.service.calls == [
        ("move_counts", expected_mask, tuple(counts), 120, 45, 5000)
    ]
    assert harness.runner.owns_token(token)
    assert harness.runner.state == "running"  # Mailbox acceptance is not motion DONE.
    assert adapter.state is HostedSfcState.RUNNING


def test_codesys_hosted_do1_through_do4_use_existing_offset_service_calls() -> None:
    harness = _CodesysHostedHarness()
    actions = tuple(_set_do(f"do{channel}", channel) for channel in range(1, 5))
    adapter = harness.make_adapter(_chart(_step("outputs", *actions)))

    assert adapter.start(harness.now_ms)
    for action_index in range(4):
        queued = harness.actions[action_index]
        assert queued[0] == "write_do"
        assert harness.acknowledge(queued)
        harness.runner.tick()
        harness.now_ms += 1
        adapter.tick(harness.now_ms)

    assert harness.service.calls == [
        ("write_do", channel_offset, True) for channel_offset in range(4)
    ]
    assert adapter.state is HostedSfcState.COMPLETED
    assert harness.runner.state == "completed"


@pytest.mark.parametrize("bad_kind", ("millimetre_move", "missing_counts"))
def test_codesys_whole_chart_preflight_rejects_mm_or_missing_counts_before_first_do(
    bad_kind: str,
) -> None:
    harness = _CodesysHostedHarness()
    if bad_kind == "millimetre_move":
        bad_action = {
            "id": "millimetreMove",
            "type": "move_z",
            "z_mm": 12.5,
            "speed_rpm": 100,
            "acceleration": 40,
            "timeout_ms": 5000,
        }
        points = ()
    else:
        bad_action = _count_action("missingCounts", "move_xy_counts")
        points = (_point(counts=[10, 20, 30], pose_mm={"x": 12.5, "y": 20.0, "z": 0.0}),)
    chart = _chart(
        _step("first", _set_do("earlierDo", 1)),
        _step("later", bad_action),
        points=points,
        transitions=(
            {
                "id": "advance",
                "from": "first",
                "to": "later",
                "guard": {"kind": "always"},
                "stable_ms": 0,
                "wait_timeout_ms": 5000,
                "priority": 0,
            },
        ),
    )
    if bad_kind == "missing_counts":
        chart = replace(
            chart,
            points=(replace(chart.points[0], encoder_counts=None),),
        )

    expected_message = (
        "does not support SFC action type 'move_z'"
        if bad_kind == "millimetre_move"
        else "has no encoder_counts"
    )
    with pytest.raises(ValueError, match=expected_message):
        harness.make_adapter(chart)

    assert harness.actions == []
    assert harness.service.calls == []


def test_codesys_hosted_stale_di_cannot_advance_chart_or_dispatch_do() -> None:
    harness = _CodesysHostedHarness()
    adapter = harness.make_adapter(_di_chart())
    assert adapter.start(harness.now_ms)

    harness.observation = _observation(
        harness,
        sequence=1,
        image=0x0001,
        received_at_ms=harness.now_ms,
        source_age_ms=700,
    )
    adapter.tick(harness.now_ms)

    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.FAULTED
    assert adapter.runtime_snapshot.active_step_id == "waitForInput"
    assert not any(kind == "write_do" for kind, _args, _token in harness.actions)
    assert harness.service.calls == []


def test_codesys_hosted_boot_epoch_change_cannot_advance_waiting_transition() -> None:
    harness = _CodesysHostedHarness()
    adapter = harness.make_adapter(_di_chart())
    assert adapter.start(harness.now_ms)

    harness.observation = _observation(
        harness, sequence=1, image=0, received_at_ms=harness.now_ms
    )
    adapter.tick(harness.now_ms)
    harness.now_ms += 1
    harness.observation = _observation(
        harness,
        sequence=2,
        image=0x0001,
        received_at_ms=harness.now_ms,
        boot_epoch="plc-boot-2",
    )
    adapter.tick(harness.now_ms)

    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.FAULTED
    assert adapter.runtime_snapshot.active_step_id == "waitForInput"
    assert not any(kind == "write_do" for kind, _args, _token in harness.actions)


@pytest.mark.parametrize("identity", ("control", "connection", "runtime"))
def test_codesys_hosted_chart_does_not_outlive_captured_lease_identity(identity: str) -> None:
    harness = _CodesysHostedHarness()
    adapter = harness.make_adapter(_di_chart())
    assert adapter.start(harness.now_ms)

    if identity == "control":
        harness.control_session = ("codesys-owner", 8)
    elif identity == "connection":
        harness.connection_session = ("opcua-connection", 2)
    else:
        harness.runtime_session_id = "codesys-runtime-session-2"
    adapter.tick(harness.now_ms)

    assert adapter.state is HostedSfcState.FAILED
    assert adapter.active is False
    assert not any(kind in {"write_do", "move_counts", "stop"} for kind, _args, _token in harness.actions)
    assert harness.service.calls == []


def test_codesys_hosted_stop_is_one_shot_and_requires_its_correlated_release() -> None:
    harness = _CodesysHostedHarness()
    adapter = harness.make_adapter(_chart(_step("output", _set_do("do1", 1))))
    assert adapter.start(harness.now_ms)

    # The OPC UA service response for the initial write is acknowledged, but
    # the chart remains owned until its runner tick reports child completion.
    write_action = harness.actions[0]
    write_response = harness.dispatch(write_action)
    assert write_response[1] is True
    assert harness.runner.on_action_finished(*write_response[:3])
    assert harness.runner.state == "running"
    assert adapter.stop(harness.now_ms, "operator_stop")

    stop_action = harness.actions[-1]
    assert stop_action[0] == "stop"
    stop_response = harness.dispatch(stop_action)
    assert stop_response[1] is True
    assert harness.runner.on_action_finished("wrong-stop-token", True, "late ACK") is False
    assert harness.runner.state == "stopping"
    assert [call for call in harness.service.calls if call[0] == "submit"] == [
        ("submit", "stop", 0)
    ]

    assert harness.runner.on_action_finished(*stop_response[:3])
    disarm_action = harness.actions[-1]
    assert disarm_action[0] == "disarm"
    disarm_response = harness.dispatch(disarm_action)
    assert disarm_response[1] is True
    assert harness.runner.on_action_finished(*disarm_response[:3])
    assert harness.runner.on_action_finished(*stop_response[:3]) is False

    assert adapter.state is HostedSfcState.STOPPED
    assert harness.runner.state == "stopped"


def test_codesys_host_waits_for_correlated_disarm_after_same_transport_releases_owner() -> None:
    harness = _CodesysHostedHarness()
    adapter = harness.make_adapter(_chart(_step("output", _set_do("do1", 1))))
    assert adapter.start(harness.now_ms)

    write_action = harness.actions[0]
    write_response = harness.dispatch(write_action)
    assert write_response[1] is True
    assert harness.runner.on_action_finished(*write_response[:3])
    assert adapter.stop(harness.now_ms, "operator_stop")

    stop_response = harness.dispatch(harness.actions[-1])
    assert stop_response[1] is True
    assert harness.runner.on_action_finished(*stop_response[:3])
    disarm_response = harness.dispatch(harness.actions[-1])
    assert disarm_response[1] is True
    assert harness.control_session is None
    assert harness.connection_session == ("opcua-connection", 1)

    # The service has released its owner locally, but the correlated disarm
    # result has not reached the sequence runner yet.
    adapter.tick(harness.now_ms)

    assert adapter.state is HostedSfcState.STOPPING
    assert harness.runner.state == "stopping"
    assert not harness.runner.stop_terminal_confirmed

    assert harness.runner.on_action_finished(*disarm_response[:3])
    assert adapter.state is HostedSfcState.STOPPED
    assert harness.runner.state == "stopped"
    assert harness.runner.stop_terminal_confirmed
    assert harness.runner.stop_terminal_confirmed
    assert sum(call[0] == "submit" and call[1] == "stop" for call in harness.service.calls) == 1
    assert harness.service.calls[-1] == ("disarm",)
