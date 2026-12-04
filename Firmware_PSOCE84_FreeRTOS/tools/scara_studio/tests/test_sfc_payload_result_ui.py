"""Offline UI coverage for payload-result transition editing and display."""

from dataclasses import replace

import pytest

from scara_studio.models import MoveZCountsNode, ProgramPoint
from scara_studio.sfc.contract import (
    GuardAlways,
    GuardEdge,
    GuardLevel,
    GuardPayloadResult,
    SFCChart,
    Step,
    Transition,
)
from scara_studio.ui.sfc_editor import SFCEditor
from scara_studio.ui.sfc_inspector import GuardConditionDialog


def _chart(guard=GuardLevel(1, True), *, schema_version=2):
    return SFCChart(
        schema_version=schema_version,
        program_kind="sfc",
        chart_id="payloadResultUiChart",
        name="Payload result UI",
        revision=1,
        execution_owner="studio_hosted",
        initial_step_id="start",
        points=(
            ProgramPoint.from_mapping(
                {
                    "id": "target",
                    "name": "Target",
                    "encoder_counts": [100, 200, 300],
                    "provenance": {
                        "source": "manual",
                        "calibration_fingerprint": None,
                    },
                }
            ),
        ),
        tools=(),
        steps=(
            Step(
                "start",
                "Estimate",
                (MoveZCountsNode("estimate_move", "target", 100, 80, 1000, payload_estimate=True),),
                600_000,
            ),
            Step("finish", "Finish", (), 600_000),
        ),
        transitions=(Transition("advance", "start", "finish", guard, 0, 10_000, 0),),
    )


@pytest.mark.parametrize("result", ["underload", "good", "oversize", "overload"])
def test_payload_result_guard_edits_through_editor_and_updates_canvas(qtbot, result):
    editor = SFCEditor(_chart(schema_version=3 if result == "overload" else 2))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector

    kind_index = inspector.guard_kind.findData("payload_result")
    assert kind_index >= 0
    inspector.guard_kind.setCurrentIndex(kind_index)
    assert inspector.guard_pages.currentWidget() is inspector.payload_result_page
    assert [
        inspector.payload_result.itemData(index)
        for index in range(inspector.payload_result.count())
    ] == ["underload", "good", "oversize", "overload"]
    inspector.payload_result.setCurrentIndex(inspector.payload_result.findData(result))
    inspector.apply_button.click()

    transition = editor._chart.transitions[0]
    assert transition.guard == GuardPayloadResult(result)
    card = editor._transition_cards["advance"]
    assert card.condition_text == f"Payload result: {result}"
    assert f"Payload result: {result}" in card.toolTip()
    assert "Chart structure is valid" in editor.validation.text()
    assert editor.validation.accessibleDescription() == editor.validation.text()

    editor.undo_stack.undo()
    assert editor._chart.transitions[0].guard == GuardLevel(1, True)
    editor.undo_stack.redo()
    assert editor._chart.transitions[0].guard == GuardPayloadResult(result)


def test_payload_result_inspector_explains_source_step_and_branch_requirements(qtbot):
    editor = SFCEditor(_chart(GuardPayloadResult("good"), schema_version=3))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")

    help_text = editor.inspector.payload_result_help.text().lower()
    assert editor.inspector.guard_kind.currentData() == "payload_result"
    assert "studio-hosted execution" in help_text
    assert "move z (counts)" in help_text
    assert "payload estimation enabled" in help_text
    assert "direct payload result" in help_text
    assert "each result used once" in help_text
    assert "controlled stop" in help_text
    assert "explicit overload path" in help_text


def test_payload_paths_create_three_editable_destinations_in_one_undo(qtbot):
    chart = _chart()
    editor = SFCEditor(replace(chart, steps=chart.steps[:1], transitions=()))
    qtbot.addWidget(editor)
    editor._select("step", "start")
    editor.add_payload_branches_button.click()
    assert editor._chart.schema_version == 3
    assert [step.name for step in editor._chart.steps[1:]] == [
        "Underload", "Good", "Oversize", "Overload"
    ]
    assert [t.guard.result for t in editor._chart.transitions] == [
        "underload", "good", "oversize", "overload"
    ]
    assert len({t.to_step_id for t in editor._chart.transitions}) == 4
    editor.undo_stack.undo()
    assert not editor._chart.transitions


def test_new_overload_guard_keeps_its_distinct_result_name():
    assert GuardPayloadResult("overload").result == "overload"


def test_editing_a_v2_chart_to_add_an_overload_path_upgrades_it_to_v3(qtbot):
    editor = SFCEditor(_chart(GuardLevel(1, True)))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector
    inspector.guard_kind.setCurrentIndex(inspector.guard_kind.findData("payload_result"))
    inspector.payload_result.setCurrentIndex(inspector.payload_result.findData("overload"))
    inspector.apply_button.click()

    assert editor._chart.schema_version == 3
    assert editor._chart.transitions[0].guard == GuardPayloadResult("overload")


def test_new_blank_sfc_chart_uses_v3():
    assert SFCEditor._empty_chart().schema_version == 3


def test_emergency_nc_input_stops_hosted_chart_before_next_tick(qtbot, monkeypatch):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    words = [0] * 125
    monkeypatch.setattr(panel, "_snapshot_words", lambda snapshot: words)
    monkeypatch.setattr(panel, "_input_word_fresh", lambda *args: True)
    monkeypatch.setattr(panel, "_source_quality", lambda *args, **kwargs: ("fresh", True, 0))
    pending = object()
    panel._pending_hosted_sfc_start = pending
    stopped = []
    monkeypatch.setattr(panel, "stop_sfc", lambda reason: stopped.append(reason))

    words[4] = 4
    panel._update_emergency(object())
    assert panel._emergency_active is False
    words[4] = 0
    with qtbot.waitSignal(panel.emergency_changed) as signal:
        panel._update_emergency(object())
    assert signal.args == [True]
    assert stopped == ["emergency_input"]
    panel._advance_sfc_and_runner()
    assert stopped == ["emergency_input", "emergency_input"]
    panel._pending_hosted_sfc_start = None
    panel._update_emergency(None)
    assert panel._emergency_active is None


def test_nested_condition_editor_does_not_offer_payload_result(qtbot):
    dialog = GuardConditionDialog()
    qtbot.addWidget(dialog)

    assert dialog.kind_combo.findData("payload_result") == -1


def test_new_transitions_still_start_with_existing_guard_behavior(qtbot):
    editor = SFCEditor(_chart(GuardAlways()))
    qtbot.addWidget(editor)
    editor._select("step", "start")
    editor.add_transition()

    assert len(editor._chart.transitions) == 2
    assert isinstance(editor._chart.transitions[-1].guard, GuardEdge)
