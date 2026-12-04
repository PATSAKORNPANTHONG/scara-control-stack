"""Interactive graph canvas for the editable SFC chart model."""

from __future__ import annotations

from collections import defaultdict, deque

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsObject,
    QGraphicsScene,
    QGraphicsView,
)

from scara_studio.sfc.contract import SFCChart, Step, Transition
from scara_studio.ui.industrial_theme import COLORS
from scara_studio.ui.sfc_inspector import guard_label


class SFCStepGraphicsItem(QGraphicsObject):
    """A rectangular Step with its entry-action box placed beside it."""

    STEP_WIDTH = 188.0
    ACTION_GAP = 12.0
    ACTION_WIDTH = 150.0
    HEIGHT = 82.0
    TOTAL_WIDTH = STEP_WIDTH + ACTION_GAP + ACTION_WIDTH

    def __init__(self, step: Step, number: int, *, initial: bool):
        super().__init__()
        self.step_id = step.id
        self.step_name = step.name
        self.actions = tuple(step.entry_actions)
        self.step_timeout_ms = step.step_timeout_ms
        self.number = number
        self.is_initial = bool(initial)
        self.is_active = False
        self.active_marker_text = ""
        self.setFlag(QGraphicsObject.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setZValue(2.0)
        self.setData(0, ("step", step.id))
        self.setToolTip(
            f"Step {step.name}\n{len(self.actions)} entry action(s)\n"
            f"Timeout: {step.step_timeout_ms} ms"
        )
        self.step_rect = QRectF(0.0, 0.0, self.STEP_WIDTH, self.HEIGHT)
        self.action_box_rect = QRectF(
            self.STEP_WIDTH + self.ACTION_GAP,
            0.0,
            self.ACTION_WIDTH,
            self.HEIGHT,
        )
        self.initial_border_rects = (
            self.step_rect,
            self.step_rect.adjusted(5.0, 5.0, -5.0, -5.0),
        )

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, self.TOTAL_WIDTH, self.HEIGHT)

    def set_active(self, active: bool) -> None:
        if self.is_active != bool(active):
            self.is_active = bool(active)
            self.active_marker_text = "ACTIVE" if self.is_active else ""
            state = "\nRuntime active" if self.is_active else ""
            self.setToolTip(
                f"Step {self.step_name}{state}\n{len(self.actions)} entry action(s)\n"
                f"Timeout: {self.step_timeout_ms} ms"
            )
            self.update()

    def paint(self, painter: QPainter, _option, _widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        selected = self.isSelected()
        if self.is_active:
            fill = QColor("#E8F4EB")
            border = QColor(COLORS["good"])
            pen_width = 3.0
        elif selected:
            fill = QColor(COLORS["selection"])
            border = QColor(COLORS["accent"])
            pen_width = 2.5
        else:
            fill = QColor(COLORS["surface"])
            border = QColor(COLORS["border"])
            pen_width = 1.5

        painter.setBrush(fill)
        painter.setPen(QPen(border, pen_width))
        painter.drawRect(self.step_rect)
        if self.is_initial:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(COLORS["good"]), 1.3))
            painter.drawRect(self.initial_border_rects[1])

        header = f"STEP {self.number:02d}"
        marker_parts = []
        if self.is_initial:
            marker_parts.append("INITIAL")
        if self.is_active:
            marker_parts.append("ACTIVE")
        marker = " · ".join(marker_parts)
        painter.setPen(QColor(COLORS["secondary_text"]))
        header_font = QFont(painter.font())
        header_font.setPointSizeF(8.5)
        header_font.setBold(True)
        painter.setFont(header_font)
        painter.drawText(
            self.step_rect.adjusted(12.0, 7.0, -104.0, -53.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            header,
        )
        if marker:
            marker_color = COLORS["good"] if self.is_active or self.is_initial else COLORS["secondary_text"]
            painter.setPen(QColor(marker_color))
            painter.drawText(
                self.step_rect.adjusted(84.0, 7.0, -8.0, -53.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                marker,
            )

        name_font = QFont(painter.font())
        name_font.setPointSizeF(10.0)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(QColor(COLORS["text"]))
        name_rect = self.step_rect.adjusted(12.0, 25.0, -10.0, -8.0)
        name_text = QFontMetricsF(name_font).elidedText(
            self.step_name,
            Qt.TextElideMode.ElideRight,
            int(name_rect.width()),
        )
        painter.drawText(
            name_rect,
            Qt.AlignmentFlag.AlignCenter,
            name_text,
        )

        painter.setBrush(QColor("#F5F8FA"))
        painter.setPen(QPen(QColor(COLORS["border"]), 1.0))
        painter.drawRect(self.action_box_rect)
        painter.setPen(QPen(QColor("#90A4AE"), 1.2))
        painter.drawLine(
            QPointF(self.step_rect.right(), self.HEIGHT / 2.0),
            QPointF(self.action_box_rect.left(), self.HEIGHT / 2.0),
        )
        action_header = QFont(painter.font())
        action_header.setPointSizeF(8.5)
        action_header.setBold(True)
        painter.setFont(action_header)
        painter.setPen(QColor(COLORS["secondary_text"]))
        painter.drawText(
            self.action_box_rect.adjusted(8.0, 7.0, -6.0, -51.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "ENTRY ACTIONS",
        )
        action_font = QFont(painter.font())
        action_font.setPointSizeF(8.5)
        action_font.setBold(False)
        painter.setFont(action_font)
        painter.setPen(QColor(COLORS["text"]))
        action_lines = [
            f"{index + 1}. {action.type.replace('_', ' ').title()}"
            for index, action in enumerate(self.actions[:2])
        ]
        if not action_lines:
            action_lines.append("None")
        if len(self.actions) > 2:
            action_lines.append(f"+ {len(self.actions) - 2} more")
        painter.drawText(
            self.action_box_rect.adjusted(8.0, 24.0, -6.0, -6.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "\n".join(action_lines),
        )


class SFCTransitionGraphicsItem(QGraphicsObject):
    """A connector path with an IEC-style crossbar and typed condition caption."""

    def __init__(
        self,
        transition: Transition,
        source_name: str,
        target_name: str,
        route: tuple[QPointF, ...],
        bar_center: QPointF,
        label_rect: QRectF,
        *,
        vertical_bar: bool = False,
    ):
        super().__init__()
        self.transition_id = transition.id
        self.from_step_id = transition.from_step_id
        self.to_step_id = transition.to_step_id
        self.condition_text = guard_label(transition.guard)
        # Keep the historical name for existing graph-canvas callers.
        self.guard_text = self.condition_text
        self.source_name = source_name
        self.target_name = target_name
        self.route = route
        self.bar_center = bar_center
        self.label_rect = label_rect
        self.vertical_bar = bool(vertical_bar)
        self.has_arrowhead = False
        self.setFlag(QGraphicsObject.GraphicsItemFlag.ItemIsSelectable, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setZValue(1.0)
        self.setData(0, ("transition", transition.id))
        self.setToolTip(
            f"Transition {transition.id}\n{source_name} → {target_name}\n"
            f"Condition: {self.condition_text}\nPriority: {transition.priority}"
        )
        path = QPainterPath(route[0])
        for point in route[1:]:
            path.lineTo(point)
        self.path = path
        self._bounds = path.boundingRect().united(label_rect).adjusted(-12.0, -12.0, 12.0, 12.0)
        self._shape = QPainterPathStroker()
        self._shape.setWidth(12.0)

    def boundingRect(self) -> QRectF:
        return self._bounds

    def shape(self) -> QPainterPath:
        shape = self._shape.createStroke(self.path)
        shape.addRect(self.label_rect)
        return shape

    def paint(self, painter: QPainter, _option, _widget=None) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        selected = self.isSelected()
        color = QColor(COLORS["accent"] if selected else "#607D8B")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(color, 2.4 if selected else 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
        painter.drawPath(self.path)

        painter.setPen(QPen(color, 3.2 if selected else 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.SquareCap))
        if self.vertical_bar:
            painter.drawLine(
                QPointF(self.bar_center.x(), self.bar_center.y() - 13.0),
                QPointF(self.bar_center.x(), self.bar_center.y() + 13.0),
            )
        else:
            painter.drawLine(
                QPointF(self.bar_center.x() - 15.0, self.bar_center.y()),
                QPointF(self.bar_center.x() + 15.0, self.bar_center.y()),
            )

        label_font = QFont(painter.font())
        label_font.setPointSizeF(8.5)
        label_font.setBold(selected)
        painter.setFont(label_font)
        painter.setPen(QPen(color, 1.0))
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawRoundedRect(self.label_rect, 3.0, 3.0)
        label_text = QFontMetricsF(label_font).elidedText(
            self.condition_text,
            Qt.TextElideMode.ElideRight,
            int(self.label_rect.width() - 10.0),
        )
        painter.drawText(
            self.label_rect.adjusted(5.0, 1.0, -5.0, -1.0),
            Qt.AlignmentFlag.AlignCenter,
            label_text,
        )


class SFCGraphScene(QGraphicsScene):
    """Scene that lays out every model Step and Transition without inventing edges."""

    HORIZONTAL_GAP = 440.0
    VERTICAL_GAP = 210.0
    OUTER_TRACK_GAP = 86.0
    OUTER_TRACK_PITCH = 250.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.step_items: dict[str, SFCStepGraphicsItem] = {}
        self.transition_items: dict[str, SFCTransitionGraphicsItem] = {}
        self._chart: SFCChart | None = None
        self.setBackgroundBrush(QColor("#FBFCFD"))

    def set_chart(
        self,
        chart: SFCChart,
        selection: tuple[str, str] | None = None,
        active_step_id: str | None = None,
    ) -> None:
        self.clear()
        self.step_items = {}
        self.transition_items = {}
        self._chart = chart
        depths = self._step_depths(chart)
        rows: dict[int, list[Step]] = defaultdict(list)
        for step in chart.steps:
            rows[depths[step.id]].append(step)

        positions: dict[str, QPointF] = {}
        numbers = {step.id: index + 1 for index, step in enumerate(chart.steps)}
        for depth, row in rows.items():
            row.sort(key=lambda step: numbers[step.id])
            for index, step in enumerate(row):
                x = (index - (len(row) - 1) / 2.0) * self.HORIZONTAL_GAP
                y = depth * self.VERTICAL_GAP
                positions[step.id] = QPointF(x, y)

        transitions_by_pair: dict[tuple[str, str], list[Transition]] = defaultdict(list)
        for transition in chart.transitions:
            transitions_by_pair[(transition.from_step_id, transition.to_step_id)].append(transition)
        pair_offsets: dict[str, tuple[int, int]] = {}
        for items in transitions_by_pair.values():
            for index, transition in enumerate(sorted(items, key=lambda item: (item.priority, item.id))):
                pair_offsets[transition.id] = (index, len(items))

        max_right = max(
            (pos.x() + SFCStepGraphicsItem.TOTAL_WIDTH for pos in positions.values()),
            default=0.0,
        )
        outer_track_index = 0
        for transition in sorted(chart.transitions, key=lambda item: (item.priority, item.id)):
            source = next(step for step in chart.steps if step.id == transition.from_step_id)
            target = next(step for step in chart.steps if step.id == transition.to_step_id)
            start = positions[source.id]
            end = positions[target.id]
            source_bottom = QPointF(
                start.x() + SFCStepGraphicsItem.STEP_WIDTH / 2.0,
                start.y() + SFCStepGraphicsItem.HEIGHT,
            )
            target_top = QPointF(
                end.x() + SFCStepGraphicsItem.STEP_WIDTH / 2.0,
                end.y(),
            )

            _lane_index, lane_count = pair_offsets[transition.id]
            if lane_count > 1 or end.y() <= start.y():
                route_x = max_right + self.OUTER_TRACK_GAP + outer_track_index * self.OUTER_TRACK_PITCH
                outer_track_index += 1
                track_start_y = source_bottom.y() + 28.0
                track_end_y = target_top.y() - 28.0
                route = (
                    source_bottom,
                    QPointF(source_bottom.x(), track_start_y),
                    QPointF(route_x, track_start_y),
                    QPointF(route_x, track_end_y),
                    QPointF(target_top.x(), track_end_y),
                    target_top,
                )
                bar_center = QPointF(route_x, (track_start_y + track_end_y) / 2.0)
                label_rect = self._guard_rect(transition, bar_center, side=1)
                item = SFCTransitionGraphicsItem(
                    transition,
                    source.name,
                    target.name,
                    route,
                    bar_center,
                    label_rect,
                )
            elif end.y() > start.y():
                if start.x() == end.x():
                    bar_y = (source_bottom.y() + target_top.y()) / 2.0
                    route = (source_bottom, QPointF(source_bottom.x(), bar_y), target_top)
                else:
                    split_y = source_bottom.y() + 34.0
                    target_x = target_top.x()
                    bar_y = (split_y + target_top.y()) / 2.0
                    route = (
                        source_bottom,
                        QPointF(source_bottom.x(), split_y),
                        QPointF(target_x, split_y),
                        target_top,
                    )
                    bar_center = QPointF(target_x, bar_y)
                    label_rect = self._guard_rect(transition, bar_center, side=1)
                    item = SFCTransitionGraphicsItem(
                        transition,
                        source.name,
                        target.name,
                        route,
                        bar_center,
                        label_rect,
                    )
                    self.addItem(item)
                    self.transition_items[transition.id] = item
                    continue
                bar_center = QPointF(source_bottom.x(), bar_y)
                label_rect = self._guard_rect(transition, bar_center, side=1)
                item = SFCTransitionGraphicsItem(
                    transition,
                    source.name,
                    target.name,
                    route,
                    bar_center,
                    label_rect,
                )
            self.addItem(item)
            self.transition_items[transition.id] = item

        for step in chart.steps:
            item = SFCStepGraphicsItem(
                step,
                numbers[step.id],
                initial=step.id == chart.initial_step_id,
            )
            item.setPos(positions[step.id])
            item.set_active(step.id == active_step_id)
            self.addItem(item)
            self.step_items[step.id] = item

        if selection is not None:
            self.set_selection(selection)
        bounds = self.itemsBoundingRect().adjusted(-64.0, -64.0, 80.0, 64.0)
        if bounds.isNull() or not bounds.isValid():
            bounds = QRectF(-240.0, -80.0, 480.0, 240.0)
        self.setSceneRect(bounds)

    def set_selection(self, selection: tuple[str, str] | None) -> None:
        selected = set()
        if selection is not None:
            selected.add(selection)
        for step_id, item in self.step_items.items():
            item.setSelected(("step", step_id) in selected)
        for transition_id, item in self.transition_items.items():
            item.setSelected(("transition", transition_id) in selected)

    def set_active_step(self, step_id: str | None) -> None:
        for current_id, item in self.step_items.items():
            item.set_active(current_id == step_id)

    @staticmethod
    def _guard_rect(transition: Transition, center: QPointF, *, side: int) -> QRectF:
        text = guard_label(transition.guard)
        metrics = QFontMetricsF(QFont("Segoe UI", 8))
        width = max(72.0, min(208.0, metrics.horizontalAdvance(text) + 14.0))
        height = 22.0
        if side >= 0:
            x = center.x() + 19.0
        else:
            x = center.x() - width - 19.0
        return QRectF(x, center.y() - height / 2.0, width, height)

    @staticmethod
    def _step_depths(chart: SFCChart) -> dict[str, int]:
        outgoing: dict[str, list[Transition]] = defaultdict(list)
        for transition in chart.transitions:
            outgoing[transition.from_step_id].append(transition)
        for items in outgoing.values():
            items.sort(key=lambda transition: (transition.priority, transition.id))

        depths = {chart.initial_step_id: 0}
        pending = deque((chart.initial_step_id,))
        while pending:
            source = pending.popleft()
            for transition in outgoing[source]:
                if transition.to_step_id not in depths:
                    depths[transition.to_step_id] = depths[source] + 1
                    pending.append(transition.to_step_id)

        remaining = [step.id for step in chart.steps if step.id not in depths]
        while remaining:
            root = remaining[0]
            depths[root] = max(depths.values(), default=-1) + 1
            pending.append(root)
            while pending:
                source = pending.popleft()
                for transition in outgoing[source]:
                    if transition.to_step_id not in depths:
                        depths[transition.to_step_id] = depths[source] + 1
                        pending.append(transition.to_step_id)
            remaining = [step_id for step_id in remaining if step_id not in depths]
        return depths


class SFCGraphView(QGraphicsView):
    """Graph viewport with bounded zoom, fit, scrolling, and pointer panning."""

    MIN_ZOOM = 0.35
    MAX_ZOOM = 4.0
    ZOOM_STEP = 1.15

    def __init__(self, scene: SFCGraphScene, parent=None):
        super().__init__(scene, parent)
        self._zoom_factor = 1.0
        self._fit_scale = 1.0
        self._pan_anchor = None
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setMinimumWidth(380)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setAccessibleName("SFC graph canvas")
        self.setAccessibleDescription(
            "Select a Step or Transition to inspect it. Use Ctrl plus mouse wheel to zoom; "
            "drag or scroll to pan."
        )

    @property
    def zoom_factor(self) -> float:
        return self._zoom_factor

    @property
    def fit_scale(self) -> float:
        return self._fit_scale

    def zoom_in(self) -> None:
        self._set_zoom_factor(self._zoom_factor * self.ZOOM_STEP)

    def zoom_out(self) -> None:
        self._set_zoom_factor(self._zoom_factor / self.ZOOM_STEP)

    def fit_chart(self) -> None:
        self._set_zoom_factor(1.0)
        self._apply_transform(center=True)

    def update_scene_extent(self) -> None:
        """Recompute the fit base after the scene is replaced, preserving zoom."""
        self._apply_transform(center=False)

    def _set_zoom_factor(self, zoom: float) -> None:
        self._zoom_factor = max(self.MIN_ZOOM, min(self.MAX_ZOOM, float(zoom)))
        self._apply_transform(center=False)

    def _apply_transform(self, *, center: bool) -> None:
        rect = self.sceneRect()
        viewport = self.viewport().size()
        if rect.width() <= 0 or rect.height() <= 0 or viewport.width() <= 0 or viewport.height() <= 0:
            return
        usable_width = max(1, viewport.width() - 28)
        usable_height = max(1, viewport.height() - 28)
        self._fit_scale = min(
            1.0,
            usable_width / rect.width(),
            usable_height / rect.height(),
        )
        scale = max(0.001, self._fit_scale * self._zoom_factor)
        self.setTransform(QTransform().scale(scale, scale))
        if center:
            self.centerOn(rect.center())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_transform(center=True)

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.angleDelta().y() > 0:
                self.zoom_in()
            elif event.angleDelta().y() < 0:
                self.zoom_out()
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Minus:
            self.zoom_out()
            event.accept()
            return
        if event.key() == Qt.Key.Key_0:
            self.fit_chart()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_anchor = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._pan_anchor is not None:
            current = event.position().toPoint()
            delta = current - self._pan_anchor
            self._pan_anchor = current
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan_anchor is not None:
            self._pan_anchor = None
            self.viewport().unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)


__all__ = [
    "SFCGraphScene",
    "SFCGraphView",
    "SFCStepGraphicsItem",
    "SFCTransitionGraphicsItem",
]
