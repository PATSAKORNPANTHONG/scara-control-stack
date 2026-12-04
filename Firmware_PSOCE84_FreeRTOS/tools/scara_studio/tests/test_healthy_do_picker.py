from __future__ import annotations

import json
from pathlib import Path

import pytest

from scara_studio.domain import DIRECT_PSOC_DISABLED_DO_CHANNELS
from scara_studio.ui.sequence_editor import PropertyInspector, SequenceEditor


EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _document(channels=(9,)):
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    document["blocks"] = [
        {
            "id": "do-group-1",
            "type": "set_do_group",
            "channels": list(channels),
            "value": True,
            "timeout_ms": 2000,
        }
    ]
    return document


def test_inspector_accepts_custom_damage_status_and_only_exposes_healthy_channels(qtbot):
    damaged = frozenset((2, 4, 9))
    inspector = PropertyInspector(language="en", damaged_do_channels=damaged)
    qtbot.addWidget(inspector)
    inspector.set_node(_document()["blocks"][0], _document(), "en")

    dialog = inspector._dialog
    assert dialog is not None
    assert set(dialog.channel_checks) == set(range(1, 17)) - damaged
    assert dialog.damage_note.text().endswith("Selected in this block: DO9")
    assert dialog._selected_damaged_channels == {9}
    assert dialog.remove_damaged_button.isVisibleTo(inspector)


def test_editor_health_refresh_preserves_draft_without_applying_or_adding_undo(qtbot):
    editor = SequenceEditor(_document())
    qtbot.addWidget(editor)
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))

    inspector = editor.inspector
    dialog = inspector._dialog
    assert dialog is not None
    dialog.channel_checks[10].setChecked(True)
    assert inspector.dirty

    applied = []
    inspector.apply_requested.connect(applied.append)
    original_channels = list(editor.document["blocks"][0]["channels"])
    undo_count = editor.undo_stack.count()

    editor.set_damaged_do_channels(
        frozenset(DIRECT_PSOC_DISABLED_DO_CHANNELS | {10})
    )

    dialog = inspector._dialog
    assert dialog is not None
    assert 10 not in dialog.channel_checks
    assert dialog._selected_damaged_channels == {10}
    assert "Selected in this block: DO10" in dialog.damage_note.text()
    assert not dialog.remove_damaged_button.isHidden()
    assert inspector.dirty and inspector.apply_button.isEnabled()
    assert editor.document["blocks"][0]["channels"] == original_channels
    assert applied == []
    assert editor.undo_stack.count() == undo_count

    editor.set_damaged_do_channels(DIRECT_PSOC_DISABLED_DO_CHANNELS)
    assert inspector._dialog.channel_checks[10].isChecked()
    assert applied == []
    assert editor.undo_stack.count() == undo_count


@pytest.mark.parametrize("language", ("en", "th"))
def test_new_direct_do_block_uses_custom_health_and_blocks_when_all_are_damaged(
    qtbot, language
):
    document = _document()
    editor = SequenceEditor(document, language=language)
    qtbot.addWidget(editor)

    editor.set_damaged_do_channels(frozenset((9,)))
    node = editor._new_node("set_do_on")
    assert node is not None
    assert node["channels"] == [1]

    editor.set_damaged_do_channels(frozenset(range(1, 17)))
    editor._insert_type("set_do_on", None, 0)

    assert editor.document["blocks"] == document["blocks"]
    assert not editor.validation.isHidden()
    blocker = (
        "No normal DO channels are available"
        if language == "en"
        else "ไม่มีช่อง DO ปกติให้เลือก"
    )
    assert blocker in editor.validation.text()


def test_refreshed_healthy_checkboxes_still_mark_the_inspector_dirty(qtbot):
    document = _document()
    inspector = PropertyInspector(language="en")
    qtbot.addWidget(inspector)
    inspector.set_node(document["blocks"][0], document, "en")

    inspector.set_damaged_do_channels(frozenset((1, 2, 3)))
    inspector._dialog.channel_checks[10].setChecked(True)

    assert inspector.dirty


def test_clear_damaged_button_marks_dirty_once_after_repeated_health_refresh(qtbot):
    document = _document()
    inspector = PropertyInspector(language="en")
    qtbot.addWidget(inspector)
    inspector.set_node(document["blocks"][0], document, "en")

    for damaged in ({9}, {9, 10}, {9}):
        inspector.set_damaged_do_channels(frozenset(damaged))

    dirty_calls = []
    mark_dirty = inspector._set_dirty
    inspector._set_dirty = lambda dirty: (dirty_calls.append(bool(dirty)), mark_dirty(dirty))
    inspector._dialog.remove_damaged_button.click()

    assert dirty_calls == [True]
    assert inspector.dirty


def test_validation_stays_blocked_until_damaged_selection_is_applied(qtbot):
    editor = SequenceEditor(_document(channels=(9, 12)))
    qtbot.addWidget(editor)
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))
    editor.set_damaged_do_channels(frozenset((9, 10)))

    assert "Block do-group-1: DO9 is disabled" in editor.validation.toolTip()
    editor.inspector._dialog.remove_damaged_button.click()
    assert editor.inspector.dirty
    assert editor.document["blocks"][0]["channels"] == [9, 12]
    assert "Block do-group-1: DO9 is disabled" in editor.validation.toolTip()

    editor.inspector.apply_button.click()
    assert editor.document["blocks"][0]["channels"] == [12]
    assert "DO9 is disabled" not in editor.validation.toolTip()
    assert editor.undo_stack.canUndo()

    editor.undo_stack.undo()
    assert editor.document["blocks"][0]["channels"] == [9, 12]
    assert "Block do-group-1: DO9 is disabled" in editor.validation.toolTip()


def test_editor_validation_uses_custom_damaged_channels(qtbot):
    editor = SequenceEditor(_document(channels=(9,)))
    qtbot.addWidget(editor)
    editor.tree.setCurrentItem(editor.tree.topLevelItem(0))

    editor.set_damaged_do_channels(frozenset((9, 10)))

    assert "Block do-group-1: DO9 is disabled" in editor.validation.toolTip()
    assert set(editor.inspector._dialog.channel_checks) == set(range(1, 17)) - {9, 10}

