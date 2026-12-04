from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from scara_studio.ui.sequence_editor import (
    MIME_BLOCK_TYPE,
    MIME_POINT_ID,
    SequenceEditor,
)

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


def _example_document() -> dict:
    return json.loads(EXAMPLE.read_text(encoding="utf-8"))


def _send_external_drop(editor: SequenceEditor, qtbot, mime: QMimeData) -> QDropEvent:
    # A deliberately tall test viewport keeps the drop target in its blank
    # append area even after the editor gained the execution-mode toolbar.
    editor.resize(900, 600)
    editor.show()
    qtbot.wait(20)

    viewport = editor.tree.viewport()
    position = QPoint(viewport.width() - 4, viewport.height() - 4)
    assert viewport.rect().contains(position)
    assert editor.tree.itemAt(position) is None

    actions = Qt.DropAction.CopyAction
    buttons = Qt.MouseButton.LeftButton
    modifiers = Qt.KeyboardModifier.NoModifier

    enter = QDragEnterEvent(position, actions, mime, buttons, modifiers)
    enter.ignore()
    assert QApplication.sendEvent(viewport, enter)
    assert enter.isAccepted()

    move = QDragMoveEvent(position, actions, mime, buttons, modifiers)
    move.ignore()
    assert QApplication.sendEvent(viewport, move)
    assert move.isAccepted()

    drop = QDropEvent(QPointF(position), actions, mime, buttons, modifiers)
    drop.ignore()
    assert QApplication.sendEvent(viewport, drop)
    assert drop.isAccepted()
    return drop


def test_external_block_mime_drop_inserts_through_qt_events(qtbot):
    document = _example_document()
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    initial_revision = editor.document["revision"]
    initial_count = len(editor.document["blocks"])

    mime = QMimeData()
    mime.setData(MIME_BLOCK_TYPE, b"wait_time")
    _send_external_drop(editor, qtbot, mime)

    assert editor.document["blocks"][initial_count]["type"] == "wait_time"
    assert len(editor.document["blocks"]) == initial_count + 1
    assert editor.document["revision"] == initial_revision + 1


def test_external_point_mime_drop_inserts_move_point_through_qt_events(qtbot):
    document = _example_document()
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)
    point_id = editor.document["points"][0]["id"]
    initial_revision = editor.document["revision"]
    initial_count = len(editor.document["blocks"])

    mime = QMimeData()
    mime.setData(MIME_POINT_ID, point_id.encode("ascii"))
    _send_external_drop(editor, qtbot, mime)

    inserted = editor.document["blocks"][initial_count]
    assert inserted["type"] == "move_point"
    assert inserted["point_id"] == point_id
    assert len(editor.document["blocks"]) == initial_count + 1
    assert editor.document["revision"] == initial_revision + 1
