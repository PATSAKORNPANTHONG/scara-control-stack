"""Saved branch priority is explicit; one evaluation cannot skip Steps."""

import pytest

from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.events import RuntimeEventKind
from test_sfc_inputs_runtime import _chart_mapping, _runtime, _transition


def _branch_chart():
    mapping = _chart_mapping()
    # Deliberately put the lower-priority branch first in saved document order.
    mapping["transitions"] = [
        _transition("later-priority", "step-a", "step-b", {"kind": "always"}, priority=8),
        _transition("first-priority", "step-a", "step-c", {"kind": "always"}, priority=2),
        _transition("next-visit", "step-c", "step-b", {"kind": "always"}),
    ]
    return mapping


def test_competing_true_guards_use_saved_priority_and_take_one_transition_per_tick():
    runtime = _runtime(_branch_chart())
    runtime.start(1000, "test-session")
    first = runtime.tick(1001)
    assert first.active_step_id == "step-c"
    taken = [event.transition_id for event in first.events
             if event.kind is RuntimeEventKind.TRANSITION_TAKEN]
    assert taken == ["first-priority"]

    second = runtime.tick(1002)
    assert second.active_step_id == "step-b"
    taken = [event.transition_id for event in second.events
             if event.kind is RuntimeEventKind.TRANSITION_TAKEN]
    assert taken == ["first-priority", "next-visit"]


def test_competing_branches_reject_ambiguous_duplicate_priority_before_run():
    mapping = _branch_chart()
    mapping["transitions"][0]["priority"] = 2
    with pytest.raises(ValueError, match="must be unique"):
        SFCChart.from_mapping(mapping)


def test_parallel_join_fields_are_not_silently_accepted_as_sequential_chart():
    mapping = _branch_chart()
    mapping["parallel_joins"] = [{"from": ["step-b", "step-c"], "to": "step-a"}]
    with pytest.raises(ValueError, match="unknown field.*parallel_joins"):
        SFCChart.from_mapping(mapping)
