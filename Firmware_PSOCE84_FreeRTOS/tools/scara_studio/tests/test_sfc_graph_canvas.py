from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QGraphicsView

from scara_studio.sfc.contract import (
    GuardGroup,
    GuardLevel,
    GuardTimer,
    SFCChart,
    Step,
    Transition,
    validate_chart,
)
from scara_studio.ui.sfc_editor import SFCEditor


def _branch_loop_chart() -> SFCChart:
    steps = (
        Step("start", "Start", (), 600_000),
        Step("left", "Left branch", (), 600_000),
        Step("right", "Right branch", (), 600_000),
    )
    transitions = (
        Transition("to_left", "start", "left", GuardLevel(1, True), 0, 10_000, 0),
        Transition("to_right", "start", "right", GuardLevel(2, True), 0, 10_000, 1),
        Transition("loop_back", "left", "start", GuardTimer(100), 0, 10_000, 0),
    )
    return SFCChart(
        schema_version=2,
        program_kind="sfc",
        chart_id="branchLoopChart",
        name="Branch and loop",
        revision=1,
        execution_owner="studio_hosted",
        initial_step_id="start",
        points=(),
        tools=(),
        steps=steps,
        transitions=transitions,
    )


def _nested_guard(seed: int, depth: int = 5):
    if depth == 0:
        return GuardLevel(seed % 16 + 1, bool(seed % 2))
    return GuardGroup(
        "and",
        (
            _nested_guard(seed + 1, depth - 1),
            _nested_guard(seed + 2, depth - 1),
        ),
    )


def _parallel_return_chart() -> SFCChart:
    chart = SFCChart(
        schema_version=2,
        program_kind="sfc",
        chart_id="parallelReturnChart",
        name="Parallel return conditions",
        revision=1,
        execution_owner="studio_hosted",
        initial_step_id="a",
        points=(),
        tools=(),
        steps=(Step("a", "Receive", (), 600_000), Step("b", "Return", (), 600_000)),
        transitions=(
            Transition("return_1", "b", "a", _nested_guard(1), 0, 10_000, 0),
            Transition("return_2", "b", "a", _nested_guard(4), 0, 10_000, 1),
        ),
    )
    validate_chart(chart)
    return chart


def test_graph_canvas_is_primary_and_transition_click_opens_inspector(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)
    editor.resize(1100, 760)
    editor.show()
    qtbot.waitUntil(lambda: editor.chart_scroll.viewport().width() >= 600)

    assert isinstance(editor.chart_scroll, QGraphicsView)
    transition = editor._transition_cards["to_left"]
    click_point = editor.chart_scroll.mapFromScene(transition.label_rect.center())
    with qtbot.waitSignal(editor.inspector_requested, timeout=1000):
        QTest.mouseClick(
            editor.chart_scroll.viewport(),
            Qt.MouseButton.LeftButton,
            pos=click_point,
        )

    assert editor._selection == ("transition", "to_left")
    assert editor.inspector.title.text() == "Transition properties"
    assert editor.inspector.identity.text().startswith("Start → Left branch")


def test_graph_selection_preserves_invalid_form_and_commits_valid_edits_to_undo(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)
    editor.resize(1100, 760)
    editor.show()

    name_field = editor.inspector.step_name
    name_field.setFocus()
    QTest.keyClick(name_field, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClick(name_field, Qt.Key.Key_Backspace)
    assert editor.inspector.dirty

    left_step = editor._step_cards["left"]
    click_point = editor.chart_scroll.mapFromScene(
        left_step.mapToScene(QPointF(left_step.STEP_WIDTH / 2.0, left_step.HEIGHT / 2.0))
    )
    QTest.mouseClick(editor.chart_scroll.viewport(), Qt.MouseButton.LeftButton, pos=click_point)
    assert editor._selection == ("step", "start")
    assert editor.inspector.dirty
    assert editor.inspector.step_name.text() == ""

    QTest.keyClicks(name_field, "Start edited")
    with qtbot.waitSignal(editor.inspector_requested, timeout=1000):
        QTest.mouseClick(editor.chart_scroll.viewport(), Qt.MouseButton.LeftButton, pos=click_point)

    assert editor._selection == ("step", "left")
    assert next(step for step in editor.chart().steps if step.id == "start").name == "Start edited"
    assert editor.undo_stack.canUndo()
    editor.undo_stack.undo()
    assert next(step for step in editor.chart().steps if step.id == "start").name == "Start"


def test_branch_and_loop_connectors_preserve_model_direction_and_have_no_arrows(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)

    assert set(editor._transition_cards) == {"to_left", "to_right", "loop_back"}
    assert (editor._transition_cards["to_left"].from_step_id,
            editor._transition_cards["to_left"].to_step_id) == ("start", "left")
    assert (editor._transition_cards["loop_back"].from_step_id,
            editor._transition_cards["loop_back"].to_step_id) == ("left", "start")
    assert all(not edge.has_arrowhead for edge in editor._transition_cards.values())
    for edge in editor._transition_cards.values():
        source = editor._step_cards[edge.from_step_id]
        target = editor._step_cards[edge.to_step_id]
        expected_source = source.mapToScene(QPointF(source.STEP_WIDTH / 2.0, source.HEIGHT))
        expected_target = target.mapToScene(QPointF(target.STEP_WIDTH / 2.0, 0.0))
        assert edge.route[0] == expected_source
        assert edge.route[-1] == expected_target


def test_duplicate_return_transitions_cross_vertical_tracks_and_labels_do_not_overlap(qtbot):
    editor = SFCEditor(_parallel_return_chart())
    qtbot.addWidget(editor)
    edges = tuple(editor._transition_cards.values())
    assert len(edges) == 2
    assert all(len(edge.guard_text) > 208 for edge in edges)
    assert not edges[0].label_rect.intersects(edges[1].label_rect)

    for edge in edges:
        assert any(
            start.x() == end.x() == edge.bar_center.x()
            and min(start.y(), end.y()) < edge.bar_center.y() < max(start.y(), end.y())
            for start, end in zip(edge.route, edge.route[1:])
        )


def test_initial_step_is_double_bordered_and_runtime_highlight_tracks_one_step(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)

    initial = editor._step_cards["start"]
    assert initial.is_initial
    assert len(initial.initial_border_rects) == 2
    assert initial.action_box_rect.x() > initial.step_rect.right()
    assert editor.graph_semantics_notice.text().find("one active Step") >= 0

    editor.set_runtime_status(SimpleNamespace(state="running", active_step_id="right"))
    assert editor._step_cards["right"].is_active
    assert editor._step_cards["right"].active_marker_text == "ACTIVE"
    assert not editor._step_cards["left"].is_active

    editor.set_runtime_status(SimpleNamespace(state="completed", active_step_id="right"))
    assert not any(item.is_active for item in editor._step_cards.values())


def test_inspector_transfer_returns_the_existing_widget(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)

    inspector = editor.inspector
    assert editor.take_inspector_widget() is inspector
    assert editor.take_inspector_widget() is inspector
    assert inspector.parentWidget() is None


def test_embedded_mode_moves_history_controls_and_collapses_title_row(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)

    assert not editor.heading_widget.isHidden()
    assert editor.heading_layout.indexOf(editor.undo_button) >= 0
    assert editor.toolbar_layout.indexOf(editor.undo_button) < 0

    editor.set_embedded(True)
    assert editor.heading_widget.isHidden()
    assert editor.chart_title.isHidden()
    assert editor.owner_label.isHidden()
    assert editor.toolbar_layout.indexOf(editor.undo_button) >= 0
    assert editor.toolbar_layout.indexOf(editor.redo_button) >= 0
    assert editor.toolbar_layout.indexOf(editor.undo_button) < editor.toolbar_layout.indexOf(editor.redo_button)

    editor.set_embedded(False)
    assert not editor.heading_widget.isHidden()
    assert not editor.chart_title.isHidden()
    assert not editor.owner_label.isHidden()
    assert editor.heading_layout.indexOf(editor.undo_button) >= 0
    assert editor.toolbar_layout.indexOf(editor.undo_button) < 0

    with pytest.raises(TypeError, match="explicit boolean"):
        editor.set_embedded(1)


def test_zoom_is_bounded_and_fit_resets_to_chart_extent(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)
    editor.resize(1000, 720)
    editor.show()

    for _ in range(20):
        editor.graph_view.zoom_in()
    assert editor.graph_view.zoom_factor == editor.graph_view.MAX_ZOOM

    for _ in range(40):
        editor.graph_view.zoom_out()
    assert editor.graph_view.zoom_factor == editor.graph_view.MIN_ZOOM

    editor.fit_button.click()
    assert editor.graph_view.zoom_factor == 1.0
    assert editor.graph_view.transform().m11() == editor.graph_view.fit_scale


def test_large_window_gives_graph_view_the_available_width(qtbot):
    editor = SFCEditor(_branch_loop_chart())
    qtbot.addWidget(editor)
    editor.take_inspector_widget()
    editor.resize(1600, 900)
    editor.show()
    qtbot.waitUntil(lambda: editor.chart_scroll.viewport().width() > 1200)

    assert editor.chart_scroll.viewport().width() > 1200
    assert editor.chart_canvas.items()

