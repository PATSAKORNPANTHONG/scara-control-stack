from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QAbstractItemView, QMenu

from scara_studio.ui.industrial_theme import COLORS, build_stylesheet
from scara_studio.ui.sequence_editor import MIME_BLOCK_TYPE, SequenceEditor
from scara_studio.ui.execution_status_panel import ExecutionStatusPanel


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _document() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _direct_document() -> dict:
    document = _document()
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    for index, point in enumerate(document["points"]):
        point["encoder_counts"] = [100 + index, -200 - index, 300 + index]
    return document


def _palette(editor: SequenceEditor) -> list[tuple[str, str]]:
    return [
        (
            str(editor.palette.item(index).data(Qt.ItemDataRole.UserRole)),
            editor.palette.item(index).text(),
        )
        for index in range(editor.palette.count())
    ]


def test_codesys_palette_uses_simple_names_for_shared_commands_and_preserves_legacy_blocks(qtbot):
    document = _document()
    original_blocks = deepcopy(document["blocks"])
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    assert _palette(editor) == [
        ("set_do_on", "Set DO On"),
        ("set_do_off", "Set DO Off"),
        ("move_xy_counts", "Move XY"),
        ("move_z_counts", "Move Z"),
        ("move_xyz_counts", "Move XYZ"),
        ("wait_time", "Delay"),
        ("repeat", "For Loop"),
        ("sequence_loop", "Sequence Loop"),
    ]
    assert editor.sequence_loop_spin.minimum() == 1
    assert editor.sequence_loop_spin.maximum() == 1000
    assert editor.document["blocks"] == original_blocks

    for index in range(editor.palette.count() - 1):
        editor._palette_item_activated(editor.palette.item(index))

    inserted = editor.document["blocks"][-6:]
    assert [node["type"] for node in inserted] == [
        "set_do",
        "set_do",
        "move_point",
        "move_z",
        "wait_time",
        "repeat",
    ]
    assert [node["value"] for node in inserted[:2]] == [True, False]
    assert inserted[2]["axes"] == "xy"
    move_point = next(
        point for point in editor.document["points"]
        if point["id"] == inserted[2]["point_id"]
    )
    assert "pose_mm" in move_point
    assert "counts" not in editor._summary(inserted[2]).lower()
    assert "mm" in editor._summary(inserted[2]).lower()
    assert inserted[3]["type"] == "move_z"
    assert "mm" in editor._summary(inserted[3]).lower()
    assert "counts" not in editor._summary(inserted[3]).lower()
    assert "Delay" in editor._summary(inserted[4])
    assert "For Loop" in editor._summary(inserted[5])
    editor.sequence_loop_spin.setValue(3)
    assert editor.document["sequence_loop_count"] == 3
    assert "Vacuum" not in [text for _kind, text in _palette(editor)]
    assert "Set Analog Output" not in [text for _kind, text in _palette(editor)]
    shared_theme = build_stylesheet("Segoe UI")
    assert f"selection-background-color: {COLORS['selection']};" in shared_theme
    assert "alternate-background-color: #F6F8FA;" in shared_theme
    assert editor.palette.styleSheet() == ""

    direct = SequenceEditor(_direct_document())
    qtbot.addWidget(direct)
    assert _palette(direct) == _palette(editor)
    direct_move = direct._new_node("move_xy_counts")
    direct_z = direct._new_node("move_z_counts")
    assert direct_move["type"] == "move_xy_counts"
    assert "Move XY" in direct._summary(direct_move)
    assert "counts" in direct._summary(direct_move).lower()
    assert "mm" not in direct._summary(direct_move).lower()
    assert direct_z["type"] == "move_z_counts"
    assert "Move Z" in direct._summary(direct_z)
    assert "counts" in direct._summary(direct_z).lower()
    assert "mm" not in direct._summary(direct_z).lower()

    counts_only = _document()
    point = counts_only["points"][0]
    point.pop("pose_mm")
    point["encoder_counts"] = [10, 20, 30]
    counts_only["points"] = [point]
    no_cartesian_point = SequenceEditor(counts_only)
    qtbot.addWidget(no_cartesian_point)
    assert no_cartesian_point._new_node("move_xy_counts") is None
    assert "pose" not in no_cartesian_point.document["points"][0]


def test_direct_active_block_stays_readable_and_physical_opt_in_is_hidden(qtbot):
    document = _direct_document()
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    node_id = document["blocks"][0]["id"]

    assert editor.direct_physical_checkbox.isHidden()
    assert editor.sequence_loop_spin.minimum() == 0
    assert editor.sequence_loop_spin.maximum() == 1000
    editor.direct_physical_checkbox.setChecked(True)
    assert editor.document["simulation_only"] is True

    editor.set_direct_active_node(node_id, occurrence=2)
    active = editor._items_by_id[node_id]
    assert "DIRECT" in active.text(0)
    assert "PLC" not in active.text(0)
    assert active.background(0).color().name() == COLORS["running"].lower()
    assert active.foreground(0).color().name() == COLORS["text"].lower()
    assert "occurrence 2" in active.text(0)

    editor.set_direct_active_node(node_id, completed=True)
    assert "DIRECT DONE" in active.text(0)
    editor.set_direct_active_node(None)
    assert "DIRECT" not in active.text(0)


def test_execution_lock_keeps_sequence_readable_and_blocks_mutation_routes(qtbot):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    editor._insert_type("wait_time", None, len(editor.document["blocks"]))
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))
    before = deepcopy(editor.document)
    selected_id = editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole)
    editor.set_direct_active_node(selected_id, occurrence=1)

    editor.set_execution_locked(True)

    assert editor.isEnabled()
    assert editor.tree.isEnabled()
    assert editor.tree.dragDropMode() == QAbstractItemView.DragDropMode.NoDragDrop
    assert not editor.tree.dragEnabled()
    assert not editor.tree.acceptDrops()
    assert editor.tree.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
    assert editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == selected_id
    assert "DIRECT" in editor.tree.currentItem().text(0)
    assert editor.tree.currentItem().background(0).color().name() == COLORS["running"].lower()
    assert not editor.palette.isEnabled()
    assert not editor.point_palette.isEnabled()
    assert not editor.mode_combo.isEnabled()
    assert not editor.sequence_loop_spin.isEnabled()
    assert all(not button.isEnabled() for button in editor._command_buttons)
    assert not editor.points_button.isEnabled()
    assert not editor.do_names_button.isEnabled()
    assert not editor.new_direct_button.isEnabled()

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("direct_psoc"))
    editor.sequence_loop_spin.setValue(7)
    editor._palette_item_activated(editor.palette.item(0))
    editor._insert_type("wait_time", None, 0)
    editor._insert_point(editor.document["points"][0]["id"], None, 0)
    mime = QMimeData()
    mime.setData(MIME_BLOCK_TYPE, b"wait_time")
    drop = QDropEvent(
        QPointF(1, 1),
        Qt.DropAction.CopyAction,
        mime,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    drop.ignore()
    editor.tree.dropEvent(drop)
    assert not drop.isAccepted()
    editor._duplicate_selected()
    editor._delete_selected()
    editor.undo_stack.undo()
    editor.redo_button.click()

    assert editor.document == before
    assert editor.execution_mode == "codesys"
    assert editor.sequence_loop_spin.value() == before.get("sequence_loop_count", 1)

    repeat_id = next(
        node["id"] for node in editor.document["blocks"]
        if node["type"] == "repeat"
    )
    editor.tree.setCurrentItem(editor._items_by_id[repeat_id])
    assert not editor.add_nested.isEnabled()

    editor.set_execution_locked(False)
    assert editor.palette.isEnabled()
    assert editor.mode_combo.isEnabled()
    assert editor.tree.isEnabled()
    assert editor.tree.dragEnabled()
    assert editor.tree.acceptDrops()
    assert editor.add_nested.isEnabled()


def test_running_layout_hides_command_bar_and_keeps_active_row_fully_visible(qtbot):
    document = _direct_document()
    document["blocks"] = [
        {"id": f"wait-{index}", "type": "wait_time", "duration_ms": 100}
        for index in range(8)
    ]
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    editor.resize(900, 380)
    editor.show()
    qtbot.wait(30)

    active_id = "wait-3"
    editor.set_direct_active_node(active_id, occurrence=1)
    editor.set_execution_locked(True)
    qtbot.wait(30)

    assert editor._command_container.isHidden()
    viewport = editor.tree.viewport().rect()
    visible_rows = [
        item
        for item in editor._items_by_id.values()
        if editor.tree.visualItemRect(item).intersects(viewport)
    ]
    active = editor._items_by_id[active_id]
    active_rect = editor.tree.visualItemRect(active)
    assert len(visible_rows) >= 4
    assert active_rect.isValid()
    assert viewport.contains(active_rect)
    assert "DIRECT" in active.text(0)
    assert active.background(0).color().name() == COLORS["running"].lower()

    editor.set_execution_locked(False)
    assert not editor._command_container.isHidden()


def test_sequence_tree_renders_four_columns_with_shared_row_metrics(qtbot):
    editor = SequenceEditor(_direct_document())
    qtbot.addWidget(editor)

    assert editor.tree.columnCount() == 4
    headers = [editor.tree.headerItem().text(column) for column in range(4)]
    assert all(headers)
    assert "QTreeView::item" in editor.tree.styleSheet()
    assert "min-height: 28px" in editor.tree.styleSheet()

    node_id = editor.document["blocks"][0]["id"]
    editor.set_direct_active_node(node_id, occurrence=1)
    active = editor._items_by_id[node_id]
    assert all(active.text(column) for column in range(1, 4))
    assert active.text(3)
    assert all(
        active.background(column).color().name() == COLORS["running"].lower()
        for column in range(4)
    )


def test_inspector_apply_revert_and_undo_preserve_staged_values(qtbot):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    node_id = "lower_to_pick"
    editor.tree.setCurrentItem(editor._items_by_id[node_id])
    original = float(editor.inspector._dialog.fields["z_mm"].value())

    editor.inspector._dialog.fields["z_mm"].setValue(original + 1.0)
    editor.inspector.apply_button.click()
    assert float(editor._by_id[node_id]["z_mm"]) == original + 1.0
    assert not editor.inspector.dirty
    assert editor.undo_stack.canUndo()

    editor.undo_stack.undo()
    assert float(editor._by_id[node_id]["z_mm"]) == original
    staged_z = editor.inspector._dialog.fields["z_mm"]
    staged_z.setValue(original + 2.0)
    assert editor.inspector.dirty
    editor.inspector.revert_button.click()
    assert not editor.inspector.dirty
    assert editor.inspector._dialog.fields["z_mm"] is staged_z
    assert float(staged_z.value()) == original


def test_dirty_inspector_selection_can_keep_then_discard(qtbot, monkeypatch):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    first_id = "lower_to_pick"
    second_id = "lift_after_pick"
    editor.tree.setCurrentItem(editor._items_by_id[first_id])
    original = float(editor._by_id[first_id]["z_mm"])
    editor.inspector._dialog.fields["z_mm"].setValue(original + 1.0)
    assert editor.inspector.dirty

    monkeypatch.setattr(editor, "_confirm_dirty_selection_change", lambda: "keep")
    editor.tree.setCurrentItem(editor._items_by_id[second_id])
    assert editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == first_id
    assert editor.inspector.dirty

    monkeypatch.setattr(editor, "_confirm_dirty_selection_change", lambda: "discard")
    editor.tree.setCurrentItem(editor._items_by_id[second_id])
    assert editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == second_id
    assert not editor.inspector.dirty
    assert float(editor._by_id[first_id]["z_mm"]) == original


def test_execution_lock_keeps_a_dirty_inspector_selection(qtbot):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    first_id = "lower_to_pick"
    second_id = "lift_after_pick"
    editor.tree.setCurrentItem(editor._items_by_id[first_id])
    original = float(editor._by_id[first_id]["z_mm"])
    staged = editor.inspector._dialog.fields["z_mm"]
    staged.setValue(original + 1.0)
    editor.set_execution_locked(True)

    editor.tree.setCurrentItem(editor._items_by_id[second_id])

    assert editor.tree.currentItem().data(0, Qt.ItemDataRole.UserRole) == first_id
    assert editor.inspector.dirty
    assert staged.value() == original + 1.0


def test_locked_sequence_ignores_context_menu_requests(qtbot, monkeypatch):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    editor.set_execution_locked(True)
    menu_calls: list[object] = []
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_args, **_kwargs: menu_calls.append(menu))

    editor._show_tree_context_menu(QPoint(1, 1))

    assert editor.tree.contextMenuPolicy() == Qt.ContextMenuPolicy.NoContextMenu
    assert menu_calls == []


def test_execution_status_summary_is_compact_and_details_are_collapsible(qtbot):
    panel = ExecutionStatusPanel()
    qtbot.addWidget(panel)
    panel.set_status({
        "mode": "simulation",
        "state": "running",
        "current_block_id": "move-4",
        "current_occurrence": 2,
        "completed_blocks": 2,
        "total_blocks": 5,
        "message": "Executing block",
    })

    assert panel.message_label.isHidden()
    assert panel.details_button.isCheckable()
    assert panel.stop_button.property("uiRole") == "stop"
    assert panel.stop_button.styleSheet() == ""
    panel.details_button.click()
    assert not panel.message_label.isHidden()
    assert panel.message_label.text() == "Executing block"
    panel.details_button.click()
    assert panel.message_label.isHidden()


def test_validation_is_concise_without_hiding_real_direct_mode_blockers(qtbot):
    valid_document = _direct_document()
    valid_document["blocks"] = [
        {"id": "simple-wait", "type": "wait_time", "duration_ms": 250}
    ]
    valid_document["tools"] = []
    valid = SequenceEditor(valid_document)
    qtbot.addWidget(valid)

    assert "simulation-only" not in valid.validation.text().lower()
    assert "valid" in valid.validation.text().lower()

    document = _direct_document()
    document["blocks"] = [
        node for node in document["blocks"] if node["type"] != "repeat"
    ]
    document["blocks"].append({
        "id": "unsupported-move",
        "type": "move_point",
        "point_id": document["points"][0]["id"],
        "axes": "xy",
        "speed_rpm": 60,
        "acceleration": 100,
        "elbow": "auto",
        "timeout_ms": 60000,
    })
    document["blocks"].append({
        "id": "unsupported-ao",
        "type": "set_ao",
        "channel": 1,
        "value": 0,
        "timeout_ms": 2000,
    })
    invalid = SequenceEditor(document)
    qtbot.addWidget(invalid)

    assert "more" in invalid.validation.text()
    assert "Direct PSoC cannot execute move_point" in invalid.validation.toolTip()
    assert "Direct PSoC does not support set_ao" in invalid.validation.toolTip()
