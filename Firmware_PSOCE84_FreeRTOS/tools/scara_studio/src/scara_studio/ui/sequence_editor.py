"""Sequence-first block editor with drag insertion, reordering, and properties."""

from __future__ import annotations

import uuid
from copy import deepcopy
from itertools import pairwise

from PySide6.QtCore import QEvent, QMimeData, QTextBoundaryFinder, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QDrag, QFont, QFontMetrics, QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractScrollArea,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QMenu,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QSizePolicy,
    QTabWidget,
    QToolButton,
    QHeaderView,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scara_studio.domain import (
    DEFAULT_MOTION_SPEED_RPM,
    DIRECT_PSOC_DISABLED_DO_CHANNELS,
    ProgramValidationError,
    execution_mode,
    uses_count_backend,
    validate_execution_mode,
    validate_project,
)
from scara_studio.hardware_status import (
    PHYSICAL_DO_CHANNELS,
    normalize_damaged_do_channels,
)
from scara_studio.ui.do_names import do_names_for_display, format_do_channel
from scara_studio.ui_text import block_type_label, translate
from scara_studio.ui.industrial_theme import COLORS, apply_role, configure_table, icon as industrial_icon

MIME_BLOCK_TYPE = "application/x-scara-studio-block-type"
MIME_POINT_ID = "application/x-scara-studio-point-id"
TYPE_LABELS = {
    "move_point": "Move to Point",
    "move_z": "Move Z",
    "vacuum": "Vacuum",
    "vacuum_cycle": "Vacuum Cycle",
    "set_do": "Set Digital Output",
    "set_ao": "Set Analog Output",
    "wait_time": "Wait",
    "wait_di": "Wait for Digital Input",
    "repeat": "Repeat Group",
}


def _format_do_channels(channels) -> str:
    values = sorted(channels)
    if not values:
        return ""
    ranges = []
    start = previous = values[0]
    for channel in values[1:]:
        if channel == previous + 1:
            previous = channel
            continue
        ranges.append(f"DO{start}–DO{previous}" if start != previous else f"DO{start}")
        start = previous = channel
    ranges.append(f"DO{start}–DO{previous}" if start != previous else f"DO{start}")
    return ", ".join(ranges)
DIRECT_PALETTE_TYPES = (
    "set_do_on",
    "set_do_off",
    "move_xy_counts",
    "move_z_counts",
    "move_xyz_counts",
    "wait_time",
    "repeat",
    "sequence_loop",
)
CODESYS_PALETTE_TYPES = tuple(kind for kind in DIRECT_PALETTE_TYPES if kind != "payload_tag")
DIRECT_PALETTE_LABELS = {
    "set_do_on": "palette.set_do_on",
    "set_do_off": "palette.set_do_off",
    "move_xy_counts": "palette.move_xy_counts",
    "move_z_counts": "palette.move_z_counts",
    "move_xyz_counts": "palette.move_xyz_counts",
    "wait_time": "palette.delay",
    "repeat": "palette.for_loop",
    "sequence_loop": "palette.sequence_loop",
}
_DO_HEALTH_TEXT = {
    "en": {
        "selected": "Selected in this block",
        "remove": "Remove disabled selections",
        "remove_tooltip": "Remove the selected damaged DO channels from this block",
        "no_healthy_channels": "No normal DO channels are available. Set at least one DO channel to Normal in Digital I/O.",
    },
    "th": {
        "selected": "เลือกในบล็อกนี้",
        "remove": "ลบเอาต์พุตที่เสียที่เลือก",
        "remove_tooltip": "นำช่อง DO ที่เสียที่เลือกออกจากบล็อกนี้",
        "no_healthy_channels": "ไม่มีช่อง DO ปกติให้เลือก โปรดตั้งค่า DO อย่างน้อยหนึ่งช่องเป็นปกติในหน้า Digital I/O",
    },
}

_PAYLOAD_ESTIMATE_TEXT = {
    "en": {
        "label": "Weight estimate (J3 lift)",
        "help": (
            "Estimates payload weight from J3 motor current at the start of the lift "
            "(model v3: 55 samples at 50 Hz; v2: 75 at 50 Hz; v1: 150 at 100 Hz). "
            "No known weight is needed."
        ),
    },
    "th": {
        "label": "ประมาณน้ำหนัก (ยก J3)",
        "help": (
            "ใช้กระแสมอเตอร์ J3 ช่วงเริ่มยกเพื่อประมาณน้ำหนัก "
            "(โมเดล v3 ใช้ 55 ตัวอย่างที่ 50 Hz, v2 ใช้ 75 ตัวอย่างที่ 50 Hz, "
            "v1 ใช้ 150 ตัวอย่างที่ 100 Hz) "
            "ไม่ต้องทราบน้ำหนักล่วงหน้า"
        ),
    },
}


def _do_health_text(key: str, language: str) -> str:
    return _DO_HEALTH_TEXT["th" if language == "th" else "en"][key]


def _palette_label(kind: str, language: str) -> str:
    key = DIRECT_PALETTE_LABELS.get(kind)
    return translate(key, language) if key else block_type_label(kind, language)


def _node_map(nodes: list[dict]) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for node in nodes:
        result[node["id"]] = node
        if node["type"] == "repeat":
            result.update(_node_map(node["children"]))
    return result


def _with_grapheme_wrap_points(text: str) -> str:
    """Allow labels to wrap inside scripts such as Thai that omit spaces."""
    if not text:
        return text
    offsets = {}
    utf16_offset = 0
    for index, character in enumerate(text):
        utf16_offset += 2 if ord(character) > 0xFFFF else 1
        offsets[utf16_offset] = index + 1

    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    clusters = []
    start = 0
    boundary = finder.toNextBoundary()
    while boundary >= 0:
        end = offsets.get(boundary, len(text))
        clusters.append(text[start:end])
        start = end
        boundary = finder.toNextBoundary()
    if start < len(text):
        clusters.append(text[start:])
    return "\u200b".join(clusters)


class _WrappingPaletteDelegate(QStyledItemDelegate):
    """Wrap long palette labels at available width, including Thai text."""

    def displayText(self, value, locale):
        text = super().displayText(value, locale)
        view = self.parent()
        if view is None or not text:
            return text
        width = max(1, view.viewport().width() - 16)
        metrics = QFontMetrics(view.font())

        # QTextBoundaryFinder uses UTF-16 offsets. Convert those offsets to
        # Python string indices so supplementary characters remain intact.
        offsets = {}
        utf16_offset = 0
        for index, character in enumerate(text):
            utf16_offset += 2 if ord(character) > 0xFFFF else 1
            offsets[utf16_offset] = index + 1

        finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
        clusters = []
        start = 0
        boundary = finder.toNextBoundary()
        while boundary >= 0:
            end = offsets.get(boundary, len(text))
            clusters.append(text[start:end])
            start = end
            boundary = finder.toNextBoundary()
        if start < len(text):
            clusters.append(text[start:])

        lines = []
        line = ""
        for cluster in clusters:
            if cluster == "\n":
                lines.append(line.rstrip())
                line = ""
                continue
            candidate = line + cluster
            if line and metrics.horizontalAdvance(candidate) > width:
                space = line.rfind(" ")
                if space > 0:
                    lines.append(line[:space].rstrip())
                    line = line[space + 1:] + cluster
                else:
                    lines.append(line.rstrip())
                    line = cluster.lstrip()
            else:
                line = candidate
        lines.append(line.rstrip())
        return "\n".join(lines)


class _DocumentSnapshotCommand(QUndoCommand):
    """Undo one semantic document edit while keeping revision monotonic."""

    def __init__(self, editor: SequenceEditor, before: dict, after: dict):
        super().__init__("Edit sequence")
        self._editor = editor
        self._before = deepcopy(before)
        self._after = deepcopy(after)
        self._initial_redo = True

    def undo(self):
        self._editor._restore_snapshot(self._before, bump_revision=True)

    def redo(self):
        self._editor._restore_snapshot(self._after, bump_revision=not self._initial_redo)
        self._initial_redo = False


class _ExecutionLockedUndoStack(QUndoStack):
    """Keep menu shortcuts from changing a document while it executes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._execution_locked = False

    def set_execution_locked(self, locked: bool):
        self._execution_locked = bool(locked)

    def undo(self):
        if not self._execution_locked:
            super().undo()

    def redo(self):
        if not self._execution_locked:
            super().redo()


class _DoChannelSelector(QWidget):
    """Compact DO picker that grows from two to four columns as space allows."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("doChannelSelector")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(2)
        self.option_rows: dict[int, QWidget] = {}
        self._column_count = 2

    @property
    def column_count(self) -> int:
        return self._column_count

    @staticmethod
    def columns_for_width(width: int) -> int:
        if width < 420:
            return 2
        if width < 600:
            return 3
        return 4

    def add_channel(self, channel: int, check: QCheckBox, description: QLabel):
        row = QWidget(self)
        row.setObjectName(f"doChannelOption{channel}")
        row.setMinimumWidth(0)
        row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        check.setParent(row)
        check.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        description.setParent(row)
        description.setMinimumWidth(0)
        description.setWordWrap(True)
        description.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(check, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(description, 1, Qt.AlignmentFlag.AlignVCenter)
        self.option_rows[channel] = row
        self._place_rows()

    def clear_channels(self):
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self.option_rows.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        new_columns = self.columns_for_width(self.contentsRect().width())
        if new_columns != self._column_count:
            self._column_count = new_columns
            self._place_rows()

    def _place_rows(self):
        while self.grid.count():
            self.grid.takeAt(0)
        for column in range(4):
            self.grid.setColumnStretch(column, 0)
        for index, row in enumerate(self.option_rows.values()):
            self.grid.addWidget(row, index // self._column_count, index % self._column_count)
        for column in range(self._column_count):
            self.grid.setColumnStretch(column, 1)


class BlockPalette(QListWidget):
    def __init__(self, parent=None, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self.mode = "codesys"
        self.setObjectName("blockPalette")
        self.setDragEnabled(True)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setAlternatingRowColors(True)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setItemDelegate(_WrappingPaletteDelegate(self))
        self.set_mode("codesys")

    def set_mode(self, mode: str):
        kinds = DIRECT_PALETTE_TYPES if mode == "direct_psoc" else CODESYS_PALETTE_TYPES
        existing_kinds = tuple(
            str(self.item(index).data(Qt.ItemDataRole.UserRole))
            for index in range(self.count())
        )
        self.mode = mode
        if existing_kinds == tuple(kinds):
            # Language refreshes call set_mode through the editor rebuild path.
            # Update labels in place so callers holding QListWidgetItem references
            # keep valid Qt objects when the palette contents have not changed.
            self.set_language(self.language)
            return

        self.clear()
        for kind in kinds:
            label = _palette_label(kind, self.language)
            item = QListWidgetItem(label)
            item.setToolTip(label)
            item.setData(Qt.ItemDataRole.UserRole, kind)
            if kind == "sequence_loop":
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            self.addItem(item)

    def set_language(self, language: str):
        self.language = language
        for index in range(self.count()):
            item = self.item(index)
            label = _palette_label(str(item.data(Qt.ItemDataRole.UserRole)), language)
            item.setText(label)
            item.setToolTip(label)

    def startDrag(self, supported_actions):
        item = self.currentItem()
        if item is None or item.data(Qt.ItemDataRole.UserRole) == "sequence_loop":
            return
        if not self.isEnabled():
            return
        mime = QMimeData()
        mime.setData(MIME_BLOCK_TYPE, str(item.data(Qt.ItemDataRole.UserRole)).encode("ascii"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class PointPalette(QListWidget):
    """Draggable named points that create a Move to Point block on drop."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pointPalette")
        self.setDragEnabled(True)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setAlternatingRowColors(True)
        self.setWordWrap(True)
        self.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setItemDelegate(_WrappingPaletteDelegate(self))

    def set_points(
        self,
        points: list[dict],
        *,
        count_mode: bool = False,
        language: str = "en",
    ):
        self.clear()
        for point in points:
            draggable = True
            if count_mode:
                counts = point.get("encoder_counts")
                if counts is None:
                    continue
                label = (
                    f"{point['name']} · J1 {counts[0]} · J2 {counts[1]} · "
                    f"J3 {counts[2]} counts"
                )
            else:
                pose = point.get("pose_mm")
                if pose is None:
                    label = f"{point['name']} · {translate('editor.point_counts_only', language)}"
                    draggable = False
                else:
                    label = (
                        f"{point['name']} · {pose['x']:.1f}, {pose['y']:.1f}, {pose['z']:.1f} mm"
                    )
            item = QListWidgetItem(label)
            item.setToolTip(label)
            item.setData(Qt.ItemDataRole.UserRole, point["id"])
            if not draggable:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            self.addItem(item)

    def startDrag(self, supported_actions):
        if not self.isEnabled():
            return
        item = self.currentItem()
        if item is None:
            return
        mime = QMimeData()
        mime.setData(MIME_POINT_ID, str(item.data(Qt.ItemDataRole.UserRole)).encode("ascii"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class SequenceTree(QTreeWidget):
    blockDropped = Signal(str, object, int)
    pointDropped = Signal(str, object, int)
    orderChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sequenceTree")
        self.setHeaderLabels(["Program sequence"])
        self.setAlternatingRowColors(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._execution_locked = False

    def set_execution_locked(self, locked: bool):
        self._execution_locked = bool(locked)
        self.setContextMenuPolicy(
            Qt.ContextMenuPolicy.NoContextMenu
            if self._execution_locked
            else Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.setDragDropMode(
            QAbstractItemView.DragDropMode.NoDragDrop
            if self._execution_locked
            else QAbstractItemView.DragDropMode.InternalMove
        )
        self.setDragEnabled(not self._execution_locked)
        self.setAcceptDrops(not self._execution_locked)
        self.setDropIndicatorShown(not self._execution_locked)

    def dragEnterEvent(self, event):
        if self._execution_locked:
            event.ignore()
            return
        if event.mimeData().hasFormat(MIME_BLOCK_TYPE) or event.mimeData().hasFormat(MIME_POINT_ID):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._execution_locked:
            event.ignore()
            return
        if event.mimeData().hasFormat(MIME_BLOCK_TYPE) or event.mimeData().hasFormat(MIME_POINT_ID):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self._execution_locked:
            event.ignore()
            return
        mime = event.mimeData()
        if mime.hasFormat(MIME_BLOCK_TYPE) or mime.hasFormat(MIME_POINT_ID):
            target = self.itemAt(event.position().toPoint())
            indicator = self.dropIndicatorPosition()
            if target and target.data(0, Qt.ItemDataRole.UserRole) and target.data(0, Qt.ItemDataRole.UserRole + 1) == "repeat" and indicator == QTreeWidget.DropIndicatorPosition.OnItem:
                parent_item = target
                row = target.childCount()
            elif target:
                parent_item = target.parent()
                siblings = self.topLevelItemCount() if parent_item is None else parent_item.childCount()
                target_row = self.indexOfTopLevelItem(target) if parent_item is None else parent_item.indexOfChild(target)
                row = target_row + (1 if indicator == QTreeWidget.DropIndicatorPosition.BelowItem else 0)
                row = max(0, min(row, siblings))
            else:
                parent_item = None
                row = self.topLevelItemCount()
            parent_id = None if parent_item is None else str(parent_item.data(0, Qt.ItemDataRole.UserRole))
            if mime.hasFormat(MIME_POINT_ID):
                point_id = bytes(mime.data(MIME_POINT_ID)).decode("ascii")
                self.pointDropped.emit(point_id, parent_id, row)
            else:
                kind = bytes(mime.data(MIME_BLOCK_TYPE)).decode("ascii")
                self.blockDropped.emit(kind, parent_id, row)
            event.acceptProposedAction()
            return
        super().dropEvent(event)
        self.orderChanged.emit()


class _RunningStepDelegate(QStyledItemDelegate):
    """Draw a narrow accent beside an executing step, including when selected."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if not index.data(Qt.ItemDataRole.UserRole + 2):
            return
        painter.save()
        painter.fillRect(option.rect.left(), option.rect.top(), 3, option.rect.height(), QColor(COLORS["accent"]))
        painter.restore()


class PropertyDialog(QDialog):
    """A typed form for the selected block; no executable text is evaluated."""

    channel_options_rebuilt = Signal()

    def __init__(
        self,
        node: dict,
        document: dict,
        parent=None,
        language: str = "en",
        *,
        damaged_do_channels: frozenset[int] = DIRECT_PSOC_DISABLED_DO_CHANNELS,
    ):
        super().__init__(parent)
        label = (
            translate("palette.for_loop", language)
            if node["type"] == "repeat"
            else translate("palette.move_xy_counts", language)
            if node["type"] == "move_point" and node.get("axes") == "xy"
            else block_type_label(node["type"], language)
        )
        self.setWindowTitle(
            f"{translate('common.edit', language)} {label}"
        )
        self.setMinimumWidth(380)
        self._language = language
        self._damaged_do_channels = normalize_damaged_do_channels(damaged_do_channels)
        self.node = node
        self._available_do_channels = (
            frozenset(range(1, 17))
            if document.get("simulation_only") is True
            else PHYSICAL_DO_CHANNELS
        )
        self.fields = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        # Stack every label above its editor so narrow inspectors give labels
        # enough width to wrap without competing with the control column.
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(4)
        layout.addLayout(form)
        kind = node["type"]

        if kind == "move_point":
            points = [point for point in document["points"] if "pose_mm" in point]
            self._combo(
                form,
                "property.point",
                "point_id",
                [
                    (
                        f"{point['name']} · X {point['pose_mm']['x']:.1f} · "
                        f"Y {point['pose_mm']['y']:.1f} · Z {point['pose_mm']['z']:.1f} mm",
                        point["id"],
                    )
                    for point in points
                ],
                node,
            )
            self._combo(form, "property.axes", "axes", [("XY", "xy"), ("XYZ", "xyz")], node)
            self._spin(form, "property.speed", "speed_rpm", node, 1, 3000)
            self._spin(form, "property.acceleration", "acceleration", node, 1, 255)
            self._combo(form, "property.elbow", "elbow", [(translate(f"option.elbow.{s}", language), s) for s in ("auto", "down", "up")], node)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "move_z":
            self._double(form, "property.z", "z_mm", node, -1000000, 1000000)
            self._spin(form, "property.speed", "speed_rpm", node, 1, 3000)
            self._spin(form, "property.acceleration", "acceleration", node, 1, 255)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind in ("move_xy_counts", "move_z_counts", "move_xyz_counts"):
            points = [point for point in document["points"] if "encoder_counts" in point]
            self._combo(
                form,
                "property.encoder_point",
                "point_id",
                [
                    (
                        f"{point['name']} · J1 {point['encoder_counts'][0]} · "
                        f"J2 {point['encoder_counts'][1]} · J3 {point['encoder_counts'][2]} counts",
                        point["id"],
                    )
                    for point in points
                ],
                node,
            )
            self._spin(form, "property.speed", "speed_rpm", node, 1, 3000)
            self._spin(form, "property.acceleration", "acceleration", node, 1, 255)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
            if kind == "move_z_counts" and (
                execution_mode(document) == "direct_psoc"
                or document.get("codesys_execution") == "encoder_counts"
            ):
                self._add_payload_estimate_fields(form, node)
                if execution_mode(document) == "direct_psoc":
                    self._add_payload_capture_fields(form, node.get("payload_capture"))
        elif kind == "set_do_group":
            selected = {int(channel) for channel in node["channels"]}
            names = do_names_for_display(document)
            channel_heading = QLabel(translate("property.channel", language), self)
            channel_heading.setProperty("uiRole", "secondary-text")
            form.addRow(channel_heading)
            channels = _DoChannelSelector(self)
            self._channel_selector = channels
            self.channel_checks = {}
            self.channel_descriptions = {}
            self.channel_rows = channels.option_rows
            self._selected_damaged_channels = selected & self._damaged_do_channels
            self._selected_unsupported_channels = selected - self._available_do_channels
            self.damage_note = QLabel(self)
            self.damage_note.setObjectName("damagedDoChannelsNote")
            self.damage_note.setWordWrap(True)
            self.damage_note.setProperty("uiRole", "secondary-text")
            remove_text = _do_health_text("remove", language)
            self.remove_damaged_button = QPushButton(remove_text, self)
            self.remove_damaged_button.setObjectName("removeDamagedDoSelections")
            self.remove_damaged_button.setAccessibleName(remove_text)
            self.remove_damaged_button.setToolTip(_do_health_text("remove_tooltip", language))
            self.remove_damaged_button.clicked.connect(self.clear_selected_damaged_channels)
            form.addRow(self.damage_note)
            form.addRow(channels)
            form.addRow(self.remove_damaged_button)
            self._rebuild_channel_options(selected, names)
            self._check(form, "property.output_value", "value", node)
            self._add_payload_release_field(form, node)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "vacuum":
            self._combo(form, "property.tool", "tool_id", [(tool["name"], tool["id"]) for tool in document["tools"]], node)
            self._check(form, "property.enabled", "enabled", node)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "vacuum_cycle":
            self._combo(
                form,
                "property.vacuum_action",
                "action",
                [
                    (translate(f"option.vacuum_cycle.{action}", language), action)
                    for action in ("suction", "hold", "release")
                ],
                node,
            )
            self._spin(form, "property.suction_ms", "suction_ms", node, 1, 600000)
        elif kind == "set_do":
            names = do_names_for_display(document)
            channels = [
                (format_do_channel(channel, names), channel)
                for channel in sorted(self._available_do_channels)
            ]
            if node["channel"] not in self._available_do_channels:
                channels.append((format_do_channel(node["channel"], names) + " · unavailable", node["channel"]))
            self._combo(form, "property.channel", "channel", channels, node)
            self._check(form, "property.output_value", "value", node)
            self._add_payload_release_field(form, node)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "set_ao":
            self._spin(form, "property.channel", "channel", node, 1, 4)
            self._spin(form, "property.command_value", "value", node, 0, 20000)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "wait_time":
            self._spin(form, "property.duration", "duration_ms", node, 1, 600000)
        elif kind == "wait_di":
            self._spin(form, "property.channel", "channel", node, 1, 16)
            self._check(form, "property.expected_high", "expected", node)
            self._spin(form, "property.stable_interval", "stable_ms", node, 0, 5000)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "payload_tag":
            self._combo(
                form,
                "property.tag_phase",
                "phase",
                [
                    (translate(f"payload_tag.phase.{phase}", language), phase)
                    for phase in ("picking", "lifting", "finished", "aborted", "clear")
                ],
                node,
            )
            self._double(form, "property.mass_g", "mass_g", node, 0, 1_000_000)
            self._check(form, "property.mass_known", "mass_known", node)
            self._spin(form, "property.timeout", "timeout_ms", node, 1, 600000)
        elif kind == "repeat":
            self._spin(form, "property.repetitions", "count", node, 1, 100)

        for row in range(form.rowCount()):
            label_item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            label = None if label_item is None else label_item.widget()
            if isinstance(label, QLabel):
                label.setMinimumWidth(0)
                label.setWordWrap(True)
                label.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
                )

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(translate("dialog.cancel", language))
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(translate("dialog.save", language))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _spin(self, form, label_key, key, node, minimum, maximum):
        widget = QSpinBox(self)
        widget.setRange(minimum, maximum)
        widget.setValue(int(node[key]))
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.addRow(translate(label_key, self._language), widget)
        self.fields[key] = widget

    def _double(self, form, label_key, key, node, minimum, maximum):
        widget = QDoubleSpinBox(self)
        widget.setDecimals(3)
        widget.setRange(minimum, maximum)
        widget.setValue(float(node[key]))
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.addRow(translate(label_key, self._language), widget)
        self.fields[key] = widget

    def _check(self, form, label_key, key, node):
        widget = QCheckBox(self)
        widget.setChecked(bool(node[key]))
        form.addRow(translate(label_key, self._language), widget)
        self.fields[key] = widget

    def _add_payload_release_field(self, form, node):
        widget = QCheckBox(self)
        widget.setChecked(node.get("marks_no_payload") is True)
        form.addRow(translate("property.payload_release", self._language), widget)
        self.fields["_marks_no_payload_enabled"] = widget

    def _add_payload_capture_fields(self, form, capture):
        self.payload_capture_enabled = QCheckBox(self)
        self.payload_capture_enabled.setChecked(capture is not None)
        form.addRow(translate("property.payload_capture", self._language), self.payload_capture_enabled)
        self.fields["_payload_capture_enabled"] = self.payload_capture_enabled

        capture = capture or {"mass_g": 0.0, "mass_known": True}
        self.payload_capture_mass_g = QDoubleSpinBox(self)
        self.payload_capture_mass_g.setDecimals(3)
        self.payload_capture_mass_g.setRange(0, 1_000_000)
        self.payload_capture_mass_g.setValue(float(capture["mass_g"]))
        self.payload_capture_mass_g.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.addRow(translate("property.mass_g", self._language), self.payload_capture_mass_g)
        self.fields["_payload_capture_mass_g"] = self.payload_capture_mass_g

        self.payload_capture_mass_known = QCheckBox(self)
        self.payload_capture_mass_known.setChecked(bool(capture["mass_known"]))
        form.addRow(translate("property.mass_known", self._language), self.payload_capture_mass_known)
        self.fields["_payload_capture_mass_known"] = self.payload_capture_mass_known
        self.payload_capture_enabled.toggled.connect(self._update_payload_capture_fields)
        self.payload_capture_mass_known.toggled.connect(self._update_payload_capture_fields)
        self._update_payload_capture_fields()

    def _add_payload_estimate_fields(self, form, node):
        copy = _PAYLOAD_ESTIMATE_TEXT["th" if str(self._language).lower().startswith("th") else "en"]
        self.payload_estimate_enabled = QCheckBox(copy["label"], self)
        self.payload_estimate_enabled.setObjectName("moveZPayloadEstimate")
        self.payload_estimate_enabled.setAccessibleName(copy["label"])
        self.payload_estimate_enabled.setChecked(node.get("payload_estimate") is True)
        self.payload_estimate_enabled.setToolTip(copy["help"])
        self.fields["_payload_estimate_enabled"] = self.payload_estimate_enabled
        form.addRow(self.payload_estimate_enabled)

        self.payload_estimate_help = QLabel(copy["help"], self)
        self.payload_estimate_help.setObjectName("moveZPayloadEstimateHelp")
        self.payload_estimate_help.setProperty("uiRole", "secondary-text")
        self.payload_estimate_help.setWordWrap(True)
        form.addRow(self.payload_estimate_help)
        self._initial_payload_estimate = node.get("payload_estimate")

    def _update_payload_capture_fields(self, *_args):
        if not hasattr(self, "payload_capture_enabled"):
            return
        enabled = self.payload_capture_enabled.isChecked()
        known = self.payload_capture_mass_known.isChecked()
        self.payload_capture_mass_g.setEnabled(enabled and known)
        self.payload_capture_mass_known.setEnabled(enabled)
        if not known and self.payload_capture_mass_g.value() != 0:
            self.payload_capture_mass_g.setValue(0)

    def _combo(self, form, label_key, key, options, node):
        widget = QComboBox(self)
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for display, value in options:
            widget.addItem(display, value)
        index = widget.findData(node[key])
        if index >= 0:
            widget.setCurrentIndex(index)
        elif key == "point_id":
            widget.insertItem(0, translate("dialog.point_missing_select", self._language), None)
            widget.setCurrentIndex(0)
        form.addRow(translate(label_key, self._language), widget)
        self.fields[key] = widget

    def apply(self):
        for key, widget in self.fields.items():
            if key.startswith("_payload_capture_") or key in {
                "_payload_estimate_enabled", "_marks_no_payload_enabled"
            }:
                continue
            if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                self.node[key] = widget.value()
            elif isinstance(widget, QCheckBox):
                self.node[key] = widget.isChecked()
            elif isinstance(widget, QComboBox):
                if widget.currentData() is not None:
                    self.node[key] = widget.currentData()
        if self.node["type"] == "set_do_group":
            self.node["channels"] = sorted(self._selected_channels())
        if self.node["type"] in {"set_do", "set_do_group"} and hasattr(
            self, "fields"
        ) and "_marks_no_payload_enabled" in self.fields:
            if self.fields["_marks_no_payload_enabled"].isChecked():
                self.node["marks_no_payload"] = True
            else:
                self.node.pop("marks_no_payload", None)
        elif self.node["type"] == "payload_tag" and (
            self.node["phase"] == "clear" or not self.node["mass_known"]
        ):
            self.node["mass_g"] = 0.0
            self.node["mass_known"] = False
            self.fields["mass_g"].setValue(0.0)
            self.fields["mass_known"].setChecked(False)
        elif self.node["type"] == "move_z_counts" and hasattr(self, "payload_estimate_enabled"):
            if hasattr(self, "payload_capture_enabled") and self.payload_capture_enabled.isChecked():
                mass_g = self.payload_capture_mass_g.value()
                mass_known = self.payload_capture_mass_known.isChecked()
                self.node["payload_capture"] = {
                    "mass_g": mass_g if mass_known else 0.0,
                    "mass_known": mass_known,
                }
            elif hasattr(self, "payload_capture_enabled"):
                self.node.pop("payload_capture", None)
            if self.payload_estimate_enabled.isChecked():
                self.node["payload_estimate"] = True
            elif self._initial_payload_estimate is False:
                self.node["payload_estimate"] = False
            else:
                self.node.pop("payload_estimate", None)
            self._initial_payload_estimate = self.node.get("payload_estimate")

    def set_damaged_do_channels(self, channels: frozenset[int]):
        self.apply()
        self._damaged_do_channels = normalize_damaged_do_channels(channels)
        if self.node["type"] == "set_do_group":
            selected = self._selected_channels()
            self._selected_damaged_channels = selected & self._damaged_do_channels
            self._rebuild_channel_options(selected, self._do_names)

    def _selected_channels(self) -> set[int]:
        return {
            channel for channel, check in self.channel_checks.items() if check.isChecked()
        } | set(getattr(self, "_selected_damaged_channels", ())) | set(
            getattr(self, "_selected_unsupported_channels", ())
        )

    def _rebuild_channel_options(self, selected: set[int], names: dict):
        self._do_names = names
        self._selected_unsupported_channels = selected - self._available_do_channels
        self._channel_selector.clear_channels()
        self.channel_checks.clear()
        self.channel_descriptions.clear()
        for channel in sorted(self._available_do_channels):
            if channel in self._damaged_do_channels:
                continue
            name = str(names.get(str(channel), "")).strip()
            label = f"DO{channel}" + (f" · {name}" if name else "")
            check = QCheckBox(f"DO{channel}", self._channel_selector)
            check.setObjectName(f"doChannelCheck{channel}")
            check.setAccessibleName(label)
            check.setToolTip(label)
            check.setChecked(channel in selected)
            description = QLabel(self._channel_selector)
            description.setObjectName(f"doChannelDescription{channel}")
            description.setText(_with_grapheme_wrap_points(name))
            description.setAccessibleName(name)
            description.setToolTip(name)
            description.setProperty("uiRole", "secondary-text")
            description.setWordWrap(True)
            description.setVisible(bool(name))
            self._channel_selector.add_channel(channel, check, description)
            self.channel_checks[channel] = check
            self.channel_descriptions[channel] = description
        unavailable = translate("editor.do_channel_unavailable", self._language)
        damaged = _format_do_channels(self._damaged_do_channels)
        selected_damaged = _format_do_channels(self._selected_damaged_channels)
        note = f"{unavailable}: {damaged}" if damaged else ""
        unsupported = _format_do_channels(self._selected_unsupported_channels)
        if unsupported:
            supported = translate("editor.do_physical_channels", self._language)
            note += (" · " if note else "") + f"{supported}: {unsupported}"
        if selected_damaged:
            note += f" · {_do_health_text('selected', self._language)}: {selected_damaged}"
        self.damage_note.setText(note)
        self.damage_note.setVisible(bool(note))
        self.remove_damaged_button.setVisible(
            bool(self._selected_damaged_channels or self._selected_unsupported_channels)
        )
        self.channel_options_rebuilt.emit()

    def clear_selected_damaged_channels(self):
        self._selected_damaged_channels.clear()
        self._selected_unsupported_channels.clear()
        self._rebuild_channel_options(self._selected_channels(), self._do_names)

    def reset(self, node: dict):
        self.node = deepcopy(node)
        for key, widget in self.fields.items():
            if key.startswith("_payload_capture_") or key in {
                "_payload_estimate_enabled", "_marks_no_payload_enabled"
            }:
                continue
            was_blocked = widget.blockSignals(True)
            value = self.node[key]
            if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                widget.setValue(value)
            elif isinstance(widget, QCheckBox):
                widget.setChecked(bool(value))
            elif isinstance(widget, QComboBox):
                index = widget.findData(value)
                if index >= 0:
                    widget.setCurrentIndex(index)
            widget.blockSignals(was_blocked)
        if self.node["type"] == "move_z_counts" and hasattr(self, "payload_capture_enabled"):
            capture = self.node.get("payload_capture")
            widgets = (
                (self.payload_capture_enabled, capture is not None),
                (self.payload_capture_mass_g, 0.0 if capture is None else capture["mass_g"]),
                (self.payload_capture_mass_known, True if capture is None else capture["mass_known"]),
            )
            for widget, value in widgets:
                was_blocked = widget.blockSignals(True)
                widget.setChecked(value) if isinstance(widget, QCheckBox) else widget.setValue(value)
                widget.blockSignals(was_blocked)
            self._update_payload_capture_fields()
        if self.node["type"] == "move_z_counts" and hasattr(self, "payload_estimate_enabled"):
            self.payload_estimate_enabled.setChecked(
                self.node.get("payload_estimate") is True
            )
            self._initial_payload_estimate = self.node.get("payload_estimate")
        if self.node["type"] in {"set_do", "set_do_group"} and "_marks_no_payload_enabled" in self.fields:
            self.fields["_marks_no_payload_enabled"].setChecked(
                self.node.get("marks_no_payload") is True
            )
        if self.node["type"] == "set_do_group":
            selected = {int(channel) for channel in self.node["channels"]}
            self._selected_damaged_channels = selected & self._damaged_do_channels
            self._selected_unsupported_channels = selected - PHYSICAL_DO_CHANNELS
            self._rebuild_channel_options(selected, self._do_names)


class PropertyInspector(QWidget):
    """Embed the existing typed property form with staged Apply/Revert edits."""

    apply_requested = Signal(object)
    revert_requested = Signal()
    dirty_changed = Signal(bool)

    def __init__(
        self,
        parent=None,
        language: str = "en",
        *,
        damaged_do_channels: frozenset[int] = DIRECT_PSOC_DISABLED_DO_CHANNELS,
    ):
        super().__init__(parent)
        self.language = language
        self._damaged_do_channels = normalize_damaged_do_channels(damaged_do_channels)
        self.node_id: str | None = None
        self._locked = False
        self._dirty = False
        self._dialog: PropertyDialog | None = None

        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(8, 4, 8, 8)
        self.title = QLabel(translate("editor.select_block", language), self)
        self.title.setProperty("uiRole", "section-title")
        self.title.setWordWrap(True)
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.details = QLabel(self)
        self.details.setWordWrap(True)
        self.details.setProperty("uiRole", "secondary-text")
        self.details.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.validation = QLabel(self)
        self.validation.setWordWrap(True)
        self.validation.setMaximumHeight(self.validation.fontMetrics().height() * 2 + 8)
        self.validation.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.validation.setVisible(False)
        self.go_to_validation_button = QPushButton(self)
        self.go_to_validation_button.setVisible(False)
        self.go_to_validation_button.setText(translate("button.go_to_error", language))
        self.form_container = QWidget(self)
        self.form_layout = QVBoxLayout(self.form_container)
        self.form_layout.setContentsMargins(0, 0, 0, 0)
        self.form_layout.setSpacing(0)
        self.form_scroll = QScrollArea(self)
        self.form_scroll.setObjectName("propertiesFormScroll")
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setSizeAdjustPolicy(
            QAbstractScrollArea.SizeAdjustPolicy.AdjustToContents
        )
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.form_scroll.setMinimumHeight(0)
        self.form_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.form_scroll.setWidget(self.form_container)
        self.action_row = QHBoxLayout()
        self.action_row.setContentsMargins(0, 0, 0, 0)
        self.action_row.setSpacing(6)
        self.apply_button = QPushButton(translate("button.apply", language), self)
        self.revert_button = QPushButton(translate("button.revert", language), self)
        self.apply_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.revert_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        apply_role(self.apply_button, "primary")
        apply_role(self.revert_button, "secondary")
        self.action_row.addStretch(1)
        self.action_row.addWidget(self.apply_button)
        self.action_row.addWidget(self.revert_button)
        layout.addWidget(self.title)
        layout.addWidget(self.details)
        layout.addWidget(self.validation)
        layout.addWidget(self.go_to_validation_button)
        layout.addWidget(self.form_scroll, 1)
        layout.addLayout(self.action_row)
        self.apply_button.clicked.connect(self.apply_changes)
        self.revert_button.clicked.connect(self.revert_changes)
        self.setMinimumWidth(260)
        self._update_actions()

    @property
    def dirty(self) -> bool:
        return self._dirty

    def set_execution_locked(self, locked: bool):
        self._locked = bool(locked)
        if self._dialog is not None:
            self._dialog.setEnabled(not self._locked)
        self._update_actions()

    def set_node(self, node: dict | None, document: dict, language: str):
        incoming_id = None if node is None else str(node["id"])
        keep_dirty = self._dirty and incoming_id == self.node_id
        if keep_dirty and language == self.language:
            return
        staged = None
        if keep_dirty and self._dialog is not None:
            self._dialog.apply()
            staged = deepcopy(self._dialog.node)

        self.language = language
        if self._dialog is not None:
            self.form_layout.removeWidget(self._dialog)
            self._dialog.deleteLater()
            self._dialog = None
        self.node_id = incoming_id
        self.details.clear()
        self.validation.clear()
        self.validation.setVisible(False)
        self.go_to_validation_button.setVisible(False)
        if node is None:
            self.title.setText(translate("editor.select_block", language))
            self._set_dirty(False)
            return

        staged_node = staged if staged is not None else deepcopy(node)
        self._dialog = PropertyDialog(
            staged_node,
            document,
            self,
            language,
            damaged_do_channels=self._damaged_do_channels,
        )
        self._dialog.setWindowFlags(Qt.WindowType.Widget)
        buttons = self._dialog.findChild(QDialogButtonBox)
        if buttons is not None:
            buttons.accepted.disconnect(self._dialog.accept)
            buttons.rejected.disconnect(self._dialog.reject)
            self._dialog.layout().removeWidget(buttons)
            buttons.hide()
        self._dialog.setMinimumWidth(0)
        # Embedded QDialogs keep a size hint based on their widest option (for
        # example, a long point name). Ignore that hint horizontally so the
        # scroll area's viewport, rather than the option text, sets the form
        # width. The vertical hint still lets the form scroll as needed.
        self._dialog.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self._dialog.layout().setContentsMargins(0, 0, 0, 0)
        self.form_layout.insertWidget(0, self._dialog)
        label = (
            translate("palette.for_loop", language)
            if node["type"] == "repeat"
            else translate("palette.move_xy_counts", language)
            if node["type"] == "move_point" and node.get("axes") == "xy"
            else block_type_label(node["type"], language)
        )
        self.title.setText(label)
        self.details.setText(f"Block ID: {node['id']}")
        self._connect_dirty_signals()
        self._set_dirty(keep_dirty)

    def _connect_dirty_signals(self):
        if self._dialog is None:
            return
        for widget in self._dialog.fields.values():
            if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                widget.valueChanged.connect(self._mark_dirty)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._mark_dirty)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._mark_dirty)
        clear_damaged = getattr(self._dialog, "remove_damaged_button", None)
        if clear_damaged is not None:
            clear_damaged.clicked.connect(self._mark_dirty)
        self._dialog.channel_options_rebuilt.connect(self._connect_channel_dirty_signals)
        self._connect_channel_dirty_signals()

    def _connect_channel_dirty_signals(self):
        if self._dialog is None:
            return
        for widget in getattr(self._dialog, "channel_checks", {}).values():
            widget.toggled.connect(self._mark_dirty)

    def set_damaged_do_channels(self, channels: frozenset[int]):
        self._damaged_do_channels = normalize_damaged_do_channels(channels)
        if self._dialog is not None:
            self._dialog.set_damaged_do_channels(self._damaged_do_channels)

    def _mark_dirty(self, *_args):
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool):
        changed = self._dirty != bool(dirty)
        self._dirty = bool(dirty)
        self._update_actions()
        if changed:
            self.dirty_changed.emit(self._dirty)

    def _update_actions(self):
        self.apply_button.setEnabled(self._dirty and not self._locked and self._dialog is not None)
        self.revert_button.setEnabled(self._dirty and not self._locked and self._dialog is not None)

    def pending_node(self) -> dict | None:
        if self._dialog is None:
            return None
        self._dialog.apply()
        self._set_dirty(False)
        return deepcopy(self._dialog.node)

    def revert_to_node(self, node: dict | None, document: dict, language: str):
        if (
            node is not None
            and self._dialog is not None
            and str(node["id"]) == self.node_id
            and language == self.language
        ):
            self._dialog.reset(node)
            self._set_dirty(False)
            return
        self._set_dirty(False)
        self.set_node(node, document, language)

    def apply_changes(self):
        if self._locked or not self._dirty:
            return
        node = self.pending_node()
        if node is not None:
            self.apply_requested.emit(node)

    def revert_changes(self):
        if self._locked or not self._dirty:
            return
        self.revert_requested.emit()


class NamedOutputsDialog(QDialog):
    """Edit display names for Direct PSoC digital outputs."""

    def __init__(self, names: dict[str, str], parent=None, language: str = "en"):
        super().__init__(parent)
        self._language = language
        self.setWindowTitle(translate("dialog.output_names_title", language))
        self.setMinimumWidth(340)
        self.fields = {}
        layout = QVBoxLayout(self)
        form = QFormLayout()
        for channel in sorted(PHYSICAL_DO_CHANNELS):
            field = QLineEdit(str(names.get(str(channel), "")), self)
            field.setMaxLength(80)
            form.addRow(f"DO{channel}", field)
            self.fields[channel] = field
        layout.addLayout(form)
        note = QLabel(translate("dialog.output_names_note", language), self)
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(
            translate("dialog.cancel", language)
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(
            translate("dialog.save", language)
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def names(self) -> dict[str, str]:
        return {
            str(channel): text
            for channel, field in self.fields.items()
            if (text := field.text().strip())
        }


class PointLibraryDialog(QDialog):
    """Simulation/manual point authoring; it does not perform a physical teach."""

    def __init__(self, points: list[dict], blocks: list[dict], parent=None, language: str = "en"):
        super().__init__(parent)
        self._language = language
        self.setWindowTitle(translate("dialog.point_title", language))
        self.setMinimumSize(680, 380)
        self.points = deepcopy(points)
        self.used_point_ids = {
            node["point_id"]
            for node in _node_map(blocks).values()
            if node["type"] in ("move_point", "move_xy_counts", "move_z_counts", "move_xyz_counts")
        }
        self._current_index: int | None = None
        layout = QVBoxLayout(self)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        self.point_list = QListWidget(split)
        form_host = QWidget(split)
        form = QFormLayout(form_host)
        self.name = QLineEdit(form_host)
        self.x = self._coord_spin(form_host)
        self.y = self._coord_spin(form_host)
        self.z = self._coord_spin(form_host)
        form.addRow(translate("dialog.point_name", language), self.name)
        form.addRow(translate("dialog.point_x", language), self.x)
        form.addRow(translate("dialog.point_y", language), self.y)
        form.addRow(translate("dialog.point_z", language), self.z)
        split.addWidget(self.point_list)
        split.addWidget(form_host)
        split.setSizes([230, 420])
        layout.addWidget(split)
        controls = QHBoxLayout()
        add = QPushButton(translate("button.point_add", language), self)
        remove = QPushButton(translate("button.point_remove", language), self)
        controls.addWidget(add)
        controls.addWidget(remove)
        controls.addStretch(1)
        layout.addLayout(controls)
        self.point_note = QLabel(translate("dialog.point_note", language), self)
        self.count_point_note = QLabel(translate("dialog.point_counts_only", language), self)
        for note in (self.point_note, self.count_point_note):
            note.setWordWrap(True)
            note.setStyleSheet("color:#8a4b00;background:#fff4db;padding:8px;border-radius:5px")
            layout.addWidget(note)
        self.count_point_note.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(translate("dialog.cancel", language))
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(translate("dialog.save", language))
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.point_list.currentRowChanged.connect(self._select_point)
        add.clicked.connect(self._add_point)
        remove.clicked.connect(self._remove_point)
        self._refresh_list()
        if self.points:
            self.point_list.setCurrentRow(0)

    @staticmethod
    def _coord_spin(parent):
        spin = QDoubleSpinBox(parent)
        spin.setDecimals(3)
        spin.setRange(-1000000.0, 1000000.0)
        return spin

    def _refresh_list(self):
        self.point_list.blockSignals(True)
        self.point_list.clear()
        for point in self.points:
            pose = point.get("pose_mm")
            if pose is None:
                label = f"{point['name']} · {translate('editor.point_counts_only', self._language)}"
            else:
                label = f"{point['name']}  ·  {pose['x']:.3f}, {pose['y']:.3f}, {pose['z']:.3f} mm"
            self.point_list.addItem(label)
        self.point_list.blockSignals(False)

    def _save_current(self):
        if self._current_index is None or not 0 <= self._current_index < len(self.points):
            return
        point = self.points[self._current_index]
        point["name"] = self.name.text().strip() or "Unnamed point"
        if "pose_mm" not in point:
            return
        pose = {"x": self.x.value(), "y": self.y.value(), "z": self.z.value()}
        if pose != point["pose_mm"]:
            point["provenance"] = {"source": "manual", "calibration_fingerprint": None}
        point["pose_mm"] = pose

    def _select_point(self, index):
        self._save_current()
        self._current_index = index if 0 <= index < len(self.points) else None
        if self._current_index is None:
            self.name.clear()
            self.point_note.show()
            self.count_point_note.hide()
            for coordinate in (self.x, self.y, self.z):
                coordinate.setEnabled(True)
            self.x.setValue(0.0)
            self.y.setValue(0.0)
            self.z.setValue(0.0)
            return
        point = self.points[self._current_index]
        self.name.setText(point["name"])
        has_pose = "pose_mm" in point
        self.point_note.setVisible(has_pose)
        self.count_point_note.setVisible(not has_pose)
        for coordinate in (self.x, self.y, self.z):
            coordinate.setEnabled(has_pose)
        if has_pose:
            pose = point["pose_mm"]
            self.x.setValue(pose["x"])
            self.y.setValue(pose["y"])
            self.z.setValue(pose["z"])
        else:
            self.x.setValue(0.0)
            self.y.setValue(0.0)
            self.z.setValue(0.0)

    def _add_point(self):
        self._save_current()
        point = {
            "id": uuid.uuid4().hex[:12],
            "name": f"Point {len(self.points) + 1}",
            "pose_mm": {"x": 0.0, "y": 0.0, "z": 0.0},
            "provenance": {"source": "manual", "calibration_fingerprint": None},
        }
        self.points.append(point)
        self._refresh_list()
        self.point_list.setCurrentRow(len(self.points) - 1)

    def _remove_point(self):
        index = self.point_list.currentRow()
        if not 0 <= index < len(self.points):
            return
        if self.points[index]["id"] in self.used_point_ids:
            result = QMessageBox.question(
                self,
                translate("dialog.point_in_use_title", self._language),
                translate("dialog.point_in_use", self._language),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if result != QMessageBox.StandardButton.Yes:
                return
        self._save_current()
        del self.points[index]
        self._current_index = None
        self._refresh_list()
        self.point_list.setCurrentRow(min(index, len(self.points) - 1))

    def _accept(self):
        self._save_current()
        self.accept()


class SequenceEditor(QWidget):
    documentChanged = Signal()
    inspector_requested = Signal()

    def __init__(self, document: dict, parent=None, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self._damaged_do_channels = frozenset(DIRECT_PSOC_DISABLED_DO_CHANNELS)
        self._localized_controls = []
        self.document = document
        self._revision_counter = int(document["revision"])
        self._history_current = deepcopy(document)
        self._execution_locked = False
        self.undo_stack = _ExecutionLockedUndoStack(self)
        self._by_id: dict[str, dict] = {}
        self._items_by_id: dict[str, QTreeWidgetItem] = {}
        self._active_node_id: str | None = None
        self._active_occurrence = 0
        self._live_node_id: str | None = None
        self._live_occurrence = 0
        self._live_run_id = 0
        self._live_completed = False
        self._direct_node_id: str | None = None
        self._direct_occurrence = 0
        self._direct_completed = False
        self._zoom_percent = 100
        self._validation_node_id: str | None = None
        self._splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self._splitter.setChildrenCollapsible(False)
        left = QWidget(self)
        left.setMinimumWidth(170)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.library_tabs = QTabWidget(left)
        self.library_tabs.setDocumentMode(True)
        blocks_page = QWidget(self.library_tabs)
        blocks_layout = QVBoxLayout(blocks_page)
        blocks_layout.setContentsMargins(0, 4, 0, 0)
        self.palette = BlockPalette(blocks_page, language)
        self.add_block_button = self._button("button.add_block", blocks_page)
        blocks_layout.addWidget(self.palette, 1)
        blocks_layout.addWidget(self.add_block_button)
        self.library_tabs.addTab(blocks_page, translate("editor.blocks_tab", language))

        points_page = QWidget(self.library_tabs)
        points_layout = QVBoxLayout(points_page)
        points_layout.setContentsMargins(0, 4, 0, 0)
        self.points_heading = self._label("editor.points", points_page)
        self.point_palette = PointPalette(points_page)
        self.empty_points_label = QLabel(translate("editor.no_taught_points", language), points_page)
        self.empty_points_label.setWordWrap(True)
        self.empty_points_label.setProperty("uiRole", "secondary-text")
        self.add_point_button = self._button("button.add_point", points_page)
        self.points_button = self._button("button.point_library", points_page)
        self.points_button.setObjectName("pointLibraryButton")
        points_layout.addWidget(self.points_heading)
        points_layout.addWidget(self.point_palette, 1)
        points_layout.addWidget(self.empty_points_label)
        points_layout.addWidget(self.add_point_button)
        points_layout.addWidget(self.points_button)
        self.library_tabs.addTab(points_page, translate("editor.points_tab", language))
        left_layout.addWidget(self.library_tabs, 1)
        self.do_names_button = self._button("button.output_names", left)
        self.do_names_button.setObjectName("doNamesButton")
        self.new_direct_button = self._button("button.new_direct_sequence", left)
        self.new_direct_button.setObjectName("newDirectSequenceButton")
        left_layout.addWidget(self.do_names_button)
        left_layout.addWidget(self.new_direct_button)

        center = QWidget(self)
        center.setMinimumWidth(360)
        self._sequence_center = center
        center.installEventFilter(self)
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        heading_row = QHBoxLayout()
        self.sequence_heading = self._label("editor.sequence", center)
        apply_role(self.sequence_heading, "section-title")
        heading_row.addWidget(self.sequence_heading, 1)
        center_layout.addLayout(heading_row)
        self.payload_estimate_label = QLabel(center)
        self.payload_estimate_label.setObjectName("sequencePayloadEstimateStatus")
        self.payload_estimate_label.setWordWrap(True)
        self.payload_estimate_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.payload_estimate_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        apply_role(self.payload_estimate_label, "section-title")
        center_layout.addWidget(self.payload_estimate_label)
        self.payload_presence_label = QLabel(center)
        self.payload_presence_label.setObjectName("sequencePayloadPresenceStatus")
        self.payload_presence_label.setWordWrap(True)
        self.payload_presence_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.payload_presence_label.setToolTip(
            "Logical state only. Studio does not read a physical payload-presence sensor."
        )
        apply_role(self.payload_presence_label, "secondary-text")
        self.payload_presence_label.setText(
            "Logical payload presence: Unknown · no physical sensor confirmation."
        )
        center_layout.addWidget(self.payload_presence_label)
        mode_layout = QHBoxLayout()
        self.execution_mode_label = self._label("editor.execution_mode", center)
        self.mode_combo = QComboBox(center)
        self.mode_combo.setObjectName("executionModeCombo")
        self.mode_combo.setAccessibleName(translate("editor.execution_mode", language))
        self.mode_combo.addItem(translate("editor.mode_codesys", language), "codesys")
        self.mode_combo.addItem(translate("editor.mode_direct_psoc", language), "direct_psoc")
        mode_index = self.mode_combo.findData(execution_mode(document))
        if mode_index >= 0:
            self.mode_combo.setCurrentIndex(mode_index)
        mode_layout.addWidget(self.execution_mode_label)
        mode_layout.addWidget(self.mode_combo)
        mode_layout.addStretch(1)
        center_layout.addLayout(mode_layout)
        loop_layout = QHBoxLayout()
        self.sequence_loop_label = self._label("property.loop_count", center)
        self.sequence_loop_spin = QSpinBox(center)
        self.sequence_loop_spin.setObjectName("sequenceLoopCount")
        self.sequence_loop_spin.setRange(0, 1000)
        self.sequence_loop_spin.setSpecialValueText(translate("editor.continuous_loop", language))
        self.sequence_loop_note = self._label("editor.sequence_loop_note", center)
        loop_layout.addWidget(self.sequence_loop_label)
        loop_layout.addWidget(self.sequence_loop_spin)
        loop_layout.addWidget(self.sequence_loop_note, 1)
        center_layout.addLayout(loop_layout)
        self.direct_physical_checkbox = QCheckBox(center)
        self.direct_physical_checkbox.setObjectName("directPhysicalSequenceOptIn")
        self.direct_physical_checkbox.setText(translate("editor.direct_physical_enable", language))
        self.direct_physical_checkbox.setAccessibleName(translate("editor.direct_physical_enable", language))
        self.direct_physical_checkbox.setToolTip(translate("editor.direct_physical_tooltip", language))
        self._localized_controls.extend((
            (self.direct_physical_checkbox, "setText", "editor.direct_physical_enable"),
            (self.direct_physical_checkbox, "setToolTip", "editor.direct_physical_tooltip"),
        ))
        center_layout.addWidget(self.direct_physical_checkbox)
        self.direct_physical_checkbox.setVisible(False)
        self.zoom_out_button = QToolButton(center)
        self.zoom_out_button.setText("−")
        self.zoom_out_button.setAccessibleName("Zoom sequence out")
        self.zoom_out_button.setFixedSize(28, 28)
        self.zoom_in_button = QToolButton(center)
        self.zoom_in_button.setText("+")
        self.zoom_in_button.setAccessibleName("Zoom sequence in")
        self.zoom_in_button.setFixedSize(28, 28)
        self.zoom_label = QLabel("100%", center)
        heading_row.addWidget(self._label("editor.sequence_zoom", center))
        heading_row.addWidget(self.zoom_out_button)
        heading_row.addWidget(self.zoom_label)
        heading_row.addWidget(self.zoom_in_button)
        self.tree = SequenceTree(center)
        self.tree.setColumnCount(4)
        self._tree_base_font = QFont(self.tree.font())
        self.tree.setWordWrap(False)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._set_tree_headers()
        self._tree_base_style = self.tree.styleSheet()
        configure_table(self.tree)
        self.tree.setItemDelegateForColumn(0, _RunningStepDelegate(self.tree))
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(0, 96)
        self.tree.setColumnWidth(1, 172)
        self.tree.setColumnWidth(3, 100)
        center_layout.addWidget(self.tree, 1)
        self._command_container = QWidget(center)
        commands = QHBoxLayout(self._command_container)
        commands.setContentsMargins(0, 0, 0, 0)
        commands.setSpacing(4)
        self.undo_button = self._tool_button("undo", "button.undo", center)
        self.redo_button = self._tool_button("redo", "button.redo", center)
        self.add_nested = self._tool_button("add", "button.add_nested", center)
        self.edit_button = self._tool_button("properties", "button.edit_properties", center)
        self.duplicate_button = self._tool_button("duplicate", "button.duplicate", center)
        self.delete_button = self._tool_button("delete", "button.delete", center)
        self._command_buttons = (
            self.undo_button, self.redo_button, self.add_nested,
            self.edit_button, self.duplicate_button, self.delete_button,
        )
        for button in self._command_buttons:
            commands.addWidget(button)
        commands.addStretch(1)
        center_layout.addWidget(self._command_container)
        self._command_layout = commands
        self._command_layout_compact = None
        self._command_layout_mode = None

        self.inspector = PropertyInspector(
            self,
            language,
            damaged_do_channels=self._damaged_do_channels,
        )
        self.details = self.inspector.details
        self.validation = self.inspector.validation
        self.go_to_validation_button = self.inspector.go_to_validation_button
        self._inspector_taken = False
        self._splitter.addWidget(left)
        self._splitter.addWidget(center)
        self._splitter.addWidget(self.inspector)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setStretchFactor(2, 0)
        self._splitter.setSizes([215, 700, 300])
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self._splitter)

        tab_order = (
            self.palette, self.add_block_button, self.point_palette, self.add_point_button,
            self.mode_combo, self.sequence_loop_spin, self.zoom_out_button,
            self.zoom_in_button, self.tree, *self._command_buttons,
            self.points_button, self.do_names_button, self.new_direct_button,
        )
        for current, following in pairwise(tab_order):
            QWidget.setTabOrder(current, following)

        self.tree.blockDropped.connect(self._insert_type)
        self.tree.pointDropped.connect(self._insert_point)
        self.tree.orderChanged.connect(self._sync_from_tree)
        self.tree.currentItemChanged.connect(self._selection_changed)
        self.tree.customContextMenuRequested.connect(self._show_tree_context_menu)
        self.mode_combo.currentIndexChanged.connect(self._execution_mode_changed)
        self.zoom_out_button.clicked.connect(lambda: self._set_sequence_zoom(self._zoom_percent - 10))
        self.zoom_in_button.clicked.connect(lambda: self._set_sequence_zoom(self._zoom_percent + 10))
        self.go_to_validation_button.clicked.connect(self.navigate_to_validation_error)
        self.palette.itemActivated.connect(self._palette_item_activated)
        self.point_palette.itemActivated.connect(lambda _item: self._add_selected_point())
        self.add_block_button.clicked.connect(self._add_selected_block)
        self.add_point_button.clicked.connect(self._add_selected_point)
        self.add_nested.clicked.connect(self._add_nested_block)
        self.edit_button.clicked.connect(self._edit_selected)
        self.duplicate_button.clicked.connect(self._duplicate_selected)
        self.delete_button.clicked.connect(self._delete_selected)
        self.points_button.clicked.connect(self._edit_points)
        self.do_names_button.clicked.connect(self._edit_do_names)
        self.new_direct_button.clicked.connect(self._new_direct_sequence)
        self.sequence_loop_spin.valueChanged.connect(self._sequence_loop_changed)
        self.undo_button.clicked.connect(self.undo_stack.undo)
        self.redo_button.clicked.connect(self.undo_stack.redo)
        self.undo_stack.canUndoChanged.connect(self._update_undo_enabled)
        self.undo_stack.canRedoChanged.connect(self._update_redo_enabled)
        self.inspector.apply_requested.connect(self._apply_inspector_changes)
        self.inspector.revert_requested.connect(self._revert_inspector_changes)
        self.go_to_validation_button.clicked.connect(self.navigate_to_validation_error)
        self.undo_button.setEnabled(False)
        self.redo_button.setEnabled(False)
        self.rebuild()
        self._apply_sequence_zoom()
        self._update_command_layout()
        self._update_tree_columns()

    def set_execution_locked(self, locked: bool):
        """Keep the sequence visible while disabling every editor mutation route."""
        self._execution_locked = bool(locked)
        self.undo_stack.set_execution_locked(self._execution_locked)
        self.tree.set_execution_locked(self._execution_locked)
        self.inspector.set_execution_locked(self._execution_locked)
        # Disabled edit buttons still reserve several rows of vertical space.
        # Hide their shared container so the running and active sequence rows
        # remain readable in a short editor pane.
        self._command_container.setVisible(not self._execution_locked)
        for widget in (
            self.palette,
            self.point_palette,
            self.add_block_button,
            self.add_point_button,
            self.mode_combo,
            self.sequence_loop_spin,
            *self._command_buttons,
            self.points_button,
            self.do_names_button,
            self.new_direct_button,
        ):
            widget.setEnabled(not self._execution_locked)
        self._update_undo_enabled(self.undo_stack.canUndo())
        self._update_redo_enabled(self.undo_stack.canRedo())
        if not self._execution_locked:
            self._selection_changed(self.tree.currentItem(), None)

    def set_damaged_do_channels(self, channels: frozenset[int]):
        """Refresh the view and validation after the app reports channel health."""
        self._damaged_do_channels = normalize_damaged_do_channels(channels)
        self.inspector.set_damaged_do_channels(self._damaged_do_channels)
        self._refresh_validation()

    def _update_undo_enabled(self, can_undo: bool):
        self.undo_button.setEnabled(bool(can_undo) and not self._execution_locked)

    def _update_redo_enabled(self, can_redo: bool):
        self.redo_button.setEnabled(bool(can_redo) and not self._execution_locked)

    def eventFilter(self, watched, event):
        if watched is self._sequence_center and event.type() == QEvent.Type.Resize:
            self._update_command_layout()
            self._update_tree_columns()
        return super().eventFilter(watched, event)

    def _update_command_layout(self):
        """Use icon-only controls in a narrow editor and retain full labels otherwise."""
        if not hasattr(self, "_command_buttons"):
            return
        compact = self._sequence_center.width() < 660
        style = (
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if compact
            else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        for button in self._command_buttons:
            button.setToolButtonStyle(style)
            button.setToolTip(button.accessibleName())

    def _update_tree_columns(self):
        if not hasattr(self, "tree"):
            return
        width = self.tree.viewport().width()
        if width <= 0:
            width = max(0, self._sequence_center.width() - 16)
        self.tree.setColumnWidth(1, min(172, max(100, int(width * 0.38))))
        self.tree.setColumnWidth(3, min(100, max(80, int(width * 0.23))))

    def _set_tree_headers(self):
        self.tree.setHeaderLabels([
            translate("editor.step_column", self.language),
            translate("editor.instruction_column", self.language),
            translate("editor.target_value_column", self.language),
            translate("editor.status_column", self.language),
        ])

    def _update_execution_profile_ui(self) -> None:
        mode = execution_mode(self.document)
        count_mode = uses_count_backend(self.document)
        if mode == "direct_psoc":
            profile = "Encoder counts" if self.language == "en" else "จำนวน Encoder"
            item_text = translate("editor.mode_direct_psoc", self.language) + f" · {profile}"
            selected_index = self.mode_combo.findData("direct_psoc")
            action = translate("button.new_direct_sequence", self.language)
        elif count_mode:
            profile = "Encoder counts" if self.language == "en" else "จำนวน Encoder"
            item_text = translate("editor.mode_codesys", self.language) + f" · {profile}"
            selected_index = self.mode_combo.findData("codesys")
            action = "New CODESYS Count Recipe" if self.language == "en" else "สร้างสูตร CODESYS แบบจำนวน Encoder ใหม่"
        else:
            profile = "Cartesian mm (legacy)" if self.language == "en" else "Cartesian mm (เดิม)"
            item_text = translate("editor.mode_codesys", self.language) + f" · {profile}"
            selected_index = self.mode_combo.findData("codesys")
            action = "New CODESYS Count Recipe" if self.language == "en" else "สร้างสูตร CODESYS แบบจำนวน Encoder ใหม่"
        if selected_index >= 0:
            self.mode_combo.setItemText(selected_index, item_text)
            self.mode_combo.setToolTip(item_text)
            self.mode_combo.setAccessibleName(
                f"{translate('editor.execution_mode', self.language)} · {item_text}"
            )
        self.new_direct_button.setText(action)
        self.new_direct_button.setAccessibleName(action)

    def _tool_button(self, icon_name: str, label_key: str, parent=None) -> QToolButton:
        button = QToolButton(parent or self)
        label = translate(label_key, self.language)
        button.setText(label)
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setIcon(industrial_icon(icon_name))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setAutoRaise(True)
        button.setMinimumHeight(28)
        apply_role(button, "secondary")
        self._localized_controls.append((button, "setText", label_key))
        return button

    def take_inspector_widget(self) -> QWidget:
        """Transfer the one Properties widget to the application shell."""
        if not self._inspector_taken:
            self._splitter.widget(2).setParent(None)
            self._inspector_taken = True
        return self.inspector

    def _set_sequence_zoom(self, percent: int):
        self._zoom_percent = max(70, min(150, int(percent)))
        self._apply_sequence_zoom()

    def set_language(self, language: str):
        """Update translated block captions while preserving block type IDs."""
        self.language = language
        for widget, setter_name, key in self._localized_controls:
            getattr(widget, setter_name)(translate(key, language))
        self.mode_combo.setAccessibleName(translate("editor.execution_mode", language))
        self.mode_combo.setItemText(0, translate("editor.mode_codesys", language))
        self.mode_combo.setItemText(1, translate("editor.mode_direct_psoc", language))
        self.sequence_loop_spin.setSpecialValueText(translate("editor.continuous_loop", language))
        self.direct_physical_checkbox.setAccessibleName(
            translate("editor.direct_physical_enable", language)
        )
        self.palette.set_language(language)
        self.library_tabs.setTabText(0, translate("editor.blocks_tab", language))
        self.library_tabs.setTabText(1, translate("editor.points_tab", language))
        self._set_tree_headers()
        self.rebuild()
        self._update_command_layout()

    def set_payload_estimate_text(self, status: str, details: str = "") -> None:
        self.payload_estimate_label.setText(status)
        self.payload_estimate_label.setAccessibleDescription(status)
        self.payload_estimate_label.setToolTip(details)

    def set_payload_presence_text(self, status: str) -> None:
        if type(status) is not str:
            raise TypeError("payload presence status must be a string")
        self.payload_presence_label.setText(status)
        self.payload_presence_label.setAccessibleName(status)
        self.payload_presence_label.setAccessibleDescription(
            "Logical payload state inferred by Studio; no physical payload sensor is read."
        )

    def _label(self, key: str, parent=None) -> QLabel:
        label = QLabel(translate(key, self.language), parent)
        label.setWordWrap(True)
        self._localized_controls.append((label, "setText", key))
        return label

    def _button(self, key: str, parent=None) -> QPushButton:
        button = QPushButton(translate(key, self.language), parent)
        button.setMinimumHeight(36)
        self._localized_controls.append((button, "setText", key))
        return button

    def _apply_sequence_zoom(self):
        font = QFont(self._tree_base_font)
        base_size = font.pointSizeF() if font.pointSizeF() > 0 else 10.0
        font.setPointSizeF(base_size * self._zoom_percent / 100.0)
        self.tree.setFont(font)
        # Rebuild from the original widget stylesheet so each zoom step keeps
        # the shared table row-height calculation without accumulating rules.
        self.tree.setStyleSheet(self._tree_base_style)
        configure_table(self.tree)
        zoom_style = f"{self.tree.styleSheet()}\nQTreeWidget {{ font-size: {font.pointSizeF():.1f}pt; }}"
        self.tree.setStyleSheet(zoom_style)
        self.tree.setProperty("_industrialAppliedStyleSheet", zoom_style)
        self.zoom_label.setText(f"{self._zoom_percent}%")
        self.zoom_out_button.setEnabled(self._zoom_percent > 70)
        self.zoom_in_button.setEnabled(self._zoom_percent < 150)

    def _node_id_from_error_path(self, path: str) -> str | None:
        normalized = path.replace("[", ".").replace("]", "")
        parts = normalized.split(".")
        if not parts or parts[0] != "blocks":
            return None
        collection = self.document.get("blocks", [])
        node = None
        for part in parts[1:]:
            if part == "children":
                if node is None or node.get("type") != "repeat":
                    return None
                collection = node.get("children", [])
                node = None
            elif part.isdecimal():
                index = int(part)
                if not 0 <= index < len(collection):
                    return None
                node = collection[index]
            else:
                break
        return str(node["id"]) if node is not None else None

    def set_validation_error(self, error: ProgramValidationError):
        self.validation.setText(str(error))
        self.validation.setToolTip(str(error))
        self.validation.setStyleSheet("color: #b42318")
        self._validation_node_id = self._node_id_from_error_path(error.path)
        self.go_to_validation_button.setVisible(self._validation_node_id is not None)

    def _set_validation_summary(self, errors: list[str]):
        full_text = "\n".join(errors)
        summary = errors[0]
        if len(errors) > 1:
            summary += f" (+ {len(errors) - 1} more)"
        self.validation.setText(summary)
        self.validation.setToolTip(full_text)
        self.validation.setStyleSheet("color: #b42318")
        self._validation_node_id = None
        self.go_to_validation_button.setVisible(False)

    def navigate_to_validation_error(self):
        item = self._items_by_id.get(self._validation_node_id or "")
        if item is None:
            return
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)

    def _clear_validation_error(self):
        self.validation.setText(translate("editor.valid", self.language))
        self.validation.setToolTip("")
        self.validation.setStyleSheet("color: #14845b")
        self._validation_node_id = None
        self.go_to_validation_button.setVisible(False)

    @property
    def execution_mode(self) -> str:
        """Effective selected mode; legacy documents default to CodeSys."""
        return execution_mode(self.document)

    def _execution_mode_changed(self, _index: int):
        if self._execution_locked:
            self._restore_execution_mode_control()
            return
        selected_mode = self.mode_combo.currentData()
        if selected_mode not in ("codesys", "direct_psoc"):
            self._refresh_validation()
            return
        if selected_mode == execution_mode(self.document):
            self._refresh_validation()
            return
        previous_mode = execution_mode(self.document)
        self.document["execution_mode"] = selected_mode
        if selected_mode == "codesys" and previous_mode == "direct_psoc":
            # Switching from Direct explicitly opts this unchanged sequence into CODESYS count execution.
            self.document["codesys_execution"] = "encoder_counts"
        elif selected_mode == "direct_psoc":
            self.document.pop("codesys_execution", None)
        self._changed()

    def _sequence_loop_changed(self, count: int):
        if self._execution_locked:
            self.sequence_loop_spin.blockSignals(True)
            self.sequence_loop_spin.setValue(
                int(self.document.get("sequence_loop_count", 1))
            )
            self.sequence_loop_spin.blockSignals(False)
            return
        if count == int(self.document.get("sequence_loop_count", 1)):
            return
        count = int(count)
        self.document["sequence_loop_count"] = count
        self._changed()

    def _palette_item_activated(self, item: QListWidgetItem):
        if self._execution_locked or item is None:
            return
        kind = str(item.data(Qt.ItemDataRole.UserRole))
        if kind == "sequence_loop":
            self.sequence_loop_spin.setFocus()
            self.sequence_loop_spin.selectAll()
            return
        parent_id, row = self._insertion_location()
        self._insert_type(kind, parent_id, row)

    def _direct_physical_execution_changed(self, enabled: bool):
        """Retained for compatibility; execution consent is collected at Run."""
        self.direct_physical_checkbox.blockSignals(True)
        self.direct_physical_checkbox.setChecked(
            execution_mode(self.document) == "direct_psoc"
            and not bool(self.document["simulation_only"])
        )
        self.direct_physical_checkbox.blockSignals(False)

    def _restore_execution_mode_control(self):
        mode_index = self.mode_combo.findData(execution_mode(self.document))
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 0)
        self.mode_combo.blockSignals(False)

    def _refresh_validation(self):
        try:
            validate_project(self.document)
        except ProgramValidationError as exc:
            self.set_validation_error(exc)
            return

        mode_document = self.document
        if execution_mode(self.document) == "direct_psoc":
            # Physical consent is collected at Run and applied to a worker copy.
            mode_document = deepcopy(self.document)
            mode_document["simulation_only"] = False
        errors = validate_execution_mode(
            mode_document,
            damaged_do_channels=self._damaged_do_channels,
            allow_hosted_codesys_count_payload_estimate=True,
        )
        if errors:
            self._set_validation_summary(errors)
        elif execution_mode(self.document) == "direct_psoc":
            self.validation.setText(translate("editor.valid.direct_psoc", self.language))
            self.validation.setToolTip("")
            self.validation.setStyleSheet("color: #14845b")
            self._validation_node_id = None
            self.go_to_validation_button.setVisible(False)
        else:
            self._clear_validation_error()

    def set_document(self, document: dict):
        if self._execution_locked:
            return
        self.document = document
        self._revision_counter = int(document["revision"])
        self._history_current = deepcopy(document)
        self.undo_stack.clear()
        self.rebuild()

    def add_taught_point(self, point: dict):
        """Add an already-validated read-only teach point as an undoable edit."""
        if self._execution_locked:
            return
        if any(existing["id"] == point["id"] for existing in self.document["points"]):
            raise ValueError(f"Point ID already exists: {point['id']}")
        self.document["points"].append(deepcopy(point))
        self._changed()

    def remove_taught_point(self, point_id: str) -> bool:
        """Remove an unused point through the Sequence undo history."""
        if self._execution_locked or any(
            node.get("point_id") == point_id for node in _node_map(self.document["blocks"]).values()
        ):
            return False
        points = self.document["points"]
        remaining = [point for point in points if point["id"] != point_id]
        if len(remaining) == len(points):
            return False
        self.document["points"] = remaining
        self._changed()
        return True

    def rebuild(self):
        selected = self.tree.currentItem()
        self._rebuild_selection_id = (
            str(selected.data(0, Qt.ItemDataRole.UserRole)) if selected is not None else None
        )
        self._by_id = _node_map(self.document["blocks"])
        self._items_by_id = {}
        mode_index = self.mode_combo.findData(execution_mode(self.document))
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(mode_index if mode_index >= 0 else 0)
        self.mode_combo.blockSignals(False)
        direct_mode = execution_mode(self.document) == "direct_psoc"
        count_mode = uses_count_backend(self.document)
        self.palette.set_mode("direct_psoc" if direct_mode else "codesys")
        self.sequence_loop_label.setVisible(True)
        self.sequence_loop_spin.blockSignals(True)
        self.sequence_loop_spin.setRange(0 if count_mode else 1, 1000)
        self.sequence_loop_spin.setSpecialValueText(
            translate("editor.continuous_loop", self.language) if count_mode else ""
        )
        self.sequence_loop_spin.setValue(int(self.document.get("sequence_loop_count", 1)))
        self.sequence_loop_spin.blockSignals(False)
        self.sequence_loop_spin.setVisible(True)
        loop_label = translate("property.loop_count", self.language)
        if count_mode:
            self.sequence_loop_note.setText(
                translate("editor.sequence_loop_note", self.language)
            )
        else:
            loop_label = loop_label.split(" (", 1)[0] + " (1–1000)"
            self.sequence_loop_note.setText(
                "Run the complete sequence 1–1000 times."
                if self.language == "en"
                else "ทำซ้ำลำดับทั้งหมด 1–1000 รอบ"
            )
        self.sequence_loop_label.setText(loop_label)
        self.sequence_loop_note.setVisible(True)
        self.points_button.setVisible(not count_mode)
        self.do_names_button.setVisible(count_mode)
        self.sequence_heading.setText(
            translate("editor.sequence.direct" if count_mode else "editor.sequence", self.language)
        )
        self.points_heading.setText(
            translate("editor.points.direct" if count_mode else "editor.points", self.language)
        )
        self.add_nested.setText(
            translate("button.add_nested.direct" if count_mode else "button.add_nested", self.language)
        )
        self.direct_physical_checkbox.setVisible(False)
        self.direct_physical_checkbox.blockSignals(True)
        self.direct_physical_checkbox.setChecked(
            direct_mode and not bool(self.document["simulation_only"])
        )
        self.direct_physical_checkbox.blockSignals(False)
        self.point_palette.set_points(
            self.document["points"],
            count_mode=count_mode,
            language=self.language,
        )
        usable_points = any(
            "encoder_counts" in point if count_mode else "pose_mm" in point
            for point in self.document["points"]
        )
        self._update_execution_profile_ui()
        self.empty_points_label.setVisible(not usable_points)
        self.tree.blockSignals(True)
        self.tree.clear()
        for step_index, node in enumerate(self.document["blocks"], start=1):
            self._add_tree_item(None, node, str(step_index))
        previous_id = getattr(self, "_rebuild_selection_id", None)
        if previous_id in self._items_by_id:
            self.tree.setCurrentItem(self._items_by_id[previous_id])
        self.tree.blockSignals(False)
        self._rebuild_selection_id = None
        self._selection_changed(self.tree.currentItem(), None)
        self._apply_active_highlight()
        self._refresh_validation()

    def _add_tree_item(self, parent: QTreeWidgetItem | None, node: dict, step: str = ""):
        item = QTreeWidgetItem([
            step,
            self._instruction_text(node),
            self._target_value_text(node),
            "",
        ])
        item.setData(0, Qt.ItemDataRole.UserRole, node["id"])
        item.setData(0, Qt.ItemDataRole.UserRole + 1, node["type"])
        item.setData(0, Qt.ItemDataRole.UserRole + 3, step)
        self._items_by_id[node["id"]] = item
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled)
        if node["type"] == "repeat":
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDropEnabled)
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        for child_index, child in enumerate(node.get("children", []), start=1):
            self._add_tree_item(item, child, f"{step}.{child_index}")
        item.setExpanded(True)

    def _instruction_text(self, node: dict) -> str:
        if node["type"] == "move_point" and node.get("axes") == "xy":
            return translate("palette.move_xy_counts", self.language)
        return block_type_label(node["type"], self.language)

    def _target_value_text(self, node: dict) -> str:
        kind = node["type"]
        if kind == "move_point":
            point = next(
                (point for point in self.document["points"] if point["id"] == node["point_id"]),
                None,
            )
            return (
                f"{point['name']} · {node.get('axes', 'xyz').upper()} · {node['speed_rpm']} RPM"
                if point is not None
                else translate("editor.missing_point", self.language)
            )
        if kind == "move_z":
            return f"Z {node['z_mm']:.3f} mm · {node['speed_rpm']} RPM"
        if kind in ("move_xy_counts", "move_z_counts", "move_xyz_counts"):
            point = next(
                (point for point in self.document["points"] if point["id"] == node["point_id"]),
                None,
            )
            counts = None if point is None else point.get("encoder_counts")
            if counts is None:
                return translate("editor.missing_point", self.language)
            if kind == "move_xy_counts":
                axes = f"J1 {counts[0]} · J2 {counts[1]} counts"
            elif kind == "move_z_counts":
                axes = f"J3 {counts[2]} counts"
            else:
                axes = f"J1 {counts[0]} · J2 {counts[1]} · J3 {counts[2]} counts"
            return f"{point['name']} · {axes} · {node['speed_rpm']} RPM"
        if kind == "vacuum":
            tool = next(
                (tool["name"] for tool in self.document["tools"] if tool["id"] == node["tool_id"]),
                translate("editor.missing_point", self.language),
            )
            return f"{tool} · {'ON' if node['enabled'] else 'OFF'}"
        if kind == "vacuum_cycle":
            action = translate(f"option.vacuum_cycle.{node['action']}", self.language)
            return f"{action} · {node['suction_ms']} ms"
        if kind == "set_do":
            value = translate("palette.set_do_on" if node["value"] else "palette.set_do_off", self.language)
            return f"{format_do_channel(node['channel'], do_names_for_display(self.document))} · {value}"
        if kind == "set_do_group":
            names = do_names_for_display(self.document)
            channels = ", ".join(
                format_do_channel(channel, names)
                for channel in node["channels"]
            )
            value = translate("palette.set_do_on" if node["value"] else "palette.set_do_off", self.language)
            return f"{channels} · {value}"
        if kind == "set_ao":
            return f"AO{node['channel']} · {node['value']}"
        if kind == "wait_time":
            return f"{node['duration_ms']} ms"
        if kind == "wait_di":
            level = "1" if node["expected"] else "0"
            return f"DI{node['channel']} = {level} · {node['stable_ms']} ms stable"
        if kind == "payload_tag":
            phase = translate(f"payload_tag.phase.{node['phase']}", self.language)
            mass = (
                f"{node['mass_g']:.3f} g"
                if node["mass_known"]
                else translate("payload_tag.mass_unknown", self.language)
            )
            return f"{phase} · {mass}"
        if kind == "repeat":
            return f"×{node['count']} · {len(node['children'])} blocks"
        return ""

    def set_active_node(self, node_id: str | None, occurrence: int = 0):
        """Highlight a compiler-mapped source block without changing the draft."""
        if node_id == self._active_node_id and occurrence == self._active_occurrence:
            return
        self._active_node_id = node_id
        self._active_occurrence = max(0, int(occurrence))
        self._apply_active_highlight()
        active_item = self._items_by_id.get(node_id) if node_id else None
        if active_item is not None:
            self.tree.scrollToItem(active_item)

    def set_live_active_node(
        self,
        node_id: str | None,
        occurrence: int = 0,
        run_id: int = 0,
        *,
        completed: bool = False,
    ):
        """Show an exact-image PLC active or last-completed block."""
        occurrence = max(0, int(occurrence))
        run_id = max(0, int(run_id))
        completed = bool(completed and node_id)
        if (node_id, occurrence, run_id, completed) == (
            self._live_node_id, self._live_occurrence, self._live_run_id, self._live_completed
        ):
            return
        self._live_node_id = node_id
        self._live_occurrence = occurrence
        self._live_run_id = run_id if node_id else 0
        self._live_completed = completed
        self._apply_active_highlight()
        active_item = self._items_by_id.get(node_id) if node_id else None
        if active_item is not None:
            self.tree.scrollToItem(active_item)

    def set_direct_active_node(
        self,
        node_id: str | None,
        occurrence: int = 0,
        *,
        completed: bool = False,
    ):
        """Show Direct PSoC progress without presenting it as PLC status."""
        occurrence = max(0, int(occurrence))
        completed = bool(completed and node_id)
        if (
            (node_id, occurrence, completed)
            == (self._direct_node_id, self._direct_occurrence, self._direct_completed)
            and self._active_node_id is None
            and self._live_node_id is None
        ):
            return
        self._direct_node_id = node_id
        self._direct_occurrence = occurrence if node_id else 0
        self._direct_completed = completed
        self._active_node_id = None
        self._live_node_id = None
        self._live_occurrence = 0
        self._live_run_id = 0
        self._live_completed = False
        self._apply_active_highlight()
        active_item = self._items_by_id.get(node_id) if node_id else None
        if active_item is not None:
            self.tree.scrollToItem(active_item)

    def _apply_active_highlight(self):
        for node_id, item in self._items_by_id.items():
            node = self._by_id[node_id]
            simulated = node_id == self._active_node_id
            live = node_id == self._live_node_id
            direct = node_id == self._direct_node_id
            markers = []
            if simulated:
                markers.append("▶ SIM")
            if live:
                markers.append("✓ PLC DONE" if self._live_completed else "● PLC")
            if direct:
                markers.append("✓ DIRECT DONE" if self._direct_completed else "● DIRECT")
            step = str(item.data(0, Qt.ItemDataRole.UserRole + 3) or "")
            if markers:
                step = f"{' / '.join(markers)} · {step}"
                if simulated and self._active_occurrence:
                    step += f" · SIM occurrence {self._active_occurrence}"
                if live:
                    step += (
                        f" · completed run {self._live_run_id}"
                        if self._live_completed else f" · run {self._live_run_id}"
                    )
                    if self._live_occurrence:
                        occurrence_label = "completed" if self._live_completed else "PLC"
                        step += f" · {occurrence_label} occurrence {self._live_occurrence}"
            if direct and self._direct_occurrence:
                step += f" · DIRECT occurrence {self._direct_occurrence}"
            item.setText(0, step)
            item.setToolTip(0, step)
            actual_completed = bool((live and self._live_completed) or (direct and self._direct_completed))
            running = bool((simulated or live or direct) and not actual_completed)
            item.setText(3, translate(
                "editor.status_completed" if actual_completed else "editor.running_status",
                self.language,
            ) if actual_completed or running else "")
            item.setData(0, Qt.ItemDataRole.UserRole + 2, running)
            if running:
                background = QColor(COLORS["running"])
                foreground = QColor(COLORS["text"])
            elif actual_completed:
                background = QColor("#EAF2EC")
                foreground = QColor(COLORS["text"])
            else:
                background = QBrush()
                foreground = QBrush()
            for column in range(4):
                item.setBackground(column, QBrush(background) if isinstance(background, QColor) else background)
                item.setForeground(column, QBrush(foreground) if isinstance(foreground, QColor) else foreground)
            font = self.tree.font()
            font.setBold(running or actual_completed)
            for column in range(4):
                item.setFont(column, font)

    def _summary(self, node: dict) -> str:
        kind = node["type"]
        label = block_type_label(kind, self.language)
        if kind == "move_point":
            point = next((point["name"] for point in self.document["points"] if point["id"] == node["point_id"]), "Missing point")
            if node["axes"] == "xy":
                label = translate("palette.move_xy_counts", self.language)
                return f"↗  {label} · {point} · XY pose (mm) · {node['speed_rpm']} RPM"
            return f"↗  {label} · {point} · XYZ · {node['speed_rpm']} RPM"
        if kind == "move_z":
            return f"↕  {label} · Z {node['z_mm']:.3f} mm · {node['speed_rpm']} RPM"
        if kind in ("move_xy_counts", "move_z_counts", "move_xyz_counts"):
            point = next(
                (point for point in self.document["points"] if point["id"] == node["point_id"]),
                None,
            )
            if point is None or "encoder_counts" not in point:
                return f"↕  {label} · Missing taught point"
            counts = point["encoder_counts"]
            if kind == "move_xy_counts":
                label = translate("palette.move_xy_counts", self.language)
                return (
                    f"↗  {label} · {point['name']} · J1 {counts[0]} · J2 {counts[1]} counts · "
                    f"{node['speed_rpm']} RPM"
                )
            if kind == "move_xyz_counts":
                label = translate("palette.move_xyz_counts", self.language)
                return (
                    f"↗  {label} · {point['name']} · J1 {counts[0]} · J2 {counts[1]} · "
                    f"J3 {counts[2]} counts · {node['speed_rpm']} RPM"
                )
            label = translate("palette.move_z_counts", self.language)
            return (
                f"↕  {label} · {point['name']} · J3 {counts[2]} counts · "
                f"{node['speed_rpm']} RPM"
            )
        if kind == "vacuum":
            tool = next((tool["name"] for tool in self.document["tools"] if tool["id"] == node["tool_id"]), "Missing tool")
            return f"◉  {tool} · {'ON' if node['enabled'] else 'OFF'}"
        if kind == "vacuum_cycle":
            action = translate(f"option.vacuum_cycle.{node['action']}", self.language)
            dwell = (
                f" · {node['suction_ms']} ms settle"
                if node["action"] == "suction" and self.language == "en"
                else f" · รอ {node['suction_ms']} ms"
                if node["action"] == "suction"
                else ""
            )
            return f"◉  {label} · {action}{dwell}"
        if kind == "set_do":
            action = translate(
                "palette.set_do_on" if node["value"] else "palette.set_do_off",
                self.language,
            )
            return f"▣  {action} · {format_do_channel(node['channel'], do_names_for_display(self.document))}"
        if kind == "set_do_group":
            names = do_names_for_display(self.document)
            outputs = ", ".join(
                format_do_channel(channel, names)
                for channel in node["channels"]
            )
            action = translate(
                "palette.set_do_on" if node["value"] else "palette.set_do_off",
                self.language,
            )
            return f"▣  {action} · {outputs}"
        if kind == "set_ao":
            return f"◉  AO{node['channel']} ← {node['value']}"
        if kind == "wait_time":
            return f"◷  {translate('palette.delay', self.language)} · {node['duration_ms']} ms"
        if kind == "wait_di":
            return f"⇥  Wait DI{node['channel']} = {int(node['expected'])} · stable {node['stable_ms']} ms"
        if kind == "payload_tag":
            phase = translate(f"payload_tag.phase.{node['phase']}", self.language)
            mass = (
                f"{node['mass_g']:.3f} g"
                if node["mass_known"]
                else translate("payload_tag.mass_unknown", self.language)
            )
            return f"⚑  {label} · {phase} · {mass}"
        repeat_label = translate("palette.for_loop", self.language)
        return f"⤵  {repeat_label} ×{node['count']} · {len(node['children'])} blocks"

    def _insert_type(self, kind: str, parent_id, row: int):
        if self._execution_locked:
            return
        if kind == "sequence_loop":
            self.sequence_loop_spin.setFocus()
            return
        if kind not in set(TYPE_LABELS) | set(DIRECT_PALETTE_TYPES):
            return
        if kind == "payload_tag" and execution_mode(self.document) != "direct_psoc":
            return
        if parent_id is None:
            collection = self.document["blocks"]
        else:
            parent = self._by_id.get(parent_id)
            if not parent or parent["type"] != "repeat":
                self.validation.setText(translate("editor.error.nest_repeat", self.language))
                return
            collection = parent["children"]
        node = self._new_node(kind)
        if node is None:
            return
        collection.insert(max(0, min(row, len(collection))), node)
        self._changed()

    def _insert_point(self, point_id: str, parent_id, row: int):
        if self._execution_locked:
            return
        point = next((point for point in self.document["points"] if point["id"] == point_id), None)
        if point is None:
            self.validation.setText(translate("editor.error.point_missing", self.language))
            return
        count_mode = uses_count_backend(self.document)
        if count_mode and "encoder_counts" not in point:
            self.validation.setText(translate("editor.error.need_taught_point", self.language))
            return
        if not count_mode and "pose_mm" not in point:
            self.validation.setText(translate("editor.error.point_counts_not_cartesian", self.language))
            return
        if parent_id is None:
            collection = self.document["blocks"]
        else:
            parent = self._by_id.get(parent_id)
            if not parent or parent["type"] != "repeat":
                self.validation.setText(translate("editor.error.point_nest_repeat", self.language))
                return
            collection = parent["children"]
        if count_mode:
            node = self._new_node("move_xy_counts")
            if node is None:
                return
            node["point_id"] = point_id
        else:
            node = self._new_node("move_point")
            node["point_id"] = point_id
            node["axes"] = "xy"
        collection.insert(max(0, min(row, len(collection))), node)
        self._changed()

    def _new_node(self, kind: str) -> dict | None:
        if self._execution_locked:
            return None
        count_mode = uses_count_backend(self.document)
        node_id = uuid.uuid4().hex[:12]
        if kind == "payload_tag":
            return None
        if kind in ("set_do_on", "set_do_off"):
            if not count_mode:
                return {
                    "id": node_id,
                    "type": "set_do",
                    "channel": 1,
                    "value": kind == "set_do_on",
                    "timeout_ms": 2000,
                }
            available = next(
                (
                    channel
                    for channel in sorted(PHYSICAL_DO_CHANNELS)
                    if channel not in self._damaged_do_channels
                ),
                None,
            )
            if available is None:
                blocker = _do_health_text("no_healthy_channels", self.language)
                self.validation.setText(blocker)
                self.validation.setToolTip(blocker)
                self.validation.setStyleSheet(f"color: {COLORS['fault']}")
                self.validation.setVisible(True)
                self.go_to_validation_button.setVisible(False)
                return None
            return {
                "id": node_id,
                "type": "set_do_group",
                "channels": [available],
                "value": kind == "set_do_on",
                "timeout_ms": 2000,
            }
        codesys_xy_alias = kind == "move_xy_counts" and not count_mode
        if kind == "move_xyz_counts" and not count_mode:
            self.validation.setText(
                translate("editor.error.xyz_counts_requires_count_mode", self.language)
            )
            return None
        if kind == "move_xy_counts" and not count_mode:
            kind = "move_point"
        elif kind == "move_z_counts" and not count_mode:
            kind = "move_z"
        if kind in ("move_xy_counts", "move_z_counts", "move_xyz_counts"):
            point = next(
                (point for point in self.document["points"] if "encoder_counts" in point),
                None,
            )
            if point is None:
                self.validation.setText(translate("editor.error.need_taught_point", self.language))
                return None
            return {
                "id": node_id,
                "type": kind,
                "point_id": point["id"],
                "speed_rpm": DEFAULT_MOTION_SPEED_RPM,
                "acceleration": 100,
                "timeout_ms": 60000,
            }
        if kind == "move_point":
            point = next(
                (point for point in self.document["points"] if "pose_mm" in point),
                None,
            )
            if point is None and self.document["points"]:
                self.validation.setText(
                    translate("editor.error.point_counts_not_cartesian", self.language)
                )
                return None
            if point is None:
                point_id = uuid.uuid4().hex[:12]
                point = {
                    "id": point_id, "name": "Simulation Point",
                    "pose_mm": {"x": 0.0, "y": 0.0, "z": 0.0},
                    "provenance": {"source": "simulation", "calibration_fingerprint": None},
                }
                self.document["points"].append(point)
            return {"id": node_id, "type": kind, "point_id": point["id"], "axes": "xy" if codesys_xy_alias else "xyz", "speed_rpm": DEFAULT_MOTION_SPEED_RPM, "acceleration": 100, "elbow": "auto", "timeout_ms": 60000}
        if kind == "move_z":
            return {"id": node_id, "type": kind, "z_mm": 0.0, "speed_rpm": DEFAULT_MOTION_SPEED_RPM, "acceleration": 100, "timeout_ms": 60000}
        if kind == "vacuum":
            if not self.document["tools"]:
                tool_id = uuid.uuid4().hex[:12]
                self.document["tools"].append({"id": tool_id, "name": "Simulation Vacuum", "type": "vacuum", "do_channel": 1, "on_level": True, "vacuum_ok_di": None, "vacuum_ok_level": True, "fault_output_policy": "hold_last"})
            return {"id": node_id, "type": kind, "tool_id": self.document["tools"][0]["id"], "enabled": True, "timeout_ms": 2000}
        if kind == "vacuum_cycle":
            return {"id": node_id, "type": kind, "action": "suction", "suction_ms": 300}
        if kind == "set_do":
            return {"id": node_id, "type": kind, "channel": 1, "value": True, "timeout_ms": 2000}
        if kind == "set_ao":
            return {"id": node_id, "type": kind, "channel": 1, "value": 0, "timeout_ms": 2000}
        if kind == "wait_time":
            return {"id": node_id, "type": kind, "duration_ms": 250}
        if kind == "wait_di":
            return {"id": node_id, "type": kind, "channel": 1, "expected": True, "stable_ms": 0, "timeout_ms": 5000}
        return {"id": node_id, "type": kind, "count": 2, "children": [{"id": uuid.uuid4().hex[:12], "type": "wait_time", "duration_ms": 250}]}

    def _add_nested_block(self):
        if self._execution_locked:
            return
        item = self.tree.currentItem()
        if item is None or item.data(0, Qt.ItemDataRole.UserRole + 1) != "repeat":
            self.validation.setText(translate("editor.error.select_repeat", self.language))
            return
        row = item.childCount()
        self._insert_type("wait_time", str(item.data(0, Qt.ItemDataRole.UserRole)), row)

    def _insertion_location(self) -> tuple[str | None, int]:
        item = self.tree.currentItem()
        if item is None:
            return None, self.tree.topLevelItemCount()
        if item.data(0, Qt.ItemDataRole.UserRole + 1) == "repeat":
            return str(item.data(0, Qt.ItemDataRole.UserRole)), item.childCount()
        parent = item.parent()
        siblings = self.tree.topLevelItemCount() if parent is None else parent.childCount()
        row = self.tree.indexOfTopLevelItem(item) if parent is None else parent.indexOfChild(item)
        parent_id = None if parent is None else str(parent.data(0, Qt.ItemDataRole.UserRole))
        return parent_id, min(siblings, row + 1)

    def _add_selected_block(self):
        if self._execution_locked:
            return
        selected = self.palette.currentItem()
        if selected is None:
            return
        parent_id, row = self._insertion_location()
        self._insert_type(str(selected.data(Qt.ItemDataRole.UserRole)), parent_id, row)

    def _add_selected_point(self):
        if self._execution_locked:
            return
        selected = self.point_palette.currentItem()
        if selected is None:
            return
        parent_id, row = self._insertion_location()
        self._insert_point(str(selected.data(Qt.ItemDataRole.UserRole)), parent_id, row)

    def _show_tree_context_menu(self, position):
        if self._execution_locked:
            return
        item = self.tree.itemAt(position)
        if item is not None and item is not self.tree.currentItem():
            self.tree.setCurrentItem(item)
        selected = self.tree.currentItem()
        menu = QMenu(self.tree)
        properties = menu.addAction(
            industrial_icon("properties"), translate("button.edit_properties", self.language)
        )
        properties.setEnabled(selected is not None)
        properties.triggered.connect(self._edit_selected)
        menu.addSeparator()
        add_nested = menu.addAction(
            industrial_icon("add"), translate(
                "button.add_nested.direct" if uses_count_backend(self.document)
                else "button.add_nested",
                self.language,
            )
        )
        add_nested.setEnabled(
            selected is not None
            and selected.data(0, Qt.ItemDataRole.UserRole + 1) == "repeat"
            and not self._execution_locked
        )
        add_nested.triggered.connect(self._add_nested_block)
        duplicate = menu.addAction(
            industrial_icon("duplicate"), translate("button.duplicate", self.language)
        )
        duplicate.setEnabled(selected is not None and not self._execution_locked)
        duplicate.triggered.connect(self._duplicate_selected)
        delete = menu.addAction(
            industrial_icon("delete"), translate("button.delete", self.language)
        )
        delete.setEnabled(selected is not None and not self._execution_locked)
        delete.triggered.connect(self._delete_selected)
        menu.addSeparator()
        undo = menu.addAction(industrial_icon("undo"), translate("button.undo", self.language))
        undo.setEnabled(self.undo_stack.canUndo() and not self._execution_locked)
        undo.triggered.connect(self.undo_stack.undo)
        redo = menu.addAction(industrial_icon("redo"), translate("button.redo", self.language))
        redo.setEnabled(self.undo_stack.canRedo() and not self._execution_locked)
        redo.triggered.connect(self.undo_stack.redo)
        menu.exec(self.tree.viewport().mapToGlobal(position))

    def _edit_selected(self):
        if self.tree.currentItem() is None:
            return
        self.inspector_requested.emit()
        self.inspector.show()
        self.inspector.setFocus(Qt.FocusReason.OtherFocusReason)

    def _apply_inspector_changes(self, updated_node: dict | None = None) -> bool:
        if self._execution_locked or not updated_node:
            return False
        node_id = str(updated_node.get("id", ""))
        current = self._by_id.get(node_id)
        if current is None or updated_node.get("type") != current.get("type"):
            self._revert_inspector_changes()
            return False
        replacement = deepcopy(current)
        replacement.update(deepcopy(updated_node))
        if (
            current.get("type") == "move_z_counts"
            and execution_mode(self.document) == "direct_psoc"
        ):
            # PropertyDialog.apply() omits disabled optional payload fields.
            # Remove them explicitly because the inspector update is otherwise
            # merged over the old node and would restore the previous value.
            for optional_field in ("payload_capture", "payload_estimate"):
                if optional_field not in updated_node:
                    replacement.pop(optional_field, None)
        if replacement == current:
            self.inspector.set_node(current, self.document, self.language)
            return False
        current.clear()
        current.update(replacement)
        self._changed()
        return True

    def _revert_inspector_changes(self):
        if self._execution_locked:
            return
        node = self._by_id.get(self.inspector.node_id or "")
        self.inspector.revert_to_node(node, self.document, self.language)

    def _confirm_dirty_selection_change(self) -> str:
        box = QMessageBox(QMessageBox.Icon.Question, "", "", QMessageBox.StandardButton.NoButton, self)
        box.setWindowTitle(translate("editor.selected_block", self.language))
        box.setText(translate("editor.inspector_dirty_prompt", self.language))
        apply_button = box.addButton(
            translate("button.apply_changes", self.language), QMessageBox.ButtonRole.AcceptRole
        )
        discard_button = box.addButton(
            translate("button.discard_changes", self.language), QMessageBox.ButtonRole.DestructiveRole
        )
        keep_button = box.addButton(
            translate("button.keep_editing", self.language), QMessageBox.ButtonRole.RejectRole
        )
        box.setDefaultButton(keep_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is apply_button:
            return "apply"
        if clicked is discard_button:
            return "discard"
        return "keep"

    def _edit_points(self):
        if self._execution_locked:
            return
        dialog = PointLibraryDialog(self.document["points"], self.document["blocks"], self, self.language)
        if dialog.exec() == QDialog.DialogCode.Accepted and not self._execution_locked:
            self.document["points"] = dialog.points
            self._changed()

    def _edit_do_names(self):
        if self._execution_locked:
            return
        dialog = NamedOutputsDialog(self.document.get("do_names", {}), self, self.language)
        if dialog.exec() != QDialog.DialogCode.Accepted or self._execution_locked:
            return
        names = dialog.names()
        if names == self.document.get("do_names", {}):
            return
        if names:
            self.document["do_names"] = names
        else:
            self.document.pop("do_names", None)
        self._changed()

    def _new_direct_sequence(self):
        if self._execution_locked:
            return
        codesys_counts = execution_mode(self.document) == "codesys"
        title = (
            "Replace with CODESYS encoder-count recipe?"
            if codesys_counts else translate("dialog.new_direct_sequence.title", self.language)
        )
        message = (
            "This replaces the current draft with a simulation-only CODESYS encoder-count example. Existing Cartesian points are not converted. Undo restores the previous draft."
            if codesys_counts else translate("dialog.new_direct_sequence.message", self.language)
        )
        if codesys_counts and self.language == "th":
            title = "แทนที่ด้วยสูตร CODESYS แบบจำนวน Encoder หรือไม่?"
            message = "จะแทนที่ฉบับร่างปัจจุบันด้วยตัวอย่าง CODESYS แบบจำนวน Encoder สำหรับจำลอง จุด Cartesian เดิมจะไม่ถูกแปลง เลิกทำเพื่อคืนฉบับร่างก่อนหน้า"
        answer = QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes or self._execution_locked:
            return
        on_id, delay_id, off_id, repeat_id = [uuid.uuid4().hex[:12] for _ in range(4)]
        starter = deepcopy(self.document)
        starter.update({
            "execution_mode": "codesys" if codesys_counts else "direct_psoc",
            "simulation_only": True,
            "machine_binding": None,
            "sequence_loop_count": 1,
            "points": [],
            "tools": [],
            "blocks": [{
                "id": repeat_id,
                "type": "repeat",
                "count": 3,
                "children": [
                    {
                        "id": on_id,
                        "type": "set_do_group",
                        "channels": [1],
                        "value": True,
                        "timeout_ms": 2000,
                    },
                    {"id": delay_id, "type": "wait_time", "duration_ms": 500},
                    {
                        "id": off_id,
                        "type": "set_do_group",
                        "channels": [1],
                        "value": False,
                        "timeout_ms": 2000,
                    },
                ],
            }],
        })
        if codesys_counts:
            starter["codesys_execution"] = "encoder_counts"
        else:
            starter.pop("codesys_execution", None)
        starter.pop("do_names", None)
        self.document = starter
        self._changed()

    def _selected_node(self):
        item = self.tree.currentItem()
        return None if item is None else self._by_id.get(str(item.data(0, Qt.ItemDataRole.UserRole)))

    def _duplicate_selected(self):
        if self._execution_locked:
            return
        node = self._selected_node()
        item = self.tree.currentItem()
        if node is None or item is None:
            return
        duplicate = deepcopy(node)

        def renew(source):
            source["id"] = uuid.uuid4().hex[:12]
            if source["type"] == "repeat":
                for child in source["children"]:
                    renew(child)

        renew(duplicate)
        parent_item = item.parent()
        if parent_item is None:
            collection = self.document["blocks"]
        else:
            collection = self._by_id[str(parent_item.data(0, Qt.ItemDataRole.UserRole))]["children"]
        collection.insert(collection.index(node) + 1, duplicate)
        self._changed()

    def _delete_selected(self):
        if self._execution_locked:
            return
        node = self._selected_node()
        item = self.tree.currentItem()
        if node is None or item is None:
            return
        parent_item = item.parent()
        collection = self.document["blocks"] if parent_item is None else self._by_id[str(parent_item.data(0, Qt.ItemDataRole.UserRole))]["children"]
        collection.remove(node)
        if not self.document["blocks"]:
            self.document["blocks"].append({"id": uuid.uuid4().hex[:12], "type": "wait_time", "duration_ms": 100})
        self._changed()

    def _sync_from_tree(self):
        if self._execution_locked:
            self.rebuild()
            return
        by_id = self._by_id

        def collect(parent):
            count = self.tree.topLevelItemCount() if parent is None else parent.childCount()
            result = []
            for index in range(count):
                item = self.tree.topLevelItem(index) if parent is None else parent.child(index)
                node = by_id.get(str(item.data(0, Qt.ItemDataRole.UserRole)))
                if node is None:
                    continue
                node = dict(node)
                if node["type"] == "repeat":
                    node["children"] = collect(item)
                result.append(node)
            return result

        self.document["blocks"] = collect(None)
        self._changed()

    def _changed(self):
        if self._execution_locked:
            self.document = deepcopy(self._history_current)
            self.rebuild()
            return
        selected = self.tree.currentItem()
        self._rebuild_selection_id = (
            str(selected.data(0, Qt.ItemDataRole.UserRole)) if selected is not None else None
        )
        before = deepcopy(self._history_current)
        self._revision_counter = max(self._revision_counter, int(before["revision"])) + 1
        self.document["revision"] = self._revision_counter
        after = deepcopy(self.document)
        self.undo_stack.push(_DocumentSnapshotCommand(self, before, after))

    def _restore_snapshot(self, snapshot: dict, *, bump_revision: bool):
        if self._execution_locked:
            return
        if bump_revision:
            self._revision_counter += 1
        else:
            self._revision_counter = max(self._revision_counter, int(snapshot["revision"]))
        self.document = deepcopy(snapshot)
        self.document["revision"] = self._revision_counter
        self._history_current = deepcopy(self.document)
        self.rebuild()
        self.documentChanged.emit()

    def _selection_changed(self, current, _previous):
        requested_id = (
            str(current.data(0, Qt.ItemDataRole.UserRole)) if current is not None else None
        )
        if self.inspector.dirty and requested_id != self.inspector.node_id:
            decision = (
                "keep"
                if self._execution_locked
                else self._confirm_dirty_selection_change()
            )
            if decision == "keep":
                old_item = self._items_by_id.get(self.inspector.node_id or "")
                self.tree.blockSignals(True)
                self.tree.setCurrentItem(old_item)
                self.tree.blockSignals(False)
                self.inspector_requested.emit()
                self.inspector.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            if decision == "apply":
                pending = self.inspector.pending_node()
                changed = self._apply_inspector_changes(pending)
                if changed and self.inspector.node_id == requested_id:
                    return

        if current is None:
            self.details.setText(translate("editor.select_block", self.language))
            self.inspector.set_node(None, self.document, self.language)
            self.add_nested.setEnabled(False)
            return
        node = self._by_id.get(str(current.data(0, Qt.ItemDataRole.UserRole)))
        if not node:
            return
        self.inspector.set_node(node, self.document, self.language)
        self.add_nested.setEnabled(
            node["type"] == "repeat" and not self._execution_locked
        )
