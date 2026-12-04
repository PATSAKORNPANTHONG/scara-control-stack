"""Editable SFC-inspired Step/Transition chart workspace."""

from __future__ import annotations

import uuid
from dataclasses import replace

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QUndoCommand, QUndoStack
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from scara_studio.domain import validate_execution_mode, validate_project
from scara_studio.models import (
    ProgramPoint,
    VacuumTool,
    node_from_mapping,
    node_to_mapping,
)
from scara_studio.sfc.contract import (
    GuardAlways,
    GuardEdge,
    GuardPayloadResult,
    SFCChart,
    Step,
    Transition,
    validate_chart,
)
from scara_studio.ui.industrial_theme import COLORS, apply_role
from scara_studio.ui.sequence_editor import SequenceEditor
from scara_studio.ui.sfc_canvas import SFCGraphScene, SFCGraphView
from scara_studio.ui.sfc_inspector import SFCInspector


class _ChartSnapshotCommand(QUndoCommand):
    def __init__(self, editor: SFCEditor, before: SFCChart, after: SFCChart, before_selection, after_selection):
        super().__init__("Edit SFC chart")
        self.editor = editor
        self.before = before
        self.after = after
        self.before_selection = before_selection
        self.after_selection = after_selection
        self._first_redo = True

    def undo(self):
        self.editor._restore_snapshot(self.before, self.before_selection, bump_revision=True)

    def redo(self):
        if self._first_redo:
            self._first_redo = False
            self.editor._restore_snapshot(self.after, self.after_selection, bump_revision=False)
        else:
            self.editor._restore_snapshot(self.after, self.after_selection, bump_revision=True)


class SFCEditor(QWidget):
    """Graph-based SFC editor API with a transferable properties inspector."""

    chart_changed = Signal(object)
    inspector_requested = Signal()

    def __init__(self, chart: SFCChart | None = None, parent=None, language: str = "en"):
        super().__init__(parent)
        self.language = language
        self._chart = chart or self._empty_chart()
        self._revision_counter = self._chart.revision
        self._selection: tuple[str, str] | None = ("step", self._chart.initial_step_id)
        self._runtime_status = "Stopped"
        self._active_step_id: str | None = None
        self._syncing_graph_selection = False
        self._inspector_taken = False
        self._embedded = False
        self.undo_stack = QUndoStack(self)
        self.undo_stack.setUndoLimit(200)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self.heading_widget = QWidget(self)
        heading = QHBoxLayout(self.heading_widget)
        self.heading_layout = heading
        title_column = QVBoxLayout()
        self.chart_title = QLabel(self._chart.name, self)
        self.chart_title.setProperty("uiRole", "workspace-title")
        self.chart_title.setWordWrap(True)
        self.owner_label = QLabel(self)
        self.owner_label.setProperty("uiRole", "secondary-text")
        self.owner_label.setWordWrap(True)
        title_column.addWidget(self.chart_title)
        title_column.addWidget(self.owner_label)
        heading.addLayout(title_column, 1)
        heading.addWidget(self._make_toolbar_button("Undo", "undo"))
        heading.addWidget(self._make_toolbar_button("Redo", "redo"))
        root.addWidget(self.heading_widget)

        toolbar = QHBoxLayout()
        self.toolbar_layout = toolbar
        self.add_step_button = self._make_toolbar_button("Add Step", "add")
        self.add_transition_button = self._make_toolbar_button("Add Transition", "add")
        self.add_payload_branches_button = self._make_toolbar_button("Add Payload Paths", "add")
        self.delete_button = self._make_toolbar_button("Delete selection", "delete")
        self.add_step_button.clicked.connect(self.add_step)
        self.add_transition_button.clicked.connect(self.add_transition)
        self.add_payload_branches_button.clicked.connect(self.add_payload_branches)
        self.delete_button.clicked.connect(self.delete_selection)
        toolbar.addWidget(self.add_step_button)
        toolbar.addWidget(self.add_transition_button)
        toolbar.addWidget(self.add_payload_branches_button)
        toolbar.addWidget(self.delete_button)
        self.graph_semantics_notice = QLabel(
            "Branches are alternatives; runtime uses one active Step."
        )
        self.graph_semantics_notice.setMaximumWidth(360)
        self.graph_semantics_notice.setToolTip(
            "Conditional branches are priority-ordered alternatives; runtime runs one active Step at a time."
        )
        self.graph_semantics_notice.setProperty("uiRole", "secondary-text")
        toolbar.addWidget(self.graph_semantics_notice)
        toolbar.addStretch(1)
        self.zoom_out_button = self._make_toolbar_button("−", "zoom")
        self.zoom_out_button.setAccessibleName("Zoom out")
        self.zoom_out_button.setToolTip("Zoom out (Ctrl+mouse wheel down)")
        self.zoom_in_button = self._make_toolbar_button("+", "zoom")
        self.zoom_in_button.setAccessibleName("Zoom in")
        self.zoom_in_button.setToolTip("Zoom in (Ctrl+mouse wheel up)")
        self.fit_button = self._make_toolbar_button("Fit", "zoom")
        self.fit_button.setAccessibleName("Fit graph to viewport")
        self.fit_button.setToolTip("Fit the full graph in the viewport (0)")
        self.zoom_out_button.clicked.connect(lambda: self.graph_view.zoom_out())
        self.zoom_in_button.clicked.connect(lambda: self.graph_view.zoom_in())
        self.fit_button.clicked.connect(lambda: self.graph_view.fit_chart())
        toolbar.addWidget(self.zoom_out_button)
        toolbar.addWidget(self.zoom_in_button)
        toolbar.addWidget(self.fit_button)
        root.addLayout(toolbar)

        self.validation = QLabel(self)
        self.validation.setWordWrap(True)
        self.validation.setProperty("uiRole", "secondary-text")
        self.validation.setAccessibleName("Chart validation status")
        root.addWidget(self.validation)

        self.payload_estimate_group = QGroupBox("Estimated payload weight", self)
        self.payload_estimate_group.setObjectName("sfcPayloadEstimateGroup")
        payload_estimate_layout = QVBoxLayout(self.payload_estimate_group)
        payload_estimate_layout.setContentsMargins(6, 4, 6, 4)
        payload_estimate_layout.setSpacing(2)
        self.payload_estimate_label = QLabel(self.payload_estimate_group)
        self.payload_estimate_label.setObjectName("sfcPayloadEstimateStatus")
        self.payload_estimate_label.setProperty("uiRole", "section-title")
        self.payload_estimate_label.setWordWrap(True)
        self.payload_estimate_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.payload_estimate_details_label = QLabel(self.payload_estimate_group)
        self.payload_estimate_details_label.setObjectName("sfcPayloadEstimateDetails")
        self.payload_estimate_details_label.setProperty("uiRole", "secondary-text")
        self.payload_estimate_details_label.setWordWrap(True)
        self.payload_estimate_details_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.payload_presence_label = QLabel(self.payload_estimate_group)
        self.payload_presence_label.setObjectName("sfcPayloadPresenceStatus")
        self.payload_presence_label.setProperty("uiRole", "secondary-text")
        self.payload_presence_label.setWordWrap(True)
        self.payload_presence_label.setToolTip(
            "Logical state only. Studio does not read a physical payload-presence sensor."
        )
        payload_estimate_layout.addWidget(self.payload_estimate_label)
        payload_estimate_layout.addWidget(self.payload_estimate_details_label)
        payload_estimate_layout.addWidget(self.payload_presence_label)
        root.addWidget(self.payload_estimate_group)
        self.set_payload_estimate_text(
            "Weight estimates are unavailable with the CODESYS backend."
        )
        self.set_payload_presence_text(
            "Logical payload presence: Unknown · no physical sensor confirmation."
        )

        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        self.chart_canvas = SFCGraphScene(self)
        self.chart_scroll = self.graph_view = SFCGraphView(self.chart_canvas, self.splitter)
        self.chart_view = self.graph_view
        self.chart_canvas.selectionChanged.connect(self._graph_selection_changed)
        self._step_cards = self.chart_canvas.step_items
        self._transition_cards = self.chart_canvas.transition_items
        self.inspector = SFCInspector(self.splitter)
        self.inspector.setMinimumWidth(300)
        self.splitter.addWidget(self.graph_view)
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 4)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([900, 450])
        root.addWidget(self.splitter, 1)

        self.undo_button.clicked.connect(self.undo_stack.undo)
        self.redo_button.clicked.connect(self.undo_stack.redo)
        self.undo_stack.canUndoChanged.connect(self.undo_button.setEnabled)
        self.undo_stack.canRedoChanged.connect(self.redo_button.setEnabled)
        self.inspector.step_applied.connect(self._apply_step)
        self.inspector.transition_applied.connect(self._apply_transition)
        self.inspector.edit_actions_requested.connect(self._edit_step_actions)
        self.inspector.delete_requested.connect(self._delete_entity)
        self._refresh()

    @staticmethod
    def _empty_chart() -> SFCChart:
        first = Step("step1", "Step 1", (), 600_000)
        return SFCChart(
            schema_version=3,
            program_kind="sfc",
            chart_id="sfcChart",
            name="SFC Chart",
            revision=1,
            execution_owner="studio_hosted",
            initial_step_id=first.id,
            points=(),
            tools=(),
            steps=(first,),
            transitions=(),
        )

    def _make_toolbar_button(self, text: str, role: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setMinimumHeight(34)
        apply_role(button, "secondary" if role in ("undo", "redo", "add", "delete") else role)
        if role == "undo":
            self.undo_button = button
        elif role == "redo":
            self.redo_button = button
        return button

    def set_embedded(self, embedded: bool) -> None:
        """Use one compact toolbar row when hosted inside the Studio shell."""
        if type(embedded) is not bool:
            raise TypeError("embedded must be an explicit boolean")
        if self._embedded == embedded:
            return
        if embedded:
            self.heading_layout.removeWidget(self.undo_button)
            self.heading_layout.removeWidget(self.redo_button)
            self.toolbar_layout.insertWidget(3, self.undo_button)
            self.toolbar_layout.insertWidget(4, self.redo_button)
            self.heading_widget.hide()
            self.chart_title.hide()
            self.owner_label.hide()
        else:
            self.toolbar_layout.removeWidget(self.undo_button)
            self.toolbar_layout.removeWidget(self.redo_button)
            self.heading_layout.addWidget(self.undo_button)
            self.heading_layout.addWidget(self.redo_button)
            self.heading_widget.show()
            self.chart_title.show()
            self.owner_label.show()
        self._embedded = embedded

    def set_chart(self, chart: SFCChart):
        """Replace the document loaded by the workbench and reset local history."""
        if not isinstance(chart, SFCChart):
            raise TypeError("chart must be an SFCChart")
        self._chart = chart
        self._revision_counter = chart.revision
        self.undo_stack.clear()
        self._selection = ("step", chart.initial_step_id)
        self._refresh()

    def chart(self) -> SFCChart:
        """Commit the active inspector form before returning the current draft."""
        return self.commit_edits()

    def commit_edits(self) -> SFCChart:
        """Apply staged form values, raising when the active form cannot be applied."""
        if not self._commit_inspector_edits():
            raise ValueError("Finish the current Step or Transition edits before continuing.")
        return self._chart

    def set_runtime_status(self, status):
        """Update the non-commanding runtime summary shown beside the inspector."""
        self._runtime_status = status
        self.inspector.set_runtime_status(status)
        state = status.get("state") if isinstance(status, dict) else getattr(status, "state", None)
        active = status.get("active_step_id") if isinstance(status, dict) else getattr(status, "active_step_id", None)
        if getattr(state, "value", state) in (None, "idle", "completed", "stopped", "faulted"):
            active = None
        self._active_step_id = active
        self.chart_canvas.set_active_step(active)

    def set_payload_estimate_text(self, status: str, details: str = "") -> None:
        """Mirror the Direct PSoC Diagnostics estimate and its current state."""
        if type(status) is not str or type(details) is not str:
            raise TypeError("payload estimate status and details must be strings")
        self.payload_estimate_label.setText(status)
        self.payload_estimate_label.setAccessibleDescription(status)
        self.payload_estimate_label.setToolTip(status)
        self.payload_estimate_details_label.setText(details)

    def set_payload_presence_text(self, status: str) -> None:
        """Mirror Studio's logical payload state without implying sensor feedback."""
        if type(status) is not str:
            raise TypeError("payload presence status must be a string")
        self.payload_presence_label.setText(status)
        self.payload_presence_label.setAccessibleName(status)
        self.payload_presence_label.setAccessibleDescription(
            "Logical payload state inferred by Studio; no physical payload sensor is read."
        )

    def take_inspector_widget(self) -> QWidget:
        """Transfer the properties inspector to the application shell once."""
        if not self._inspector_taken:
            self.inspector.setParent(None)
            self._inspector_taken = True
            self.splitter.setStretchFactor(0, 1)
        return self.inspector

    def _restore_snapshot(self, snapshot: SFCChart, selection, *, bump_revision: bool):
        if bump_revision:
            self._revision_counter = max(self._revision_counter, snapshot.revision) + 1
            self._chart = replace(snapshot, revision=self._revision_counter)
        else:
            self._revision_counter = max(self._revision_counter, snapshot.revision)
            self._chart = snapshot
        self._selection = selection
        if self._selection and not self._selection_exists(*self._selection):
            self._selection = ("step", self._chart.initial_step_id)
        self._refresh()
        self.chart_changed.emit(self._chart)

    def _push_chart(self, candidate: SFCChart, selection=None):
        before = self._chart
        before_selection = self._selection
        self._revision_counter = max(self._revision_counter, before.revision) + 1
        after = replace(candidate, revision=self._revision_counter)
        selected = selection if selection is not None else before_selection
        self.undo_stack.push(
            _ChartSnapshotCommand(self, before, after, before_selection, selected)
        )

    def _selection_exists(self, kind: str, item_id: str) -> bool:
        source = self._chart.steps if kind == "step" else self._chart.transitions
        return any(item.id == item_id for item in source)

    def _select(self, kind: str, item_id: str):
        if not self._commit_inspector_edits():
            self._refresh_cards_selection()
            return
        self._selection = (kind, item_id)
        if kind == "step":
            item = next((step for step in self._chart.steps if step.id == item_id), None)
            if item is not None:
                self.inspector.set_step(item, self._chart)
        else:
            item = next((transition for transition in self._chart.transitions if transition.id == item_id), None)
            if item is not None:
                self.inspector.set_transition(item, self._chart)
        self._update_toolbar()
        self._refresh_cards_selection()
        self.inspector_requested.emit()

    def _graph_selection_changed(self):
        if self._syncing_graph_selection:
            return
        selected_items = self.chart_canvas.selectedItems()
        if not selected_items:
            return
        identity = selected_items[0].data(0)
        if isinstance(identity, tuple) and len(identity) == 2:
            self._select(str(identity[0]), str(identity[1]))

    def _commit_inspector_edits(self) -> bool:
        if self.inspector.dirty:
            self.inspector.apply_changes()
        return not self.inspector.dirty

    def _refresh(self):
        self.chart_title.setText(self._chart.name)
        owner = "Studio hosted" if self._chart.execution_owner == "studio_hosted" else "PLC requested · execution unavailable"
        self.owner_label.setText(
            f"Runtime owner: {owner}  ·  Use the workspace simulation or connected-controller controls."
        )
        self._syncing_graph_selection = True
        try:
            self.chart_canvas.set_chart(self._chart, self._selection, self._active_step_id)
        finally:
            self._syncing_graph_selection = False
        self._step_cards = self.chart_canvas.step_items
        self._transition_cards = self.chart_canvas.transition_items
        self.graph_view.update_scene_extent()
        self._refresh_selection_inspector()
        self._update_validation_status()
        self._update_toolbar()

    def _refresh_cards_selection(self):
        self._syncing_graph_selection = True
        try:
            self.chart_canvas.set_selection(self._selection)
        finally:
            self._syncing_graph_selection = False

    def _refresh_selection_inspector(self):
        if self._selection is None:
            self.inspector.clear_selection(self._chart)
            return
        kind, item_id = self._selection
        if kind == "step":
            selected = next((step for step in self._chart.steps if step.id == item_id), None)
            if selected is None:
                self._selection = ("step", self._chart.initial_step_id)
                selected = next(step for step in self._chart.steps if step.id == self._chart.initial_step_id)
            self.inspector.set_step(selected, self._chart)
        else:
            selected = next((transition for transition in self._chart.transitions if transition.id == item_id), None)
            if selected is None:
                self._selection = ("step", self._chart.initial_step_id)
                selected_step = next(step for step in self._chart.steps if step.id == self._chart.initial_step_id)
                self.inspector.set_step(selected_step, self._chart)
            else:
                self.inspector.set_transition(selected, self._chart)
        self.inspector.set_runtime_status(self._runtime_status)

    def _update_validation_status(self):
        try:
            validate_chart(self._chart)
        except (TypeError, ValueError) as exc:
            message = f"Draft needs attention: {exc}"
            self.validation.setStyleSheet(f"color: {COLORS['warning']};")
        else:
            message = "Chart structure is valid. Controller readiness is checked separately before a physical run."
            self.validation.setStyleSheet(f"color: {COLORS['good']};")
        self.validation.setText(message)
        self.validation.setToolTip(message)
        self.validation.setAccessibleDescription(message)

    def _update_toolbar(self):
        selection_kind = self._selection[0] if self._selection else None
        self.add_payload_branches_button.setEnabled(
            selection_kind == "step" and self._chart.execution_owner == "studio_hosted"
        )
        self.add_transition_button.setEnabled(
            selection_kind == "step" and len(self._chart.steps) > 1
        )
        self.delete_button.setEnabled(bool(self._selection))
        self.undo_button.setEnabled(self.undo_stack.canUndo())
        self.redo_button.setEnabled(self.undo_stack.canRedo())

    def add_step(self):
        if not self._commit_inspector_edits():
            return
        source_id = None
        if self._selection is not None:
            kind, selected_id = self._selection
            if kind == "step":
                source_id = selected_id
            else:
                current = next((item for item in self._chart.transitions if item.id == selected_id), None)
                source_id = current.from_step_id if current is not None else None
        if source_id is None:
            source_id = self._chart.steps[-1].id
        source = next((step for step in self._chart.steps if step.id == source_id), self._chart.steps[-1])
        new_id = self._new_id("step")
        new_step = Step(new_id, f"Step {len(self._chart.steps) + 1}", (), 600_000)
        steps = list(self._chart.steps)
        source_index = next(index for index, step in enumerate(steps) if step.id == source.id)
        steps.insert(source_index + 1, new_step)
        priorities = [item.priority for item in self._chart.transitions if item.from_step_id == source.id]
        priority = max(priorities, default=-1) + 1
        transition = Transition(
            self._new_id("transition"),
            source.id,
            new_step.id,
            GuardAlways(),
            0,
            600_000,
            priority,
        )
        candidate = replace(
            self._chart,
            steps=tuple(steps),
            transitions=(*self._chart.transitions, transition),
        )
        self._push_chart(candidate, ("step", new_step.id))

    def add_payload_branches(self):
        if not self._commit_inspector_edits() or self._selection is None:
            return
        kind, source_id = self._selection
        if kind != "step" or self._chart.execution_owner != "studio_hosted":
            return
        source = next(step for step in self._chart.steps if step.id == source_id)
        if not source.entry_actions or (
            source.entry_actions[-1].type != "move_z_counts"
            or not source.entry_actions[-1].payload_estimate
        ):
            QMessageBox.information(self, "Payload Paths", "End this Step with a Move Z that estimates payload weight.")
            return
        outgoing = tuple(t for t in self._chart.transitions if t.from_step_id == source_id)
        if any(not isinstance(t.guard, GuardPayloadResult) for t in outgoing):
            QMessageBox.information(self, "Payload Paths", "Remove the existing non-payload transitions from this Step first.")
            return
        existing = {t.guard.result for t in outgoing}
        steps = []
        transitions = []
        priority = max((t.priority for t in outgoing), default=-1) + 1
        for result in ("underload", "good", "oversize", "overload"):
            if result in existing:
                continue
            target = Step(self._new_id("step"), result.title(), (), 600_000)
            steps.append(target)
            transitions.append(Transition(
                self._new_id("transition"), source_id, target.id, GuardPayloadResult(result),
                0, 600_000, priority,
            ))
            priority += 1
        if not steps:
            return
        candidate = replace(self._chart, schema_version=3,
                            steps=(*self._chart.steps, *steps),
                            transitions=(*self._chart.transitions, *transitions))
        try:
            validate_chart(candidate)
        except (TypeError, ValueError) as exc:
            QMessageBox.information(self, "Payload Paths", str(exc))
            return
        self._push_chart(candidate, ("step", steps[0].id))

    def add_transition(self):
        if not self._commit_inspector_edits():
            return
        if self._selection is None or self._selection[0] != "step":
            return
        source_id = self._selection[1]
        source_index = next((i for i, step in enumerate(self._chart.steps) if step.id == source_id), -1)
        target = next(
            (step for step in self._chart.steps[source_index + 1:] if step.id != source_id),
            next((step for step in self._chart.steps if step.id != source_id), None),
        )
        if target is None:
            return
        priorities = [item.priority for item in self._chart.transitions if item.from_step_id == source_id]
        transition = Transition(
            self._new_id("transition"),
            source_id,
            target.id,
            GuardEdge("rising", 1),
            30,
            600_000,
            max(priorities, default=-1) + 1,
        )
        candidate = replace(self._chart, transitions=(*self._chart.transitions, transition))
        self._push_chart(candidate, ("transition", transition.id))

    def delete_selection(self):
        if self._selection is not None:
            self._delete_entity(*self._selection)

    def _delete_entity(self, kind: str, item_id: str):
        if kind == "transition":
            transitions = tuple(item for item in self._chart.transitions if item.id != item_id)
            self._push_chart(replace(self._chart, transitions=transitions), ("step", self._chart.initial_step_id))
            return
        if kind != "step":
            return
        steps = [step for step in self._chart.steps if step.id != item_id]
        if not steps:
            replacement_step = Step(self._new_id("step"), "Step 1", (), 600_000)
            candidate = replace(
                self._chart,
                initial_step_id=replacement_step.id,
                steps=(replacement_step,),
                transitions=(),
            )
            self._push_chart(candidate, ("step", replacement_step.id))
            return
        transitions = tuple(
            transition for transition in self._chart.transitions
            if transition.from_step_id != item_id and transition.to_step_id != item_id
        )
        initial_id = steps[0].id if self._chart.initial_step_id == item_id else self._chart.initial_step_id
        candidate = replace(
            self._chart,
            initial_step_id=initial_id,
            steps=tuple(steps),
            transitions=transitions,
        )
        self._push_chart(candidate, ("step", initial_id))

    def _apply_step(self, updated: Step):
        steps = tuple(updated if step.id == updated.id else step for step in self._chart.steps)
        self._push_chart(replace(self._chart, steps=steps), ("step", updated.id))

    def _apply_transition(self, updated: Transition):
        transitions = tuple(
            updated if transition.id == updated.id else transition
            for transition in self._chart.transitions
        )
        schema_version = (
            3
            if isinstance(updated.guard, GuardPayloadResult)
            and updated.guard.result == "overload"
            else self._chart.schema_version
        )
        self._push_chart(
            replace(self._chart, schema_version=schema_version, transitions=transitions),
            ("transition", updated.id),
        )

    def _selected_backend(self) -> str:
        """Read the currently selected controller backend from the owning workbench."""
        parent = self.parentWidget()
        while parent is not None:
            host_controller = getattr(parent, "host_controller", None)
            panel = getattr(host_controller, "_panel", None)
            backend = getattr(panel, "backend_mode", None)
            if type(backend) is str and backend in {"direct_psoc", "codesys"}:
                return backend
            parent = parent.parentWidget()
        # Standalone SFC editors have historically used the CODESYS action set.
        return "codesys"

    def _edit_step_actions(self, step_id: str):
        step = next((step for step in self._chart.steps if step.id == step_id), None)
        if step is None:
            return
        backend = self._selected_backend()
        count_actions = any(
            node.type in ("move_xy_counts", "move_z_counts", "move_xyz_counts")
            for node in step.entry_actions
        ) or any(point.encoder_counts is not None for point in self._chart.points)
        mapping = {
            "schema_version": 1,
            "document_id": self._chart.chart_id,
            "name": step.name,
            "revision": max(1, self._chart.revision),
            "simulation_only": True,
            "machine_binding": None,
            "points": [point.to_mapping() for point in self._chart.points],
            "tools": [tool.to_mapping() for tool in self._chart.tools],
            "blocks": [node_to_mapping(node) for node in step.entry_actions],
            "execution_mode": backend,
            "sequence_loop_count": 1,
        }
        if backend == "codesys" and count_actions:
            mapping["codesys_execution"] = "encoder_counts"
        sentinel_id = "sfcEmptyActions"
        if not mapping["blocks"]:
            mapping["blocks"] = [{"id": sentinel_id, "type": "wait_time", "duration_ms": 1}]

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Entry actions · {step.name}")
        dialog.setMinimumSize(960, 620)
        layout = QVBoxLayout(dialog)
        empty_actions = QCheckBox("Keep this Step empty (no entry actions)", dialog)
        empty_actions.setChecked(False)
        editor = SequenceEditor(mapping, dialog, self.language)
        editor.setEnabled(not empty_actions.isChecked())
        empty_actions.toggled.connect(lambda checked: editor.setEnabled(not checked))
        layout.addWidget(empty_actions)
        layout.addWidget(editor, 1)
        footer = QHBoxLayout()
        footer.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save,
            parent=dialog,
        )
        def save_actions():
            try:
                if not empty_actions.isChecked():
                    if self._selected_backend() != backend:
                        raise ValueError(
                            "The selected backend changed while editing; reopen the action editor."
                        )
                    if editor.inspector.dirty:
                        pending = editor.inspector.pending_node()
                        if pending is None:
                            raise ValueError("Finish the selected action properties before saving")
                        editor._apply_inspector_changes(pending)
                    validate_project(editor.document)
                    if backend == "codesys":
                        blockers = validate_execution_mode(
                            editor.document, mode=backend,
                            allow_hosted_codesys_count_payload_estimate=(
                                self._chart.execution_owner == "studio_hosted"
                            ),
                        )
                        unsupported = next(
                            (
                                blocker
                                for blocker in blockers
                                if "CODESYS" in blocker and "does not support" in blocker
                            ),
                            None,
                        )
                        if unsupported is not None:
                            raise ValueError(unsupported)
                dialog.accept()
            except Exception as exc:
                QMessageBox.warning(dialog, "Entry actions", f"The edited actions could not be saved: {exc}")

        buttons.accepted.connect(save_actions)
        buttons.rejected.connect(dialog.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        action_mappings = [] if empty_actions.isChecked() else list(editor.document["blocks"])
        if not empty_actions.isChecked():
            placeholder = {"id": sentinel_id, "type": "wait_time", "duration_ms": 1}
            action_mappings = [item for item in action_mappings if item != placeholder]
        try:
            actions = tuple(node_from_mapping(item) for item in action_mappings)
            points = tuple(ProgramPoint.from_mapping(item) for item in editor.document["points"])
            tools = tuple(VacuumTool.from_mapping(item) for item in editor.document["tools"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            QMessageBox.warning(self, "Entry actions", f"The edited actions could not be applied: {exc}")
            return
        steps = tuple(
            replace(candidate, entry_actions=actions) if candidate.id == step_id else candidate
            for candidate in self._chart.steps
        )
        self._push_chart(
            replace(self._chart, steps=steps, points=points, tools=tools),
            ("step", step_id),
        )

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}_{uuid.uuid4().hex[:12]}"


__all__ = ["SFCEditor"]
