"""Payload-result transition contract and offline predicate behavior."""

from dataclasses import replace

import pytest

from scara_studio.sfc.contract import (
    GuardPayloadResult,
    SFCChart,
    dumps_chart,
    loads_chart,
)
from scara_studio.sfc.events import RuntimeEventKind, RuntimeState
from scara_studio.sfc.plc_image import PlcImageError, compile_plc_chart
from scara_studio.sfc.simulation import SfcSimulation
from scara_studio.sfc.predicates import (
    GuardEvaluator,
    PredicateState,
    guard_requires_di,
    guard_requires_payload_result,
)
from test_sfc_inputs_runtime import _chart_mapping


_ESTIMATED_MOVE_Z = {
    "id": "lift",
    "type": "move_z_counts",
    "point_id": "target",
    "speed_rpm": 100,
    "acceleration": 80,
    "timeout_ms": 1000,
    "payload_estimate": True,
}


def _chart_mapping_with_payload_result(
    result: str = "good", *, schema_version: int = 2
) -> dict[str, object]:
    mapping = _chart_mapping(guard={"kind": "payload_result", "result": result})
    mapping["schema_version"] = schema_version
    mapping["execution_owner"] = "studio_hosted"
    mapping["steps"][0]["entry_actions"] = [_ESTIMATED_MOVE_Z.copy()]
    mapping["points"] = [{
        "id": "target",
        "name": "Target",
        "encoder_counts": [100, 200, 300],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }]
    return mapping


def test_payload_result_guard_round_trips_as_a_typed_sfc_guard():
    chart = SFCChart.from_mapping(_chart_mapping_with_payload_result())

    guard = chart.transitions[0].guard
    assert guard == GuardPayloadResult("good")
    assert guard.kind == "payload_result"
    assert chart.to_mapping()["transitions"][0]["guard"] == {
        "kind": "payload_result",
        "result": "good",
    }
    assert loads_chart(dumps_chart(chart)) == chart


@pytest.mark.parametrize("result", ["underload", "good", "oversize"])
def test_payload_result_contract_accepts_only_named_results(result):
    chart = SFCChart.from_mapping(_chart_mapping_with_payload_result(result))
    assert chart.transitions[0].guard.result == result


def test_schema_v3_round_trips_overload_as_a_distinct_payload_result():
    chart = SFCChart.from_mapping(
        _chart_mapping_with_payload_result("overload", schema_version=3)
    )

    assert chart.schema_version == 3
    assert chart.transitions[0].guard == GuardPayloadResult("overload")
    assert loads_chart(dumps_chart(chart)) == chart


def test_schema_v2_overload_alias_keeps_its_historical_oversize_meaning():
    mapping = _chart_mapping_with_payload_result("overload", schema_version=2)
    chart = SFCChart.from_mapping(mapping)

    assert chart.schema_version == 2
    assert chart.transitions[0].guard == GuardPayloadResult("oversize")
    assert chart.to_mapping()["transitions"][0]["guard"]["result"] == "oversize"


def test_payload_result_guard_preserves_the_new_overload_name():
    assert GuardPayloadResult("overload").result == "overload"


@pytest.mark.parametrize("result", [None, "unknown", "Good", True, 1])
def test_payload_result_contract_rejects_missing_or_unknown_results(result):
    mapping = _chart_mapping_with_payload_result()
    mapping["transitions"][0]["guard"] = {"kind": "payload_result", "result": result}

    with pytest.raises(ValueError, match="SFC schema validation failed"):
        SFCChart.from_mapping(mapping)


def test_plc_owned_chart_explicitly_rejects_payload_result_transition():
    mapping = _chart_mapping_with_payload_result()
    mapping["execution_owner"] = "plc"

    with pytest.raises(ValueError, match="Studio-hosted SFC execution"):
        SFCChart.from_mapping(mapping)


def test_payload_result_must_be_a_direct_guard_and_every_outgoing_branch_must_match():
    grouped = _chart_mapping_with_payload_result()
    grouped["transitions"][0]["guard"] = {
        "op": "and",
        "terms": [
            {"kind": "payload_result", "result": "good"},
            {"kind": "always"},
        ],
    }
    with pytest.raises(ValueError, match="direct transition guards"):
        SFCChart.from_mapping(grouped)

    mixed = _chart_mapping_with_payload_result()
    mixed["transitions"].append({
        "id": "fallback",
        "from": "step-a",
        "to": "step-c",
        "guard": {"kind": "always"},
        "stable_ms": 0,
        "wait_timeout_ms": 100,
        "priority": 1,
    })
    with pytest.raises(ValueError, match="Every outgoing transition"):
        SFCChart.from_mapping(mixed)

    duplicate = _chart_mapping_with_payload_result()
    duplicate["transitions"].append({
        "id": "duplicate-good",
        "from": "step-a",
        "to": "step-c",
        "guard": {"kind": "payload_result", "result": "good"},
        "stable_ms": 0,
        "wait_timeout_ms": 100,
        "priority": 1,
    })
    with pytest.raises(ValueError, match="unique results"):
        SFCChart.from_mapping(duplicate)


def test_payload_result_does_not_accept_di_stability_debounce():
    mapping = _chart_mapping_with_payload_result()
    mapping["transitions"][0]["stable_ms"] = 1

    with pytest.raises(ValueError, match="stable_ms without a DI predicate"):
        SFCChart.from_mapping(mapping)


def test_payload_result_requires_one_final_estimated_move_z_action():
    missing = _chart_mapping_with_payload_result()
    missing["steps"][0]["entry_actions"] = []
    with pytest.raises(ValueError, match="exactly one move_z_counts"):
        SFCChart.from_mapping(missing)

    multiple = _chart_mapping_with_payload_result()
    multiple["steps"][0]["entry_actions"] = [
        _ESTIMATED_MOVE_Z.copy(),
        {**_ESTIMATED_MOVE_Z, "id": "lift-again"},
    ]
    with pytest.raises(ValueError, match="exactly one move_z_counts"):
        SFCChart.from_mapping(multiple)

    not_last = _chart_mapping_with_payload_result()
    not_last["steps"][0]["entry_actions"].append({
        "id": "after-lift",
        "type": "wait_time",
        "duration_ms": 50,
    })
    with pytest.raises(ValueError, match="to be last"):
        SFCChart.from_mapping(not_last)


def test_plc_compiler_explicitly_rejects_payload_result_guard_models():
    chart = SFCChart.from_mapping(_chart_mapping_with_payload_result())
    plc_chart = replace(chart, execution_owner="plc")

    with pytest.raises(PlcImageError, match="payload-result transitions"):
        compile_plc_chart(plc_chart)


def test_payload_result_guard_is_unavailable_without_a_result_and_matches_exactly():
    guard = GuardPayloadResult("good")
    evaluator = GuardEvaluator(guard, stable_ms=0, eligible_at_ms=0)

    missing = evaluator.evaluate(
        now_ms=1,
        observation=None,
        observation_is_new=False,
    )
    assert missing.state is PredicateState.UNAVAILABLE
    assert missing.explanation.expected == "good"

    matching = evaluator.evaluate(
        now_ms=2,
        observation=None,
        observation_is_new=False,
        payload_result="good",
    )
    assert matching.state is PredicateState.TRUE
    assert matching.explanation.actual == "good"

    mismatching = evaluator.evaluate(
        now_ms=3,
        observation=None,
        observation_is_new=False,
        payload_result="underload",
    )
    assert mismatching.state is PredicateState.FALSE


def test_payload_result_guard_does_not_require_a_di_sample():
    guard = GuardPayloadResult("oversize")

    assert guard_requires_di(guard) is False
    assert guard_requires_payload_result(guard) is True


def test_overload_guard_matches_only_an_overload_result():
    evaluator = GuardEvaluator(GuardPayloadResult("overload"), stable_ms=0, eligible_at_ms=0)

    assert evaluator.evaluate(
        now_ms=1, observation=None, observation_is_new=False, payload_result="oversize"
    ).state is PredicateState.FALSE
    assert evaluator.evaluate(
        now_ms=2, observation=None, observation_is_new=False, payload_result="overload"
    ).state is PredicateState.TRUE


def test_virtual_preview_clears_old_result_and_uses_an_explicit_new_selection():
    chart = SFCChart.from_mapping(_chart_mapping_with_payload_result())
    preview = SfcSimulation(
        chart,
        motion_duration_ms=1,
        action_ack_delay_ms=0,
        action_terminal_delay_ms=0,
    )
    preview.set_payload_result("oversize")

    started = preview.start(0)
    assert started.payload_result is None
    assert started.runtime.active_step_id == "step-a"

    after_estimate = preview.tick(1)
    assert after_estimate.runtime.actions_done is True
    preview.set_payload_result("good")
    advanced = preview.tick(2)

    assert advanced.payload_result == "good"
    assert advanced.runtime.active_step_id == "step-b"


def test_virtual_preview_takes_the_explicit_overload_path():
    chart = SFCChart.from_mapping(
        _chart_mapping_with_payload_result("overload", schema_version=3)
    )
    preview = SfcSimulation(
        chart,
        motion_duration_ms=1,
        action_ack_delay_ms=0,
        action_terminal_delay_ms=0,
    )

    preview.start(0)
    preview.tick(1)
    preview.set_payload_result("overload")
    advanced = preview.tick(2)

    assert advanced.payload_result == "overload"
    assert advanced.runtime.active_step_id == "step-b"


@pytest.mark.parametrize("payload_result", [None, "underload"])
def test_virtual_preview_does_not_branch_on_missing_or_mismatched_result(payload_result):
    chart = SFCChart.from_mapping(_chart_mapping_with_payload_result())
    preview = SfcSimulation(
        chart,
        motion_duration_ms=1,
        action_ack_delay_ms=0,
        action_terminal_delay_ms=0,
    )
    preview.start(0)
    preview.tick(1)
    if payload_result is not None:
        preview.set_payload_result(payload_result)

    pending = preview.tick(2)
    assert pending.runtime.active_step_id == "step-a"

    expired = preview.tick(101)
    assert expired.runtime.state is RuntimeState.FAULTED
    assert expired.runtime.active_step_id == "step-a"
    assert any(
        event.kind is RuntimeEventKind.CONTROLLED_STOP_REQUIRED
        and event.details.get("code") == "transition_timeout"
        for event in expired.runtime.events
    )
