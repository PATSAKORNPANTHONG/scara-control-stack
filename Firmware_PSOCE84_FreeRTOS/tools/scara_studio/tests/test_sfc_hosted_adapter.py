from __future__ import annotations

from types import SimpleNamespace

import pytest

from scara_studio.execution.direct_psoc_runner import (
    DirectPsocSequenceRunner,
    DirectSequenceStatus,
)
from scara_studio.sfc import hosted_adapter as hosted_adapter_module
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.di_adapter import DIRECT_DI_MAP_VERSION
from scara_studio.sfc.events import ActionPhase, ActionTicket, RuntimeEventKind, RuntimeState
from scara_studio.sfc.hosted_adapter import HostedSfcState, StudioHostedSfcAdapter
from scara_studio.sfc.inputs import DIObservation
from scara_studio.sfc.predicates import PredicateState


def _do(action_id: str = "writeDo", *, channel: int = 1, value: bool = True) -> dict:
    return {
        "id": action_id,
        "type": "set_do",
        "channel": channel,
        "value": value,
        "timeout_ms": 1000,
    }


def _step(step_id: str, *actions: dict, name: str | None = None) -> dict:
    return {
        "id": step_id,
        "name": name or step_id,
        "entry_actions": list(actions),
        "step_timeout_ms": 10_000,
    }


def _level_transition(
    transition_id: str,
    from_step: str,
    to_step: str,
    *,
    channel: int = 1,
    expected: bool = True,
) -> dict:
    return {
        "id": transition_id,
        "from": from_step,
        "to": to_step,
        "guard": {"kind": "level", "channel": channel, "expected": expected},
        "stable_ms": 0,
        "wait_timeout_ms": 5000,
        "priority": 0,
    }


def _rising_transition(transition_id: str, from_step: str, to_step: str) -> dict:
    return {
        "id": transition_id,
        "from": from_step,
        "to": to_step,
        "guard": {"kind": "rising", "channel": 3},
        "stable_ms": 1000,
        "wait_timeout_ms": 5000,
        "priority": 0,
    }


def _chart(
    *steps: dict,
    transitions: tuple[dict, ...] = (),
    points: tuple[dict, ...] = (),
    tools: tuple[dict, ...] = (),
    schema_version: int = 2,
) -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": schema_version,
            "program_kind": "sfc",
            "chart_id": "hostedChart",
            "name": "Hosted adapter test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": steps[0]["id"],
            "points": list(points),
            "tools": list(tools),
            "steps": list(steps),
            "transitions": list(transitions),
        }
    )


def _observation(
    *, sequence: int, image: int, received_at_ms: int, source_age_ms: int = 0
) -> DIObservation:
    return DIObservation(
        session_id="runtime-session-1",
        boot_epoch="boot-1",
        sample_sequence=sequence,
        source_timestamp_ms=received_at_ms - source_age_ms,
        image=image,
        valid=True,
        source_age_ms=source_age_ms,
        received_at_ms=received_at_ms,
        map_version=DIRECT_DI_MAP_VERSION,
    )


class _PanelHarness:
    """Pure injected callbacks; no transport, service, or controller is created."""

    def __init__(
        self, *, observation: DIObservation | None = None,
        backend_mode: str = "direct_psoc",
    ) -> None:
        self.now_ms = 1000
        self.control_session: object = ("control", 1)
        self.connection_session: object = ("transport", 1)
        self.runtime_session_id: str | None = "runtime-session-1"
        self.observation = observation
        self.precondition_error: str | None = None
        self.precondition_responses: list[str | None] = []
        self.snapshot: object | None = None
        self.actions: list[tuple[str, tuple[object, ...], str]] = []
        self.runner_statuses: list[DirectSequenceStatus] = []
        self.host_statuses = []
        self.adapter: StudioHostedSfcAdapter | None = None

        self.runner = DirectPsocSequenceRunner(
            queue_action=self._queue_action,
            snapshot_supplier=lambda: self.snapshot,
            precondition=self._precondition,
            stop_allowed=lambda: True,
            disarm_allowed=lambda: True,
            session_supplier=lambda: self.control_session,
            connection_session_supplier=lambda: self.connection_session,
            motion_identity_supplier=lambda: None,
            armed_supplier=lambda: True,
            status_changed=self._runner_status_changed,
            monotonic=lambda: self.now_ms / 1000,
            backend_mode=backend_mode,
        )

    def _queue_action(self, kind: str, *args: object, token: str) -> bool:
        self.actions.append((kind, args, token))
        return True

    def _precondition(self, *, for_pending: bool) -> str | None:
        del for_pending
        if self.precondition_responses:
            return self.precondition_responses.pop(0)
        return self.precondition_error

    def _runner_status_changed(self, status: DirectSequenceStatus) -> None:
        self.runner_statuses.append(status)
        if self.adapter is not None:
            self.adapter.on_child_status(status)

    def make_adapter(
        self,
        chart: SFCChart,
        *,
        authorized: bool = False,
        authorized_backend: str | None = None,
        payload_limits: tuple[float, ...] | None = None,
        payload_mass_supplier=None,
    ) -> StudioHostedSfcAdapter:
        kwargs = {
            "runner": self.runner,
            "session_supplier": lambda: self.control_session,
            "connection_session_supplier": lambda: self.connection_session,
            "runtime_session_id_supplier": lambda: self.runtime_session_id,
            "observation_supplier": lambda: self.observation,
            "status_changed": self.host_statuses.append,
            "backend_mode": self.runner.backend_mode,
            "clock_ms": lambda: self.now_ms,
            "payload_limits": payload_limits,
            "payload_mass_supplier": payload_mass_supplier,
        }
        if authorized:
            kwargs["physical_dispatch_authorized"] = True
        if authorized_backend is not None:
            kwargs["authorized_backend"] = authorized_backend
        self.adapter = StudioHostedSfcAdapter(chart, **kwargs)
        return self.adapter

    def actions_of(self, kind: str) -> list[tuple[str, tuple[object, ...], str]]:
        return [action for action in self.actions if action[0] == kind]


def _single_do_chart() -> SFCChart:
    return _chart(_step("initial", _do()))


def _move_chart() -> SFCChart:
    return _chart(
        _step(
            "approach",
            {
                "id": "moveToPick",
                "type": "move_xy_counts",
                "point_id": "pickPoint",
                "speed_rpm": 100,
                "acceleration": 80,
                "timeout_ms": 1000,
            },
            name="Approach pick",
        ),
        points=(
            {
                "id": "pickPoint",
                "name": "Pick approach",
                "encoder_counts": [100, -200, 300],
                "provenance": {"source": "manual", "calibration_fingerprint": None},
            },
        ),
    )


def _repeat_chart() -> SFCChart:
    return _chart(
        _step(
            "repeatStep",
            {
                "id": "repeatGroup",
                "type": "repeat",
                "count": 2,
                "children": [_do("nestedWrite")],
            },
            name="Repeat step",
        )
    )


def _count_point(point_id: str, counts: list[int]) -> dict:
    return {
        "id": point_id,
        "name": point_id,
        "encoder_counts": counts,
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }


def _count_move(action_id: str, point_id: str) -> dict:
    return {
        "id": action_id,
        "type": "move_xyz_counts",
        "point_id": point_id,
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 1000,
    }


def _count_move_z_estimate(action_id: str = "estimateLift", *, capture=None) -> dict:
    action = {
        "id": action_id,
        "type": "move_z_counts",
        "point_id": "liftPoint",
        "speed_rpm": 100,
        "acceleration": 80,
        "timeout_ms": 1000,
        "payload_estimate": True,
    }
    if capture is not None:
        action["payload_capture"] = capture
    return action


def _codesys_estimate_chart(*, capture=None) -> SFCChart:
    return _chart(
        _step("lift", _count_move_z_estimate(capture=capture)),
        points=(_count_point("liftPoint", [10, 20, 30]),),
    )


def _payload_result_chart(*, results=("underload", "good", "oversize")) -> SFCChart:
    targets = {
        "underload": "underload",
        "good": "good",
        "oversize": "oversize",
        "overload": "overload",
    }
    transitions = tuple(
        {
            "id": f"lift-{result}",
            "from": "lift",
            "to": targets[result],
            "guard": {"kind": "payload_result", "result": result},
            "stable_ms": 0,
            "wait_timeout_ms": 100,
            "priority": index,
        }
        for index, result in enumerate(results)
    )
    return _chart(
        _step("lift", _count_move_z_estimate()),
        _step("underload"),
        _step("good"),
        _step("oversize"),
        _step("overload"),
        transitions=transitions,
        points=(_count_point("liftPoint", [10, 20, 30]),),
        schema_version=3 if "overload" in results else 2,
    )


def _trace_messages(panel: _PanelHarness) -> list[str]:
    return [
        status.message
        for status in panel.host_statuses
        if status.message.startswith("SFC TRACE ")
    ]


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
def test_payload_result_admission_requires_enabled_classification_and_all_branches(
    backend_mode: str,
) -> None:
    panel = _PanelHarness(backend_mode=backend_mode)
    adapter = panel.make_adapter(
        _payload_result_chart(),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
    )

    assert adapter.start(panel.now_ms) is False
    assert "enable payload classification" in adapter.status.message.lower()
    assert panel.actions == []

    incomplete_panel = _PanelHarness(backend_mode=backend_mode)
    incomplete = incomplete_panel.make_adapter(
        _payload_result_chart(results=("underload", "good")),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
        payload_limits=(10.0, 1.0),
    )
    assert incomplete.start(incomplete_panel.now_ms) is False
    assert "underload, good, and oversize" in incomplete.status.message.lower()
    assert incomplete_panel.actions == []

    invalid_limits_panel = _PanelHarness(backend_mode=backend_mode)
    invalid_limits = invalid_limits_panel.make_adapter(
        _payload_result_chart(),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
        payload_limits=(10.0, 1.0, 11.0),
    )
    assert invalid_limits.start(invalid_limits_panel.now_ms) is False
    assert "greater than target plus tolerance" in invalid_limits.status.message.lower()
    assert invalid_limits_panel.actions == []


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
def test_complete_payload_result_chart_admits_through_shared_backend_runner(
    backend_mode: str,
) -> None:
    panel = _PanelHarness(backend_mode=backend_mode)
    panel.snapshot = SimpleNamespace(
        payload_inference_supported=True,
        payload_inference=None,
    )
    adapter = panel.make_adapter(
        _payload_result_chart(),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
        payload_limits=(10.0, 1.0),
    )

    assert adapter.start(panel.now_ms)
    assert panel.actions
    assert panel.actions[0][0] == "write_payload_tag"


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
def test_four_branch_payload_chart_admits_through_shared_backend_runner(backend_mode: str) -> None:
    panel = _PanelHarness(backend_mode=backend_mode)
    panel.snapshot = SimpleNamespace(
        payload_inference_supported=True,
        payload_inference=None,
    )
    adapter = panel.make_adapter(
        _payload_result_chart(results=("underload", "good", "oversize", "overload")),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
        payload_limits=(10.0, 1.0, 15.0),
    )

    assert adapter.start(panel.now_ms)
    assert panel.actions[0][0] == "write_payload_tag"


@pytest.mark.parametrize(
    ("backend_mode", "mass_g", "expected"),
    (
        ("direct_psoc", 8.0, "underload"),
        ("direct_psoc", 10.0, "good"),
        ("direct_psoc", 12.0, "oversize"),
        ("direct_psoc", 15.0, "overload"),
        ("codesys", 8.0, "underload"),
        ("codesys", 10.0, "good"),
        ("codesys", 12.0, "oversize"),
        ("codesys", 15.0, "overload"),
    ),
)
def test_hosted_payload_result_is_classified_for_only_its_estimated_lift_visit(
    backend_mode: str, mass_g: float, expected: str
) -> None:
    panel = _PanelHarness(backend_mode=backend_mode)
    chart = _payload_result_chart()
    adapter = panel.make_adapter(
        chart,
        payload_limits=(10.0, 1.0, 15.0) if expected == "overload" else (10.0, 1.0),
    )
    ticket = ActionTicket("run", 7, "estimateLift", "dispatch")
    action = chart.steps[0].entry_actions[0]
    panel.runner._payload_estimate_result = SimpleNamespace(valid=True, mass_g=mass_g)

    adapter._capture_payload_result(ticket, action)

    assert adapter._payload_result == expected
    assert adapter._payload_result_for_visit(7) == expected
    assert adapter._payload_result_for_visit(8) is None


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
def test_hosted_payload_result_uses_the_supplied_adjusted_mass(backend_mode):
    panel = _PanelHarness(backend_mode=backend_mode)
    chart = _payload_result_chart()
    adapter = panel.make_adapter(
        chart, payload_limits=(132.0, 65.0),
        payload_mass_supplier=lambda result: result.mass_g - 60.0,
    )
    panel.runner._payload_estimate_result = SimpleNamespace(valid=True, mass_g=200.0)
    adapter._capture_payload_result(ActionTicket("run", 7, "estimateLift", "dispatch"), chart.steps[0].entry_actions[0])
    assert adapter._payload_result_for_visit(7) == "good"


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
@pytest.mark.parametrize("include_overload_branch", (False, True))
def test_live_overload_routes_explicitly_or_requests_controlled_stop(
    backend_mode: str, include_overload_branch: bool, monkeypatch
) -> None:
    panel = _PanelHarness(backend_mode=backend_mode)
    panel.snapshot = SimpleNamespace(
        payload_inference_supported=True,
        payload_inference=None,
    )
    results = ("underload", "good", "oversize", "overload") if include_overload_branch else (
        "underload", "good", "oversize"
    )
    adapter = panel.make_adapter(
        _payload_result_chart(results=results),
        authorized=True,
        authorized_backend="codesys" if backend_mode == "codesys" else None,
        payload_limits=(10.0, 1.0, 15.0),
    )

    assert adapter.start(panel.now_ms)
    assert adapter._pending_ticket is not None
    panel.runner._payload_estimate_result = SimpleNamespace(valid=True, mass_g=15.0)
    stop_reasons = []
    monkeypatch.setattr(
        adapter,
        "_latch_runtime_fault",
        lambda _now_ms, reason: stop_reasons.append(reason),
    )
    monkeypatch.setattr(adapter, "_drive_runtime", lambda _now_ms: None)
    adapter._complete_child_action()

    assert adapter.runtime_snapshot is not None
    if include_overload_branch:
        assert stop_reasons == []
        adapter._runtime_snapshot = adapter._runtime.tick(
            panel.now_ms + 1, payload_result=adapter._payload_result
        )
        assert adapter.runtime_snapshot.active_step_id == "overload"
    else:
        assert len(stop_reasons) == 1
        assert "no explicit sfc overload branch" in stop_reasons[0].lower()


@pytest.mark.parametrize(
    "result",
    (None, SimpleNamespace(valid=False, mass_g=10.0)),
)
def test_missing_or_invalid_lift_result_cannot_qualify_a_payload_branch(result) -> None:
    panel = _PanelHarness()
    chart = _payload_result_chart()
    adapter = panel.make_adapter(chart, payload_limits=(10.0, 1.0))
    ticket = ActionTicket("run", 3, "estimateLift", "dispatch")
    panel.runner._payload_estimate_result = result

    adapter._capture_payload_result(ticket, chart.steps[0].entry_actions[0])

    assert adapter._payload_result is None
    assert adapter._payload_result_for_visit(3) is None


def _di_only_three_step_loop_chart() -> SFCChart:
    return _chart(
        _step("first"),
        _step("second"),
        _step("third"),
        transitions=(
            _rising_transition("first-to-second", "first", "second"),
            _rising_transition("second-to-third", "second", "third"),
            _rising_transition("third-to-first", "third", "first"),
        ),
    )


def _runner_document(action_id: str) -> dict:
    return {
        "schema_version": 1,
        "document_id": f"external-{action_id}",
        "name": "Concurrent producer attempt",
        "revision": 1,
        "simulation_only": False,
        "machine_binding": None,
        "execution_mode": "direct_psoc",
        "sequence_loop_count": 1,
        "points": [],
        "tools": [],
        "blocks": [_do(action_id)],
    }


def test_default_physical_dispatch_gate_issues_no_requests() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart())

    assert adapter.physical_dispatch_authorized is False
    assert adapter.start(panel.now_ms) is False
    assert adapter.state is HostedSfcState.IDLE
    assert panel.actions == []


def test_codesys_hosted_estimate_uses_prevalidated_count_runner_child():
    panel = _PanelHarness(backend_mode="codesys")
    panel.snapshot = SimpleNamespace(
        payload_inference_supported=True,
        payload_inference=None,
    )
    adapter = panel.make_adapter(
        _codesys_estimate_chart(), authorized=True, authorized_backend="codesys"
    )

    child = adapter._child_documents["estimateLift"]

    assert child["execution_mode"] == "codesys"
    assert child["codesys_execution"] == "encoder_counts"
    assert child["blocks"][0]["payload_estimate"] is True
    assert adapter.start(panel.now_ms)
    assert panel.actions[0][0] == "write_payload_tag"


def test_codesys_hosted_capture_and_authored_tag_remain_unsupported():
    panel = _PanelHarness(backend_mode="codesys")
    with pytest.raises(ValueError, match="payload_capture"):
        panel.make_adapter(
            _codesys_estimate_chart(
                capture={"mass_g": 12.5, "mass_known": True}
            )
        )

    authored_tag = {
        "id": "authoredTag",
        "type": "payload_tag",
        "phase": "picking",
        "mass_g": 0.0,
        "mass_known": False,
        "timeout_ms": 1000,
    }
    with pytest.raises(ValueError, match="payload_tag"):
        panel.make_adapter(_chart(_step("tag", authored_tag)))


def test_preflight_child_documents_keep_only_direct_and_nested_repeat_points() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step(
            "repeatStep",
            {
                "id": "outerRepeat",
                "type": "repeat",
                "count": 2,
                "children": [
                    _count_move("outerMove", "firstPoint"),
                    {
                        "id": "innerRepeat",
                        "type": "repeat",
                        "count": 2,
                        "children": [
                            _count_move("innerMove", "secondPoint"),
                            _count_move("repeatedPointMove", "firstPoint"),
                        ],
                    },
                ],
            },
        ),
        points=(
            _count_point("secondPoint", [100, 200, 300]),
            _count_point("firstPoint", [10, 20, 30]),
            _count_point("unusedPoint", [400, 500, 600]),
        ),
    )

    adapter = panel.make_adapter(chart)

    assert [point["id"] for point in adapter._child_documents["outerRepeat"]["points"]] == [
        "secondPoint",
        "firstPoint",
    ]
    assert [point["id"] for point in adapter._child_documents["innerRepeat"]["points"]] == [
        "secondPoint",
        "firstPoint",
    ]
    assert [point["id"] for point in adapter._child_documents["outerMove"]["points"]] == [
        "firstPoint",
    ]
    assert [point["id"] for point in adapter._child_documents["innerMove"]["points"]] == [
        "secondPoint",
    ]
    assert [
        point["id"]
        for point in adapter._child_documents["repeatedPointMove"]["points"]
    ] == ["firstPoint"]


def test_preflight_do_only_child_document_omits_unreferenced_motion_points() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step("onlyOutput", _do("outputOnly")),
        points=(_count_point("unusedPoint", [100, 200, 300]),),
    )

    adapter = panel.make_adapter(chart)

    assert adapter._child_documents["outputOnly"]["points"] == []


def test_direct_start_preserves_full_child_preflight_when_policy_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = _PanelHarness()
    validate_document = panel.runner.validate_document
    validated_documents: list[dict] = []
    validate_chart = hosted_adapter_module.validate_chart
    validated_charts: list[SFCChart] = []

    def record_validation(document: dict) -> dict:
        validated_documents.append(document)
        return validate_document(document)

    def record_chart_validation(chart: SFCChart) -> None:
        validated_charts.append(chart)
        validate_chart(chart)

    panel.runner.validate_document = record_validation  # type: ignore[method-assign]
    monkeypatch.setattr(hosted_adapter_module, "validate_chart", record_chart_validation)
    adapter = panel.make_adapter(_move_chart(), authorized=True)

    assert len(validated_documents) == 1
    assert len(validated_charts) == 2
    assert adapter.start(panel.now_ms)
    # Direct mode retains its complete child preflight at admission and before
    # dispatch; the shared runner also validates the exact admitted child.
    assert len(validated_documents) == 4
    assert len(validated_charts) == 4
    assert panel.actions[0][0] == "move_counts"


def test_codesys_start_skips_full_chart_validation_on_the_fresh_frame_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = _PanelHarness(backend_mode="codesys")
    validate_document = panel.runner.validate_document
    validated_documents: list[dict] = []
    validate_chart = hosted_adapter_module.validate_chart
    validated_charts: list[SFCChart] = []

    def record_validation(document: dict) -> dict:
        validated_documents.append(document)
        return validate_document(document)

    def record_chart_validation(chart: SFCChart) -> None:
        validated_charts.append(chart)
        validate_chart(chart)

    panel.runner.validate_document = record_validation  # type: ignore[method-assign]
    monkeypatch.setattr(hosted_adapter_module, "validate_chart", record_chart_validation)
    adapter = panel.make_adapter(
        _chart(_step("initial", _do("firstDo"))),
        authorized=True,
        authorized_backend="codesys",
    )

    assert len(validated_charts) == 1
    assert len(validated_documents) == 1
    assert adapter.start(panel.now_ms)
    assert len(validated_charts) == 1
    # The dispatched child still passes through the shared runner validator.
    assert len(validated_documents) == 2
    assert panel.actions[0][0] == "write_do"


def test_codesys_di_evaluation_uses_host_clock_after_observation_supplier() -> None:
    panel = _PanelHarness(backend_mode="codesys")
    chart = _chart(
        _step("waiting"),
        _step("next"),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )
    readiness_reason = panel.runner.readiness_reason
    preflight_delayed = False

    def delayed_readiness(*, for_pending: bool) -> str | None:
        nonlocal preflight_delayed
        if not preflight_delayed:
            panel.now_ms += 94
            preflight_delayed = True
        return readiness_reason(for_pending=for_pending)

    panel.runner.readiness_reason = delayed_readiness  # type: ignore[method-assign]

    def delayed_observation() -> DIObservation:
        panel.now_ms += 94
        return _observation(
            sequence=1,
            image=0,
            received_at_ms=panel.now_ms,
            source_age_ms=230,
        )

    adapter._observation_supplier = delayed_observation

    assert adapter.start(1000)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.WAITING_TRANSITION
    assert snapshot.evaluated_at_ms == 1188
    assert snapshot.input_sample_sequence == 1
    assert snapshot.input_age_ms == 230
    assert snapshot.transitions[0].deadline_ms == 6094
    assert snapshot.transitions[0].deadline_ms - snapshot.evaluated_at_ms == 4906
    assert panel.actions == []


@pytest.mark.parametrize(
    ("sample_kind", "expected_cause"),
    [("future", "future_receipt"), ("stale", "age")],
)
def test_codesys_post_supplier_clock_keeps_future_and_stale_di_fail_closed(
    sample_kind: str, expected_cause: str
) -> None:
    panel = _PanelHarness(backend_mode="codesys")
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )

    def invalid_observation() -> DIObservation:
        panel.now_ms += 94
        received_at_ms = panel.now_ms + (1 if sample_kind == "future" else 0)
        source_age_ms = 700 if sample_kind == "stale" else 0
        return _observation(
            sequence=1,
            image=1,
            received_at_ms=received_at_ms,
            source_age_ms=source_age_ms,
        )

    adapter._observation_supplier = invalid_observation

    assert adapter.start(1000)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.FAULTED
    assert snapshot.input_sample_sequence is None
    assert f"cause={expected_cause}" in (snapshot.reason or "")
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_identity_change_during_observation_prevents_di_transition() -> None:
    panel = _PanelHarness(backend_mode="codesys")
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )

    def change_identity_during_supplier() -> DIObservation:
        panel.now_ms += 94
        panel.connection_session = ("transport", 2)
        return _observation(sequence=1, image=1, received_at_ms=panel.now_ms)

    adapter._observation_supplier = change_identity_during_supplier

    assert adapter.start(1000)

    assert adapter.state is HostedSfcState.FAILED
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "waiting"
    assert adapter.runtime_snapshot.input_sample_sequence is None
    assert "identity changed during DI acquisition" in adapter.status.message
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_replayed_sequence_fails_closed_after_clock_refresh() -> None:
    panel = _PanelHarness(backend_mode="codesys")
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )
    samples = iter(
        (
            _observation(sequence=2, image=0, received_at_ms=1000),
            _observation(sequence=1, image=1, received_at_ms=1001),
        )
    )
    adapter._observation_supplier = lambda: next(samples)

    assert adapter.start(1000)
    panel.now_ms = 1001
    adapter.tick(1001)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.FAULTED
    assert "cause=sequence_order" in (snapshot.reason or "")
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_missing_di_expires_at_deadline_after_observation_delay() -> None:
    panel = _PanelHarness(backend_mode="codesys")
    transition = _level_transition("inputHigh", "waiting", "next")
    transition["wait_timeout_ms"] = 100
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(transition,),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )

    def initially_delayed_missing_observation() -> None:
        panel.now_ms += 94
        adapter._observation_supplier = lambda: None
        return None

    adapter._observation_supplier = initially_delayed_missing_observation

    assert adapter.start(1000)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.WAITING_INPUT
    assert adapter.runtime_snapshot.transitions[0].deadline_ms == 1100

    panel.now_ms = 1100
    adapter.tick(1100)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.FAULTED
    assert snapshot.evaluated_at_ms == 1100
    assert snapshot.reason is not None and "transition wait windows expired" in snapshot.reason
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_invalid_injected_clock_does_not_fall_back_or_accept_di() -> None:
    panel = _PanelHarness(
        backend_mode="codesys",
        observation=_observation(sequence=1, image=0, received_at_ms=1000),
    )
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )

    assert adapter.start(1000)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.input_sample_sequence == 1

    def broken_clock() -> int:
        raise RuntimeError("injected monotonic clock failed")

    adapter._clock_ms = broken_clock
    panel.now_ms = 1001
    panel.observation = _observation(sequence=2, image=1, received_at_ms=1001)
    adapter.tick(1001)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.evaluated_at_ms == 1001
    assert snapshot.state is RuntimeState.STOPPED
    assert snapshot.input_sample_sequence == 1
    assert snapshot.transitions[0].state is PredicateState.PENDING
    assert "evaluation clock is invalid or moved backward" in (snapshot.reason or "")
    assert adapter.state is HostedSfcState.STOPPING
    assert [action[0] for action in panel.actions] == ["stop"]
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_invalid_clock_with_active_child_requests_one_stop_and_never_resumes() -> None:
    panel = _PanelHarness(backend_mode="codesys")
    adapter = panel.make_adapter(
        _single_do_chart(), authorized=True, authorized_backend="codesys"
    )
    assert adapter.start(1000)
    assert [action[0] for action in panel.actions] == ["write_do"]

    def broken_clock() -> int:
        raise RuntimeError("injected monotonic clock failed")

    adapter._clock_ms = broken_clock
    panel.now_ms = 1001
    adapter.tick(1001)

    assert adapter.state is HostedSfcState.STOPPING
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.STOPPED
    assert [action[0] for action in panel.actions] == ["write_do", "stop"]

    adapter._clock_ms = lambda: panel.now_ms
    panel.now_ms = 1002
    adapter.tick(1002)
    adapter.tick(1003)

    assert adapter.state is HostedSfcState.STOPPING
    assert [action[0] for action in panel.actions] == ["write_do", "stop"]


def test_codesys_invalid_clock_with_backward_caller_time_retains_unresolved_lease() -> None:
    panel = _PanelHarness(
        backend_mode="codesys",
        observation=_observation(sequence=1, image=0, received_at_ms=1000),
    )
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )
    assert adapter.start(1000)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.evaluated_at_ms == 1000

    def broken_clock() -> int:
        raise RuntimeError("injected monotonic clock failed")

    adapter._clock_ms = broken_clock
    adapter.tick(999)

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert "evaluation clock" in adapter.status.message
    assert not any(action[0] == "write_do" for action in panel.actions)

    adapter._clock_ms = lambda: 1001
    adapter.tick(1001)
    assert adapter.state is HostedSfcState.UNRESOLVED
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_codesys_di_age_combines_source_age_and_elapsed_age_at_limit() -> None:
    panel = _PanelHarness(
        backend_mode="codesys",
        observation=_observation(
            sequence=1, image=0, received_at_ms=1000, source_age_ms=450
        ),
    )
    chart = _chart(
        _step("waiting"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waiting", "next"),),
    )
    adapter = panel.make_adapter(
        chart, authorized=True, authorized_backend="codesys"
    )
    assert adapter.start(1000)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.input_age_ms == 450

    panel.now_ms = 1250
    panel.observation = None
    adapter.tick(1250)

    snapshot = adapter.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.FAULTED
    assert "cause=age" in (snapshot.reason or "")
    assert "old_age_ms=700" in (snapshot.reason or "")
    assert not any(action[0] == "write_do" for action in panel.actions)


def test_start_repeats_child_preflight_after_runner_validation_contract_changes() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    panel.runner.set_damaged_do_channels([1])

    assert adapter.start(panel.now_ms) is False
    assert adapter.state is HostedSfcState.IDLE
    assert "marked damaged" in adapter.status.message
    assert panel.actions == []


def test_direct_backend_scope_is_rechecked_at_adapter_admission() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(
        _single_do_chart(), authorized=True, authorized_backend="direct_psoc"
    )
    panel.runner.set_backend_mode("codesys")

    assert adapter.start(panel.now_ms) is False
    assert adapter.state is HostedSfcState.IDLE
    assert "authorizes direct_psoc only" in adapter.status.message
    assert panel.runner.state == "idle"
    assert panel.actions == []


def test_start_refuses_chart_when_shared_runner_readiness_gate_is_closed() -> None:
    panel = _PanelHarness()
    panel.precondition_error = "fresh Direct safety image is unavailable"
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms) is False

    assert adapter.state is HostedSfcState.IDLE
    assert adapter.active is False
    assert "fresh Direct safety image is unavailable" in adapter.status.message
    assert panel.runner.state == "idle"
    assert panel.actions == []


def test_whole_chart_preflight_rejects_later_unsupported_action_before_first_do() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step("first", _do("firstDo")),
        _step(
            "later",
            {
                "id": "unsupportedAo",
                "type": "set_ao",
                "channel": 1,
                "value": 1000,
                "timeout_ms": 1000,
            },
        ),
        transitions=(_level_transition("advance", "first", "later"),),
    )

    with pytest.raises(ValueError, match="does not support SFC action type 'set_ao'"):
        panel.make_adapter(chart, authorized=True)

    assert panel.actions == []


def test_vacuum_child_documents_lower_enabled_state_using_tool_do_polarity() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step(
            "vacuumStep",
            {
                "id": "vacuumEnable",
                "type": "vacuum",
                "tool_id": "vacuumTool",
                "enabled": True,
                "timeout_ms": 700,
            },
            {
                "id": "vacuumDisable",
                "type": "vacuum",
                "tool_id": "vacuumTool",
                "enabled": False,
                "timeout_ms": 900,
            },
        ),
        tools=(
            {
                "id": "vacuumTool",
                "name": "Vacuum",
                "type": "vacuum",
                "do_channel": 3,
                "on_level": False,
                "vacuum_ok_di": None,
                "vacuum_ok_level": True,
                "fault_output_policy": "hold_last",
            },
        ),
    )

    adapter = panel.make_adapter(chart)

    assert adapter._child_documents["vacuumEnable"]["blocks"] == [
        {
            "id": "vacuumEnable",
            "type": "set_do",
            "channel": 3,
            "value": False,
            "timeout_ms": 700,
        }
    ]
    assert adapter._child_documents["vacuumDisable"]["blocks"] == [
        {
            "id": "vacuumDisable",
            "type": "set_do",
            "channel": 3,
            "value": True,
            "timeout_ms": 900,
        }
    ]
    assert adapter._child_documents["vacuumEnable"]["tools"] == []
    assert adapter._child_documents["vacuumDisable"]["tools"] == []


def test_whole_chart_preflight_rejects_move_point_before_any_child_is_queued() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step("first", _do("firstDo")),
        _step(
            "later",
            {
                "id": "unsupportedCartesianMove",
                "type": "move_point",
                "point_id": "cartesianPoint",
                "axes": "xy",
                "speed_rpm": 100,
                "acceleration": 80,
                "elbow": "auto",
                "timeout_ms": 1000,
            },
        ),
        points=(
            {
                "id": "cartesianPoint",
                "name": "Cartesian point",
                "pose_mm": {"x": 100.0, "y": 50.0, "z": 10.0},
                "provenance": {"source": "manual", "calibration_fingerprint": None},
            },
        ),
        transitions=(_level_transition("advance", "first", "later"),),
    )

    with pytest.raises(ValueError, match="does not support SFC action type 'move_point'"):
        panel.make_adapter(chart, authorized=True)

    assert panel.actions == []


def test_child_write_ack_keeps_chart_action_pending_until_runner_terminal() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    assert adapter.runner is panel.runner
    assert [item[0] for item in panel.actions] == ["write_do"]
    write_token = panel.actions[0][2]

    assert panel.runner.on_action_finished(write_token, True, "Modbus write ACK")
    assert panel.runner.state == "running"
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_action_id == "writeDo"
    assert adapter.runtime_snapshot.action_phase is ActionPhase.ACCEPTED
    assert [item[0] for item in panel.actions] == ["write_do"]
    assert adapter.state is HostedSfcState.RUNNING

    panel.runner.tick()

    assert panel.runner.state == "completed"
    assert adapter.state is HostedSfcState.COMPLETED
    assert [item[0] for item in panel.actions] == ["write_do"]


def test_child_abort_reason_survives_di_gap_and_late_running_status() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    primary_reason = "Direct service entered rejected"
    panel.runner.on_service_fault(primary_reason)

    assert panel.runner.state == "stopping"
    assert adapter.state is HostedSfcState.STOPPING
    assert adapter.runtime_snapshot is not None
    reason = adapter.runtime_snapshot.reason
    assert reason is not None and primary_reason in reason
    assert any(primary_reason in message for message in _trace_messages(panel))
    evaluated_at_ms = adapter.runtime_snapshot.evaluated_at_ms
    assert evaluated_at_ms == panel.now_ms

    # A delayed frame callback must not reopen DI/action evaluation while the
    # runner owns its one-shot STOP/disarm sequence.
    panel.observation = None
    panel.now_ms += 1000
    adapter.tick(panel.now_ms)
    adapter.on_child_status(
        DirectSequenceStatus(
            state="running",
            mode="direct_psoc",
            current_block_id="writeDo",
            completed_blocks=0,
            total_blocks=1,
            message="late pre-STOP runner status",
        )
    )

    assert adapter.state is HostedSfcState.STOPPING
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.reason == reason
    assert adapter.runtime_snapshot.evaluated_at_ms == evaluated_at_ms
    assert [item[0] for item in panel.actions] == ["write_do", "stop"]

    stop_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")

    assert panel.runner.state == "failed"
    assert adapter.state is HostedSfcState.FAILED
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.reason == reason
    assert primary_reason in adapter.runtime_snapshot.reason
    assert [item[0] for item in panel.actions] == ["write_do", "stop", "disarm"]
    assert adapter.active is False


def test_child_unresolved_reason_is_latched_without_post_stop_di_evaluation() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    panel.runner.on_transport_ending("PLC connection ended during the child action")

    assert panel.runner.state == "unresolved"
    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.runtime_snapshot is not None
    reason = adapter.runtime_snapshot.reason
    assert reason is not None and "PLC connection ended during the child action" in reason
    assert any(
        "child runner unresolved reason=" in message
        and "PLC connection ended during the child action" in message
        for message in _trace_messages(panel)
    )
    evaluated_at_ms = adapter.runtime_snapshot.evaluated_at_ms

    panel.observation = None
    panel.now_ms += 1000
    adapter.tick(panel.now_ms)

    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.reason == reason
    assert adapter.runtime_snapshot.evaluated_at_ms == evaluated_at_ms
    assert adapter.state is HostedSfcState.UNRESOLVED
    assert [item[0] for item in panel.actions] == ["write_do"]


def test_readiness_failing_before_later_child_dispatch_stops_without_second_do() -> None:
    panel = _PanelHarness()
    chart = _chart(_step("initial", _do("firstDo"), _do("secondDo")))
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    first_write_token = panel.actions[0][2]
    assert [item[0] for item in panel.actions] == ["write_do"]
    assert panel.runner.on_action_finished(first_write_token, True, "first write ACK")
    panel.runner.tick()
    assert panel.runner.state == "completed"

    # The chart tick's ownership check passes; the final child-dispatch check
    # sees the newly closed gate after the next action ticket is prepared.
    panel.precondition_responses.extend(
        [None, "fresh Direct safety image expired before second action"]
    )
    panel.now_ms += 10
    adapter.tick(panel.now_ms)

    assert panel.actions[0][0] == "write_do"
    assert [item[0] for item in panel.actions] == ["write_do", "stop"]
    assert panel.runner.state == "stopping"
    assert adapter.state is HostedSfcState.STOPPING
    assert adapter.active is True
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.STOPPED
    assert "fresh Direct safety image expired before second action" in adapter.runtime_snapshot.reason

    stop_token = panel.actions[-1][2]
    assert panel.runner.owns_token(stop_token)
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    assert [item[0] for item in panel.actions] == ["write_do", "stop", "disarm"]
    disarm_token = panel.actions[-1][2]
    assert panel.runner.owns_token(disarm_token)

    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")
    assert panel.runner.state == "stopped"
    assert adapter.state is HostedSfcState.STOPPED
    assert [item[0] for item in panel.actions] == ["write_do", "stop", "disarm"]
    assert adapter.active is False


def test_existing_runner_rejects_a_second_sequence_producer_while_hosted_child_runs() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    assert adapter.runner is panel.runner
    assert panel.runner.active

    assert not panel.runner.start(
        _runner_document("secondDo"), confirmed_exclusive_control=True
    )

    assert [item[0] for item in panel.actions] == ["write_do"]
    assert adapter.state is HostedSfcState.RUNNING


def test_hosted_lease_persists_while_transition_waits_for_fresh_di() -> None:
    panel = _PanelHarness(observation=_observation(sequence=1, image=0, received_at_ms=1000))
    chart = _chart(
        _step("waitForInput"),
        _step("next", _do("afterInput")),
        transitions=(_level_transition("inputHigh", "waitForInput", "next"),),
    )
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    assert adapter.active, adapter.status.message
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "waitForInput"
    assert adapter.runtime_snapshot.transitions[0].state is PredicateState.PENDING
    assert panel.runner.state == "idle"
    assert panel.actions == []

    # The first sample coincides with transition eligibility, so it cannot
    # decide the guard. A newer low acquisition proves the transition is false.
    panel.now_ms += 1
    panel.observation = _observation(
        sequence=2,
        image=0,
        received_at_ms=panel.now_ms,
    )
    adapter.tick(panel.now_ms)

    assert adapter.active
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.transitions[0].state is PredicateState.FALSE
    assert panel.runner.state == "idle"
    assert panel.actions == []

    panel.observation = None
    for _ in range(3):
        panel.now_ms += 20
        adapter.tick(panel.now_ms)

    assert adapter.active
    assert adapter.state is HostedSfcState.RUNNING
    assert panel.runner.state == "idle"
    assert panel.actions == []


def test_stop_during_transition_gap_uses_shared_runner_stop_then_disarm_path() -> None:
    panel = _PanelHarness(observation=_observation(sequence=1, image=0, received_at_ms=1000))
    chart = _chart(
        _step("first", _do("firstDo")),
        _step("second", _do("secondDo")),
        transitions=(_level_transition("advance", "first", "second"),),
    )
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    write_token = panel.actions[0][2]
    assert panel.runner.on_action_finished(write_token, True, "first write ACK")
    panel.runner.tick()
    assert panel.runner.state == "completed"

    panel.now_ms += 10
    panel.observation = None
    adapter.tick(panel.now_ms)
    assert adapter.active
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "first"
    assert adapter.runtime_snapshot.active_action_ticket is None
    assert panel.runner.state == "completed"

    assert adapter.stop(panel.now_ms, "operator_stop")
    assert [item[0] for item in panel.actions] == ["write_do", "stop"]
    stop_token = panel.actions[-1][2]
    assert panel.runner.owns_token(stop_token)

    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    assert [item[0] for item in panel.actions] == ["write_do", "stop", "disarm"]
    disarm_token = panel.actions[-1][2]
    assert panel.runner.owns_token(disarm_token)

    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")
    assert panel.runner.state == "stopped"
    assert adapter.state is HostedSfcState.STOPPED
    assert adapter.active is False
    assert [item[0] for item in panel.actions] == ["write_do", "stop", "disarm"]


def test_confirmed_stop_allows_new_chart_run_to_dispatch_later_step() -> None:
    panel = _PanelHarness()
    chart = _chart(
        _step("first"),
        _step("second", _do("secondDo")),
        transitions=(_level_transition("advance", "first", "second"),),
    )
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    assert panel.runner.state == "idle"
    assert panel.actions == []

    assert adapter.stop(panel.now_ms, "operator_stop")
    stop_token = panel.actions[-1][2]
    assert [item[0] for item in panel.actions] == ["stop"]
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = panel.actions[-1][2]
    assert panel.actions[-1][0] == "disarm"
    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")
    assert panel.runner.state == "stopped"
    assert panel.runner.stop_terminal_confirmed
    assert adapter.state is HostedSfcState.STOPPED

    # A fresh chart lease may begin after the correlated STOP and disarm are
    # terminal. Advancing from Step 1 to Step 2 should let runner.start() open
    # a new STOP-attempt scope for the child action.
    panel.now_ms += 10
    assert adapter.start(panel.now_ms)
    panel.now_ms += 1
    panel.observation = _observation(
        sequence=1,
        image=1,
        received_at_ms=panel.now_ms,
    )
    adapter.tick(panel.now_ms)
    panel.now_ms += 1
    panel.observation = _observation(
        sequence=2,
        image=1,
        received_at_ms=panel.now_ms,
    )
    adapter.tick(panel.now_ms)

    assert adapter.active, adapter.status.message
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "second"
    assert panel.runner.state == "running"
    assert panel.runner.stop_attempted is False
    assert [item[0] for item in panel.actions] == ["stop", "disarm", "write_do"]
    assert adapter.state is HostedSfcState.RUNNING


def test_rejected_child_after_confirmed_stop_keeps_chart_lease_resolved() -> None:
    panel = _PanelHarness()
    waiting_adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)
    assert waiting_adapter.start(panel.now_ms)
    assert panel.runner.state == "idle"

    assert waiting_adapter.stop(panel.now_ms, "operator_stop")
    stop_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")
    assert panel.runner.stop_terminal_confirmed
    actions_after_stop = list(panel.actions)

    # The adapter's checks pass, but the runner's final admission check sees
    # the newly closed gate and rejects before starting the child run.
    panel.precondition_responses.extend(
        [None, None, None, "fresh admission precondition unavailable"]
    )
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)
    adapter.start(panel.now_ms)

    assert adapter.state is HostedSfcState.STOPPED
    assert adapter.active is False
    assert panel.runner.state == "stopped"
    assert panel.runner.stop_terminal_confirmed
    assert panel.actions == actions_after_stop


@pytest.mark.parametrize("runner_condition", ["active", "unresolved"])
def test_new_chart_is_blocked_while_shared_runner_is_active_or_unresolved(
    runner_condition: str,
) -> None:
    panel = _PanelHarness()
    first_adapter = panel.make_adapter(_single_do_chart(), authorized=True)
    assert first_adapter.start(panel.now_ms)
    assert panel.runner.state == "running"

    if runner_condition == "unresolved":
        first_adapter.on_transport_ending()
        assert panel.runner.state == "unresolved"

    actions_before = list(panel.actions)
    next_adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert next_adapter.start(panel.now_ms) is False
    assert next_adapter.state is HostedSfcState.IDLE
    assert next_adapter.active is False
    expected_runner_state = "running" if runner_condition == "active" else runner_condition
    assert panel.runner.state == expected_runner_state
    assert f"state='{expected_runner_state}'" in next_adapter.status.message
    expected_runner_active = runner_condition == "active" or runner_condition == "unresolved"
    assert f"active={expected_runner_active}" in next_adapter.status.message
    assert "stop_attempted=False" in next_adapter.status.message
    assert "stop_terminal_confirmed=False" in next_adapter.status.message
    assert panel.actions == actions_before


@pytest.mark.parametrize("lease_loss", ["disconnect", "identity"])
def test_di_only_chart_fails_locally_on_lease_loss_without_controller_stop(
    lease_loss: str,
) -> None:
    panel = _PanelHarness()
    chart = _di_only_three_step_loop_chart()
    assert all(not step.entry_actions for step in chart.steps)
    assert all(transition.stable_ms == 1000 for transition in chart.transitions)
    assert all(transition.guard.channel == 3 for transition in chart.transitions)
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.WAITING_INPUT
    assert panel.runner.state == "idle"
    assert panel.actions == []

    if lease_loss == "disconnect":
        adapter.on_disconnected()
    else:
        panel.connection_session = ("transport", 2)
        panel.now_ms += 1
        adapter.tick(panel.now_ms)

    assert adapter.state is HostedSfcState.FAILED
    assert adapter.active is False
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.FAULTED
    assert adapter.runtime_snapshot.reason.startswith("Locally interrupted:")
    assert adapter._runtime is None
    assert "no SFC physical child/STOP was dispatched" in adapter.status.message
    assert "controller/output state not read back" in adapter.status.message
    assert panel.runner.state == "idle"
    assert panel.actions == []
    assert all(
        event.kind not in {RuntimeEventKind.STOP, RuntimeEventKind.CONTROLLED_STOP_REQUIRED}
        for event in adapter.runtime_snapshot.events
    )


    # Duplicate lifecycle notifications and late child statuses cannot turn a
    # local failure into an unresolved controller lease or restart the chart.
    adapter.on_disconnected()
    adapter.on_transport_ending()
    child_status_before_late_callbacks = adapter.child_status
    for state in ("stopping", "unresolved", "completed"):
        adapter.on_child_status(
            DirectSequenceStatus(
                state=state,
                mode="direct_psoc",
                current_block_id=None,
                completed_blocks=1,
                total_blocks=1,
                message="late status without a dispatched child",
            )
        )
    panel.now_ms += 1
    adapter.tick(panel.now_ms)

    assert adapter.state is HostedSfcState.FAILED
    assert adapter.active is False
    assert adapter.child_status is child_status_before_late_callbacks
    assert panel.runner.state == "idle"
    assert panel.actions == []


def test_transport_ending_is_conservative_before_worker_disconnect_even_without_child() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    assert panel.runner.state == "idle"
    assert panel.actions == []

    # The panel calls this before request_disconnect; its worker may still own
    # shutdown work, so the no-child shortcut must not release the chart lease.
    adapter.on_transport_ending()

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert panel.runner.state == "idle"
    assert panel.actions == []

    # The later socket-closed callback cannot downgrade that uncertainty.
    adapter.on_disconnected()
    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert panel.actions == []


def test_disconnect_cannot_release_a_preexisting_unresolved_lease_with_clear_dispatch_latch() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    assert adapter._may_have_dispatched_or_stopped is False
    adapter.on_child_status(
        DirectSequenceStatus(
            state="unresolved",
            mode="direct_psoc",
            current_block_id=None,
            completed_blocks=0,
            total_blocks=0,
            message="runner reports shutdown uncertainty",
        )
    )
    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter._may_have_dispatched_or_stopped is False

    adapter.on_disconnected()

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert adapter._may_have_dispatched_or_stopped is False
    assert panel.runner.state == "idle"
    assert panel.actions == []


def test_di_only_stable_edge_progress_uses_fresh_samples_without_child_dispatch() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)
    assert adapter.start(panel.now_ms)

    sequence = 0

    def sample(at_ms: int, *, high: bool) -> None:
        nonlocal sequence
        sequence += 1
        panel.now_ms = at_ms
        panel.observation = _observation(
            sequence=sequence,
            image=(1 << 2) if high else 0,
            received_at_ms=at_ms,
        )
        adapter.tick(at_ms)

    # Arm DI3 low, then hold its rising edge with fresh acquisitions 200 ms
    # apart. The first transition qualifies after 1000 source milliseconds.
    sample(1001, high=False)
    sample(1201, high=True)
    for at_ms in (1401, 1601, 1801, 2001):
        sample(at_ms, high=True)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.transitions[0].state is PredicateState.PENDING

    sample(2201, high=True)

    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "second"
    assert adapter.runtime_snapshot.transitions[0].state is PredicateState.PENDING
    assert adapter.runtime_snapshot.state is RuntimeState.WAITING_TRANSITION
    assert adapter.runtime_snapshot.limiting_deadline_ms is not None
    assert panel.now_ms < adapter.runtime_snapshot.limiting_deadline_ms
    assert not any(
        event.kind in {RuntimeEventKind.FAULT, RuntimeEventKind.STOP}
        for event in adapter.runtime_snapshot.events
    )
    assert adapter.active is True
    assert panel.runner.state == "idle"
    assert panel.actions == []

    # The next edge is still pending well before its 5 s transition deadline.
    sample(2401, high=False)
    sample(2601, high=True)
    for at_ms in (2801, 3001, 3201):
        sample(at_ms, high=True)
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.transitions[0].state is PredicateState.PENDING
    assert panel.now_ms < adapter.runtime_snapshot.transitions[0].deadline_ms
    assert adapter.active is True
    assert panel.runner.state == "idle"
    assert panel.actions == []

    last_sample_sequence = adapter.runtime_snapshot.input_sample_sequence
    last_input_age_ms = adapter.runtime_snapshot.input_age_ms
    panel.now_ms += 100
    adapter.on_disconnected()
    assert adapter.state is HostedSfcState.FAILED
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.state is RuntimeState.FAULTED
    assert adapter.runtime_snapshot.input_sample_sequence == last_sample_sequence
    assert adapter.runtime_snapshot.input_age_ms == last_input_age_ms + 100
    assert adapter.runtime_snapshot.evaluated_at_ms == panel.now_ms
    assert not any(
        event.kind in {RuntimeEventKind.STOP, RuntimeEventKind.CONTROLLED_STOP_REQUIRED}
        for event in adapter.runtime_snapshot.events
    )
    assert adapter._runtime is None
    assert panel.runner.state == "idle"
    assert panel.actions == []


@pytest.mark.parametrize("start_outcome", ["rejected", "exception"])
def test_child_dispatch_attempt_latches_uncertainty_before_synchronous_disconnect(
    start_outcome: str,
) -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    def disconnect_during_start(*args: object, **kwargs: object) -> bool:
        del args, kwargs
        adapter.on_disconnected()
        if start_outcome == "exception":
            raise RuntimeError("runner start callback failed")
        return False

    panel.runner.start = disconnect_during_start  # type: ignore[method-assign]

    assert adapter.start(panel.now_ms)

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert "physical STOP/output result is unknown" in adapter.status.message
    assert panel.actions == []


def test_completed_child_does_not_clear_dispatch_latch_during_di_wait() -> None:
    panel = _PanelHarness(observation=_observation(sequence=1, image=0, received_at_ms=1000))
    chart = _chart(
        _step("physical", _do()),
        _step("waitForInput"),
        transitions=(_level_transition("advance", "physical", "waitForInput", channel=3),),
    )
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    write_token = panel.actions[0][2]
    assert panel.runner.on_action_finished(write_token, True, "write ACK")
    panel.runner.tick()
    assert panel.runner.state == "completed"
    assert adapter.state is HostedSfcState.RUNNING
    assert adapter.runtime_snapshot is not None
    assert adapter.runtime_snapshot.active_step_id == "physical"
    assert adapter.runtime_snapshot.active_action_ticket is None
    assert [item[0] for item in panel.actions] == ["write_do"]

    adapter.on_disconnected()

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert panel.runner.state == "completed"
    assert [item[0] for item in panel.actions] == ["write_do"]


def test_stop_attempt_before_first_child_keeps_disconnect_unresolved() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    assert panel.actions == []
    assert adapter.stop(panel.now_ms, "operator_stop")
    assert [item[0] for item in panel.actions] == ["stop"]
    stop_token = panel.actions[-1][2]
    assert panel.runner.owns_token(stop_token)
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    assert [item[0] for item in panel.actions] == ["stop", "disarm"]
    disarm_token = panel.actions[-1][2]
    assert panel.runner.owns_token(disarm_token)

    adapter.on_disconnected()

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert panel.runner.state == "unresolved"
    assert [item[0] for item in panel.actions] == ["stop", "disarm"]


def test_external_stop_attempt_latches_before_synchronous_disconnect() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)
    assert adapter.start(panel.now_ms)
    original_request_external_stop = panel.runner.request_external_stop

    def disconnect_during_stop(*args: object, **kwargs: object) -> bool:
        accepted = original_request_external_stop(*args, **kwargs)
        adapter.on_disconnected()
        return accepted

    panel.runner.request_external_stop = disconnect_during_stop  # type: ignore[method-assign]

    assert adapter.stop(panel.now_ms, "operator_stop")

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert adapter.active is True
    assert panel.runner.state == "unresolved"
    assert [item[0] for item in panel.actions] == ["stop"]


@pytest.mark.parametrize(
    "lease_loss",
    [
        "disconnect",
        "transport_ending",
        "control_identity",
        "connection_identity",
        "runtime_identity",
        "runner_unknown",
    ],
)
def test_unknown_disconnect_or_identity_change_freezes_child_and_ignores_late_work(
    lease_loss: str,
) -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    write_token = panel.actions[0][2]
    if lease_loss == "disconnect":
        adapter.on_disconnected()
    elif lease_loss == "transport_ending":
        adapter.on_transport_ending()
    elif lease_loss == "control_identity":
        panel.control_session = ("control", 2)
        panel.now_ms += 1
        adapter.tick(panel.now_ms)
    elif lease_loss == "connection_identity":
        panel.connection_session = ("transport", 2)
        panel.now_ms += 1
        adapter.tick(panel.now_ms)
    elif lease_loss == "runtime_identity":
        panel.runtime_session_id = "runtime-session-2"
        panel.now_ms += 1
        adapter.tick(panel.now_ms)
    else:
        panel.runner.on_transport_ending("STOP/output outcome is unknown")

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert panel.runner.state == "unresolved"
    assert [item[0] for item in panel.actions] == ["write_do"]

    panel.now_ms += 10
    adapter.tick(panel.now_ms)
    panel.runner.tick()
    assert adapter.stop(panel.now_ms) is False
    assert panel.runner.on_action_finished(write_token, True, "late write ACK") is False
    adapter.on_child_status(
        DirectSequenceStatus(
            state="completed",
            mode="direct_psoc",
            current_block_id=None,
            completed_blocks=1,
            total_blocks=1,
            message="late child callback",
        )
    )
    adapter.tick(panel.now_ms + 1)
    panel.runner.tick()

    assert adapter.state is HostedSfcState.UNRESOLVED
    assert panel.runner.state == "unresolved"
    assert [item[0] for item in panel.actions] == ["write_do"]


def test_hosted_lifecycle_trace_is_event_driven_and_includes_action_context() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    trace = _trace_messages(panel)
    assert any("run started" in message for message in trace)
    assert any("step entered name='initial' id='initial'" in message for message in trace)
    dispatched = [message for message in trace if "action dispatch requested" in message]
    accepted = [message for message in trace if "action accepted by SFC adapter" in message]
    admitted = [message for message in trace if "action admitted" in message]
    assert len(dispatched) == len(accepted) == len(admitted) == 1
    context = "step='initial' id='initial' action=1/1 type='set_do' id='writeDo'"
    assert context in dispatched[0]
    assert context in accepted[0]
    assert context in admitted[0]
    assert "physical_runner_admission='pending'" in accepted[0]
    assert "physical_queueing='unconfirmed'" in admitted[0]
    assert not any("action started" in message for message in trace)
    assert trace.index(dispatched[0]) < trace.index(accepted[0]) < trace.index(admitted[0])

    before_ticks = list(trace)
    for _ in range(3):
        panel.now_ms += 10
        adapter.tick(panel.now_ms)
    assert _trace_messages(panel) == before_ticks

    write_token = panel.actions[0][2]
    assert panel.runner.on_action_finished(write_token, True, "Modbus write ACK")
    panel.runner.tick()

    trace = _trace_messages(panel)
    completed = [message for message in trace if "action completed" in message]
    assert len(completed) == 1
    assert "step='initial' id='initial' action=1/1 type='set_do' id='writeDo'" in completed[0]
    assert "result='write_ack'" in completed[0]
    assert "verification=write_ack_only_output_not_verified" in completed[0]
    acknowledgements = [message for message in trace if "action write acknowledged" in message]
    assert len(acknowledgements) == 1
    assert "physical_output='unverified'" in acknowledgements[0]
    assert trace.index(acknowledgements[0]) < trace.index(completed[0])
    assert any("run completed" in message for message in trace)


def test_hosted_move_trace_includes_point_name_and_id() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_move_chart(), authorized=True)

    assert adapter.start(panel.now_ms)

    admitted = [message for message in _trace_messages(panel) if "action admitted" in message]
    assert len(admitted) == 1
    assert "step='Approach pick' id='approach' action=1/1" in admitted[0]
    assert "type='move_xy_counts' id='moveToPick'" in admitted[0]
    assert "point='Pick approach' id='pickPoint'" in admitted[0]
    assert "physical_queueing='unconfirmed'" in admitted[0]


def test_hosted_repeat_trace_labels_the_parent_action_as_aggregate() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_repeat_chart(), authorized=True)

    assert adapter.start(panel.now_ms)

    admitted = [message for message in _trace_messages(panel) if "action admitted" in message]
    assert len(admitted) == 1
    assert "action=1/1 type='repeat' id='repeatGroup'" in admitted[0]
    assert "scope='aggregate'" in admitted[0]
    assert "nestedWrite" not in admitted[0]


def test_hosted_trace_reports_transition_and_stop_reasons_once() -> None:
    panel = _PanelHarness(observation=_observation(sequence=1, image=0, received_at_ms=1000))
    chart = _chart(
        _step("first", name="Wait for input"),
        _step("second", _do("afterInput"), name="Continue"),
        transitions=(_level_transition("inputHigh", "first", "second"),),
    )
    adapter = panel.make_adapter(chart, authorized=True)

    assert adapter.start(panel.now_ms)
    panel.now_ms += 1
    panel.observation = _observation(sequence=2, image=1, received_at_ms=panel.now_ms)
    adapter.tick(panel.now_ms)
    panel.now_ms += 1
    adapter.tick(panel.now_ms)

    trace = _trace_messages(panel)
    transition_lines = [message for message in trace if "transition taken" in message]
    assert len(transition_lines) == 1
    assert "id='inputHigh'" in transition_lines[0]
    assert "from='Wait for input' id='first'" in transition_lines[0]
    assert "to='Continue' id='second'" in transition_lines[0]
    assert "reason=" in transition_lines[0]
    step_entered = next(
        message for message in trace if "step entered name='Continue' id='second'" in message
    )
    action_admitted = next(message for message in trace if "action admitted" in message)
    assert "step='Continue' id='second'" in action_admitted
    assert trace.index(transition_lines[0]) < trace.index(action_admitted)
    assert trace.index(step_entered) < trace.index(action_admitted)

    waiting_panel = _PanelHarness(
        observation=_observation(sequence=1, image=0, received_at_ms=1000)
    )
    waiting_adapter = waiting_panel.make_adapter(_di_only_three_step_loop_chart(), authorized=True)
    assert waiting_adapter.start(waiting_panel.now_ms)
    assert waiting_adapter.stop(waiting_panel.now_ms, "operator_pause")

    stop_lines = [message for message in _trace_messages(waiting_panel) if "stop requested" in message]
    assert len(stop_lines) == 1
    assert "reason='operator_pause'" in stop_lines[0]


def test_hosted_trace_reports_action_failure_and_runner_stop_cause() -> None:
    panel = _PanelHarness()
    adapter = panel.make_adapter(_single_do_chart(), authorized=True)

    assert adapter.start(panel.now_ms)
    write_token = panel.actions[0][2]
    assert panel.runner.on_action_finished(write_token, False, "Modbus write rejected")
    stop_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(stop_token, True, "STOP ALL confirmed")
    disarm_token = panel.actions[-1][2]
    assert panel.runner.on_action_finished(disarm_token, True, "service disarmed")

    trace = _trace_messages(panel)
    failures = [message for message in trace if "action failed" in message]
    assert len(failures) == 1
    assert "step='initial' id='initial' action=1/1 type='set_do' id='writeDo'" in failures[0]
    assert "result='failed'" in failures[0]
    assert "Modbus write rejected" in failures[0]
    assert any(
        "controlled stop required" in message and "Modbus write rejected" in message
        for message in trace
    )
