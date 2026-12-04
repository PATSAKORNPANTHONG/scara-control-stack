"""Offline transition-guard editing and save behavior."""

import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from scara_studio.sfc.contract import (
    GuardEdge,
    GuardGroup,
    GuardLevel,
    GuardTimer,
    SFCChart,
    Step,
    Transition,
    loads_chart,
)
from scara_studio.ui.sfc_editor import SFCEditor
from scara_studio.ui.sfc_inspector import GuardGroupDialog
from scara_studio.ui.sfc_workbench import SFCWorkbench


def _chart(guard):
    return SFCChart(
        schema_version=2,
        program_kind="sfc",
        chart_id="guardEditingChart",
        name="Guard editing",
        revision=1,
        execution_owner="studio_hosted",
        initial_step_id="start",
        points=(),
        tools=(),
        steps=(Step("start", "Start", (), 600_000), Step("finish", "Finish", (), 600_000)),
        transitions=(Transition("advance", "start", "finish", guard, 0, 10_000, 0),),
    )


@pytest.mark.parametrize(
    ("original", "edited"),
    [
        (GuardLevel(2, True), GuardLevel(7, False)),
        (GuardEdge("rising", 3), GuardEdge("rising", 8)),
        (GuardTimer(125), GuardTimer(345)),
    ],
)
def test_converting_simple_guard_to_group_preserves_current_edit(qtbot, original, edited):
    editor = SFCEditor(_chart(original))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector

    if isinstance(edited, GuardLevel):
        inspector.channel.setValue(edited.channel)
        inspector.expected.setCurrentIndex(inspector.expected.findData(edited.expected))
    elif isinstance(edited, GuardEdge):
        inspector.channel.setValue(edited.channel)
    else:
        inspector.timer_duration.setValue(edited.duration_ms)

    group_index = inspector.guard_kind.findData("group")
    assert "AND/OR" in inspector.guard_kind.itemText(group_index)
    inspector.guard_kind.setCurrentIndex(group_index)

    assert inspector._group_terms == [edited]
    assert inspector.conditions.count() == 1
    assert inspector.conditions.item(0).text().endswith(
        "DI7 OFF" if isinstance(edited, GuardLevel)
        else "DI8 Rising edge" if isinstance(edited, GuardEdge)
        else "Timer 345 ms"
    )


@pytest.mark.parametrize("operator", ["and", "or"])
def test_apply_and_save_keep_group_operator_and_conditions(qtbot, monkeypatch, tmp_path, operator):
    workbench = SFCWorkbench()
    qtbot.addWidget(workbench)
    workbench.editor.set_chart(_chart(GuardLevel(4, False)))
    workbench.editor._select("transition", "advance")
    inspector = workbench.editor.inspector
    inspector.guard_kind.setCurrentIndex(inspector.guard_kind.findData("group"))

    class AcceptedTimerDialog:
        def __init__(self, _guard=None, parent=None):
            self.guard = GuardTimer(275)

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("scara_studio.ui.sfc_inspector.GuardConditionDialog", AcceptedTimerDialog)
    inspector.add_condition.click()
    inspector.group_op.setCurrentIndex(inspector.group_op.findData(operator))
    assert inspector.conditions.count() == 2

    destination = tmp_path / f"{operator}.sfc.json"
    assert workbench.save_project(destination)

    saved = loads_chart(destination.read_bytes())
    assert saved.transitions[0].guard == GuardGroup(
        operator,
        (GuardLevel(4, False), GuardTimer(275)),
    )
    assert not inspector.dirty


def test_group_with_fewer_than_two_conditions_stays_unapplied(qtbot, monkeypatch):
    editor = SFCEditor(_chart(GuardLevel(5, True)))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector
    inspector.guard_kind.setCurrentIndex(inspector.guard_kind.findData("group"))
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[2]))

    inspector.apply_button.click()

    assert len(inspector._group_terms) == 1
    assert messages and "at least two conditions" in messages[0]
    assert inspector.dirty
    assert editor._chart.transitions[0].guard == GuardLevel(5, True)


def test_switching_away_from_group_and_back_keeps_or_operator(qtbot):
    guard = GuardGroup("or", (GuardLevel(6, True), GuardTimer(450)))
    editor = SFCEditor(_chart(guard))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector

    inspector.guard_kind.setCurrentIndex(inspector.guard_kind.findData("timer"))
    inspector.guard_kind.setCurrentIndex(inspector.guard_kind.findData("group"))

    assert inspector.group_op.currentData() == "or"
    assert inspector._group_terms == list(guard.terms)


def test_add_group_creates_parenthesized_and_inside_or(qtbot, monkeypatch, tmp_path):
    workbench = SFCWorkbench()
    qtbot.addWidget(workbench)
    workbench.editor.set_chart(_chart(GuardGroup("or", (GuardLevel(3, True), GuardLevel(4, False)))))
    editor = workbench.editor
    editor._select("transition", "advance")
    inspector = editor.inspector
    atomic_terms = iter((GuardLevel(1, True), GuardLevel(2, False)))

    class AcceptedAtomicDialog:
        def __init__(self, _guard=None, parent=None):
            self.guard = next(atomic_terms)

        def exec(self):
            return QDialog.DialogCode.Accepted

    def accept_nested_group(dialog):
        dialog.add_condition.click()
        dialog.add_condition.click()
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("scara_studio.ui.sfc_inspector.GuardConditionDialog", AcceptedAtomicDialog)
    monkeypatch.setattr(GuardGroupDialog, "exec", accept_nested_group)

    inspector.add_group.click()

    assert inspector._group_terms[-1] == GuardGroup(
        "and", (GuardLevel(1, True), GuardLevel(2, False))
    )
    nested_row = inspector.conditions.item(inspector.conditions.count() - 1)
    assert "AND" in nested_row.text()
    assert nested_row.text().startswith("3. (")
    assert nested_row.toolTip() == "(DI1 ON AND DI2 OFF)"

    destination = tmp_path / "nested.sfc.json"
    assert workbench.save_project(destination)
    assert loads_chart(destination.read_bytes()).transitions[0].guard == GuardGroup(
        "or",
        (
            GuardLevel(3, True),
            GuardLevel(4, False),
            GuardGroup("and", (GuardLevel(1, True), GuardLevel(2, False))),
        ),
    )


def test_edit_nested_or_inside_and_keeps_parenthesized_operator(qtbot, monkeypatch):
    nested = GuardGroup("or", (GuardLevel(1, True), GuardLevel(2, False)))
    editor = SFCEditor(_chart(GuardGroup("and", (GuardLevel(3, True), nested))))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    dialog = GuardGroupDialog(editor.inspector._original_guard, depth=0)
    dialog.conditions.setCurrentRow(1)

    class AcceptedEditedAtomicDialog:
        def __init__(self, _guard=None, parent=None):
            self.guard = GuardEdge("falling", 9)

        def exec(self):
            return QDialog.DialogCode.Accepted

    def edit_nested_group(child):
        child.conditions.setCurrentRow(0)
        child.edit_condition.click()
        child.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("scara_studio.ui.sfc_inspector.GuardConditionDialog", AcceptedEditedAtomicDialog)
    monkeypatch.setattr(GuardGroupDialog, "exec", edit_nested_group)

    dialog.edit_condition.click()

    assert dialog._group_terms[1] == GuardGroup(
        "or", (GuardEdge("falling", 9), GuardLevel(2, False))
    )
    row = dialog.conditions.item(1)
    assert row.toolTip() == "(DI9 Falling edge OR DI2 OFF)"


def test_cancel_nested_group_edit_preserves_original_guard(qtbot, monkeypatch):
    nested = GuardGroup("and", (GuardLevel(1, True), GuardLevel(2, True)))
    editor = SFCEditor(_chart(GuardGroup("or", (nested, GuardLevel(3, True)))))
    qtbot.addWidget(editor)
    editor._select("transition", "advance")
    inspector = editor.inspector
    before = tuple(inspector._group_terms)

    monkeypatch.setattr(
        "scara_studio.ui.sfc_inspector.GuardGroupDialog.exec",
        lambda _dialog: QDialog.DialogCode.Rejected,
    )
    inspector.conditions.setCurrentRow(0)
    inspector.edit_condition.click()

    assert inspector._group_terms == list(before)


def test_new_nested_group_stays_empty_until_user_adds_conditions(qtbot):
    dialog = GuardGroupDialog(depth=1)
    qtbot.addWidget(dialog)

    assert dialog._group_terms == []
    assert not dialog.save_button.isEnabled()
    assert dialog.add_condition.isEnabled()


def test_nested_group_controls_respect_contract_depth_and_node_limits(qtbot):
    depth_limited = GuardGroupDialog(depth=14)
    exact_node_boundary = GuardGroupDialog(depth=0, nodes_before=253)
    over_node_limit = GuardGroupDialog(depth=0, nodes_before=254)
    for dialog in (depth_limited, exact_node_boundary, over_node_limit):
        qtbot.addWidget(dialog)

    assert depth_limited.add_condition.isEnabled()
    assert not depth_limited.add_group.isEnabled()
    assert exact_node_boundary.add_condition.isEnabled()
    assert not exact_node_boundary.add_group.isEnabled()
    assert not over_node_limit.add_condition.isEnabled()
    assert not over_node_limit.add_group.isEnabled()
