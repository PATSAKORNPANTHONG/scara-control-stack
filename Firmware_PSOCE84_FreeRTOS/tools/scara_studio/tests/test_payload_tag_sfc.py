from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.payload_tag import (
    PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG,
    PAYLOAD_TAG_MASS_KNOWN_FLAG,
)
from scara_studio.psoc_direct import CMD_MOVE_J, MOTION_DONE
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.hosted_adapter import StudioHostedSfcAdapter


def _move_z(
    action_id: str,
    point_id: str,
    *,
    payload_capture: dict[str, object] | None = None,
) -> dict[str, object]:
    action: dict[str, object] = {
        "id": action_id,
        "type": "move_z_counts",
        "point_id": point_id,
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 5000,
    }
    if payload_capture is not None:
        action["payload_capture"] = payload_capture
    return action


def _payload_capture(mass_g: float, mass_known: bool = True) -> dict[str, object]:
    return {"mass_g": mass_g, "mass_known": mass_known}


def _explicit_tag(action_id: str, phase: str) -> dict[str, object]:
    return {
        "id": action_id,
        "type": "payload_tag",
        "phase": phase,
        "mass_g": 0.0,
        "mass_known": False,
        "timeout_ms": 5000,
    }


def _chart_mapping() -> dict[str, object]:
    return {
        "schema_version": 2,
        "program_kind": "sfc",
        "chart_id": "captureChart",
        "name": "Capture before Z moves",
        "revision": 3,
        "execution_owner": "studio_hosted",
        "initial_step_id": "pickZ",
        "points": [
            {
                "id": "pickPoint",
                "name": "Pick height",
                "encoder_counts": [10, 20, 30],
                "provenance": {"source": "manual", "calibration_fingerprint": None},
            },
            {
                "id": "placePoint",
                "name": "Place height",
                "encoder_counts": [10, 20, 40],
                "provenance": {"source": "manual", "calibration_fingerprint": None},
            },
        ],
        "tools": [],
        "steps": [
            {
                "id": "pickZ",
                "name": "Pick move",
                "entry_actions": [
                    _move_z(
                        "moveToPick",
                        "pickPoint",
                        payload_capture=_payload_capture(18.125),
                    )
                ],
                "step_timeout_ms": 10_000,
            },
            {
                "id": "placeZ",
                "name": "Place move",
                "entry_actions": [
                    _move_z(
                        "moveToPlace",
                        "placePoint",
                        payload_capture=_payload_capture(20.250),
                    )
                ],
                "step_timeout_ms": 10_000,
            },
        ],
        "transitions": [
            {
                "id": "picked",
                "from": "pickZ",
                "to": "placeZ",
                "guard": {"kind": "timer", "duration_ms": 1},
                "stable_ms": 0,
                "wait_timeout_ms": 5000,
                "priority": 0,
            }
        ],
    }


def _chart() -> SFCChart:
    return SFCChart.from_mapping(_chart_mapping())


@dataclass(frozen=True)
class _MotionIdentity:
    sequence: int
    command_code: int
    axis_mask: int
    session_generation: int


class _FreshDoneSnapshot:
    def __init__(self, identity: _MotionIdentity, received_at_s: float) -> None:
        self.map_supported = True
        self.motion_state = MOTION_DONE
        self.motion_fault = 0
        self.accepted_sequence = identity.sequence
        self.active_command = CMD_MOVE_J
        self.online_mask = identity.axis_mask
        self.axis_status = (0, 0, 1)
        self.actual_counts = (10, 20, 30)
        self.received_monotonic_s = received_at_s

    @staticmethod
    def input_word_fresh(_offset: int, _now: float, *, max_age_ms: int) -> bool:
        return max_age_ms > 0

    @staticmethod
    def axis_status_fresh(_axis: int, _now: float) -> bool:
        return True

    @staticmethod
    def motion_fresh(_axis: int, _now: float) -> bool:
        return True

    @staticmethod
    def effective_source_age_ms(_offset: int, _now: float) -> int:
        return 0


class _Harness:
    def __init__(self, *, backend_mode: str = "direct_psoc") -> None:
        self.now_ms = 1000
        self.control_session = ("control", 1)
        self.connection_session = ("transport", 1)
        self.actions: list[tuple[str, tuple[object, ...], str]] = []
        self.motion_identity: _MotionIdentity | None = None
        self.snapshot: object | None = None
        self.move_sequence = 40
        self.adapter: StudioHostedSfcAdapter | None = None
        self.runner = DirectPsocSequenceRunner(
            queue_action=self._queue_action,
            snapshot_supplier=lambda: self.snapshot,
            precondition=lambda **_: None,
            stop_allowed=lambda: True,
            disarm_allowed=lambda: True,
            session_supplier=lambda: self.control_session,
            connection_session_supplier=lambda: self.connection_session,
            motion_identity_supplier=lambda: self.motion_identity,
            armed_supplier=lambda: True,
            status_changed=self._runner_status_changed,
            monotonic=lambda: self.now_ms / 1000,
            backend_mode=backend_mode,
        )

    def _queue_action(self, kind: str, *args: object, token: str) -> bool:
        self.actions.append((kind, args, token))
        if kind == "move_counts":
            self.move_sequence += 1
            self.motion_identity = _MotionIdentity(
                sequence=self.move_sequence,
                command_code=CMD_MOVE_J,
                axis_mask=int(args[0]),
                session_generation=self.control_session[1],
            )
        return True

    def _runner_status_changed(self, status: object) -> None:
        if self.adapter is not None:
            self.adapter.on_child_status(status)  # type: ignore[arg-type]

    def make_adapter(self, chart: SFCChart) -> StudioHostedSfcAdapter:
        self.adapter = StudioHostedSfcAdapter(
            chart,
            runner=self.runner,
            session_supplier=lambda: self.control_session,
            connection_session_supplier=lambda: self.connection_session,
            runtime_session_id_supplier=lambda: "runtime-1",
            observation_supplier=lambda: None,
            status_changed=lambda _: None,
            backend_mode=self.runner.backend_mode,
            clock_ms=lambda: self.now_ms,
            physical_dispatch_authorized=True,
        )
        return self.adapter

    def queue_items(self, kind: str) -> list[tuple[str, tuple[object, ...], str]]:
        return [item for item in self.actions if item[0] == kind]


def _queued_tag(harness: _Harness, index: int) -> tuple[tuple[int, ...], str]:
    _kind, args, token = harness.queue_items("write_payload_tag")[index]
    assert len(args) == 1 and type(args[0]) is tuple
    return args[0], token  # type: ignore[return-value]


def _session_id(words: tuple[int, ...]) -> int:
    return (words[2] << 16) | words[3]


def _trial_id(words: tuple[int, ...]) -> int:
    return (words[4] << 16) | words[5]


def _ack_tag_then_check_move(harness: _Harness, index: int) -> tuple[int, ...]:
    tag_actions = harness.queue_items("write_payload_tag")
    picking_actions = [action for action in tag_actions if action[1][0][6] == 1]
    if len(picking_actions) == index:
        clear_words, clear_token = _queued_tag(harness, len(tag_actions) - 1)
        assert clear_words[6] == 0
        assert harness.runner.on_action_finished(clear_token, True, "owner clear echoed")
        harness.runner.tick()
        tag_actions = harness.queue_items("write_payload_tag")
        picking_actions = [action for action in tag_actions if action[1][0][6] == 1]
    _kind, args, token = picking_actions[index]
    words = args[0]
    assert words[6] == 1  # Picking
    assert words[7] & PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG
    assert words[7] & PAYLOAD_TAG_MASS_KNOWN_FLAG
    assert (words[8] << 16) | words[9] == (18_125 if index == 0 else 20_250)
    assert harness.runner.on_action_finished(token, True, "payload tag committed")
    harness.runner.tick()
    assert harness.actions[-1][0] == "move_counts"
    return words


def _finish_active_move(harness: _Harness) -> None:
    kind, _args, token = harness.actions[-1]
    assert kind == "move_counts"
    identity = harness.motion_identity
    assert identity is not None
    assert harness.runner.on_action_finished(token, True, "move command accepted")
    harness.now_ms += 20
    harness.snapshot = _FreshDoneSnapshot(identity, harness.now_ms / 1000)
    harness.runner.tick()
    assert harness.runner._motion_done_confirmed
    assert harness.runner.on_service_idle(
        "done",
        motion_identity=identity,
        service_session=harness.control_session,
    )
    harness.runner.tick()
    assert harness.runner.state == "completed"


def test_sfc_contract_round_trips_optional_capture_and_omits_legacy_default() -> None:
    chart = _chart()
    first, second = [step.entry_actions[0] for step in chart.steps]
    mapping = chart.to_mapping()

    assert first.payload_capture.mass_g == 18.125
    assert first.payload_capture.mass_known is True
    assert mapping["steps"][0]["entry_actions"][0]["payload_capture"] == _payload_capture(18.125)
    assert mapping["steps"][1]["entry_actions"][0]["payload_capture"] == _payload_capture(20.250)
    assert second.type == "move_z_counts"

    legacy = _chart_mapping()
    for step in legacy["steps"]:
        step["entry_actions"][0].pop("payload_capture")
    legacy_chart = SFCChart.from_mapping(legacy)
    legacy_move = legacy_chart.to_mapping()["steps"][0]["entry_actions"][0]
    assert "payload_capture" not in legacy_move


@pytest.mark.parametrize(
    "changes",
    [
        {"mass_g": 0.0001},
        {"mass_g": -0.001},
        {"mass_g": 1_000_000.001},
        {"mass_known": 1},
        {"extra": True},
    ],
    ids=["sub-milligram", "negative", "mass-overflow", "boolean-type", "unknown-field"],
)
def test_sfc_contract_rejects_invalid_payload_capture(changes: dict[str, object]) -> None:
    mapping = _chart_mapping()
    capture = mapping["steps"][0]["entry_actions"][0]["payload_capture"]
    capture.update(changes)

    with pytest.raises(ValueError):
        SFCChart.from_mapping(mapping)


def test_sfc_contract_rejects_capture_on_non_move_z_and_keeps_legacy_tag_contract() -> None:
    mapping = _chart_mapping()
    move = mapping["steps"][0]["entry_actions"][0]
    move["type"] = "move_xy_counts"

    with pytest.raises(ValueError):
        SFCChart.from_mapping(mapping)

    mapping = _chart_mapping()
    mapping["steps"][0]["entry_actions"] = [_explicit_tag("manualTag", "picking")]
    chart = SFCChart.from_mapping(mapping)
    assert chart.steps[0].entry_actions[0].type == "payload_tag"


def test_whole_chart_phase_order_resets_after_clear() -> None:
    mapping = _chart_mapping()
    mapping["steps"][0]["entry_actions"] = [_explicit_tag("startTag", "picking")]
    mapping["steps"][1]["entry_actions"] = [
        _explicit_tag("clearTag", "clear"),
        _explicit_tag("liftTag", "lifting"),
    ]
    harness = _Harness()

    with pytest.raises(ValueError, match="requires a reachable 'picking'"):
        harness.make_adapter(SFCChart.from_mapping(mapping))


def test_hosted_sfc_child_document_preserves_capture_fields() -> None:
    harness = _Harness()
    adapter = harness.make_adapter(_chart())

    first = adapter._child_documents["moveToPick"]["blocks"][0]
    second = adapter._child_documents["moveToPlace"]["blocks"][0]

    assert first["payload_capture"] == _payload_capture(18.125)
    assert second["payload_capture"] == _payload_capture(20.250)


def test_each_annotated_move_arms_a_distinct_pick_trial_before_move_in_shared_context() -> None:
    harness = _Harness()
    adapter = harness.make_adapter(_chart())

    assert adapter.start(harness.now_ms)
    context = harness.runner.payload_tag_context
    assert isinstance(context, dict)
    initial_clear, _clear_token = _queued_tag(harness, 0)
    assert initial_clear[6] == 0
    assert initial_clear[1] == 1
    assert context["trial_id"] == 0
    assert context["revision"] == 1
    first_tag = _ack_tag_then_check_move(harness, 0)
    assert context["trial_id"] == _trial_id(first_tag) == 1
    assert context["revision"] == first_tag[1] == 2
    first_session = _session_id(first_tag)

    _finish_active_move(harness)
    harness.now_ms += 2
    adapter.tick(harness.now_ms)
    harness.now_ms += 1
    adapter.tick(harness.now_ms)

    assert harness.runner.payload_tag_context is context
    second_tag = _ack_tag_then_check_move(harness, 1)
    assert _session_id(second_tag) == first_session
    assert _trial_id(second_tag) == context["trial_id"] == 2
    assert second_tag[1] == context["revision"] == 3
    assert sum(
        action[1][0][6] == 0
        for action in harness.queue_items("write_payload_tag")
    ) == 1


def test_codesys_hosted_adapter_rejects_annotated_move_z() -> None:
    harness = _Harness(backend_mode="codesys")

    with pytest.raises(ValueError, match="CODESYS.*payload_capture|payload_capture.*CODESYS"):
        harness.make_adapter(_chart())


def test_legacy_unannotated_move_z_remains_lowered_without_tag_write() -> None:
    mapping = _chart_mapping()
    for step in mapping["steps"]:
        step["entry_actions"][0].pop("payload_capture")
    chart = SFCChart.from_mapping(mapping)
    harness = _Harness()
    adapter = harness.make_adapter(chart)

    assert adapter._child_documents["moveToPick"]["blocks"][0] == _move_z(
        "moveToPick", "pickPoint"
    )
    assert adapter.start(harness.now_ms)
    assert [kind for kind, _args, _token in harness.actions] == ["move_counts"]
