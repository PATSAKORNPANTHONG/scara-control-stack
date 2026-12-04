"""Right-side editor for SFC Step and Transition properties."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from scara_studio.models import ProgramNode
from scara_studio.sfc.contract import (
    _MAX_GUARD_DEPTH,
    _MAX_GUARD_NODES,
    Guard,
    GuardAlways,
    GuardEdge,
    GuardGroup,
    GuardLevel,
    GuardPayloadResult,
    GuardTimer,
    SFCChart,
    Step,
    Transition,
)
from scara_studio.ui.industrial_theme import apply_role

from .sfc_diagnostics import runtime_diagnostic_lines


def guard_label(guard: Guard) -> str:
    """Return a compact, readable label for a typed guard."""
    if isinstance(guard, GuardAlways):
        return "Always"
    if isinstance(guard, GuardLevel):
        state = "ON" if guard.expected else "OFF"
        return f"DI{guard.channel} {state}"
    if isinstance(guard, GuardEdge):
        edge = "Rising" if guard.kind == "rising" else "Falling"
        return f"DI{guard.channel} {edge} edge"
    if isinstance(guard, GuardTimer):
        return f"Timer {guard.duration_ms} ms"
    if isinstance(guard, GuardPayloadResult):
        return f"Payload result: {guard.result}"
    if isinstance(guard, GuardGroup):
        joiner = " AND " if guard.op == "and" else " OR "
        parts = [guard_label(term) for term in guard.terms]
        preview = joiner.join(parts[:2])
        if len(parts) > 2:
            preview += f"{joiner}{len(parts) - 2} more"
        return f"({preview})"
    return "Unknown condition"


def _guard_expression(guard: Guard) -> str:
    """Return the complete expression, retaining parentheses at every group."""
    if isinstance(guard, GuardGroup):
        joiner = " AND " if guard.op == "and" else " OR "
        return f"({joiner.join(_guard_expression(term) for term in guard.terms)})"
    return guard_label(guard)


def _guard_node_count(guard: Guard) -> int:
    if isinstance(guard, GuardGroup):
        return 1 + sum(_guard_node_count(term) for term in guard.terms)
    return 1


def _guard_max_depth(guard: Guard, depth: int = 0) -> int:
    if isinstance(guard, GuardGroup):
        return max(
            [depth, *(_guard_max_depth(term, depth + 1) for term in guard.terms)]
        )
    return depth


def _guard_groups_valid(guard: Guard) -> bool:
    if not isinstance(guard, GuardGroup):
        return True
    return len(guard.terms) >= 2 and all(_guard_groups_valid(term) for term in guard.terms)


class GuardConditionDialog(QDialog):
    """Edit one atomic condition in a flat AND/OR condition list."""

    def __init__(self, guard: Guard | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Transition condition")
        self.setMinimumWidth(340)
        self._guard: Guard = guard or GuardLevel(1, True)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.kind_combo = QComboBox(self)
        for text, value in (
            ("Digital input level", "level"),
            ("Rising edge", "rising"),
            ("Falling edge", "falling"),
            ("Timer", "timer"),
            ("Always", "always"),
        ):
            self.kind_combo.addItem(text, value)
        self.channel_spin = QSpinBox(self)
        self.channel_spin.setRange(1, 16)
        self.expected_combo = QComboBox(self)
        self.expected_combo.addItem("ON", True)
        self.expected_combo.addItem("OFF", False)
        self.duration_spin = QSpinBox(self)
        self.duration_spin.setRange(1, 600_000)
        self.duration_spin.setSuffix(" ms")
        form.addRow("Condition", self.kind_combo)
        form.addRow("Digital input", self.channel_spin)
        form.addRow("Expected level", self.expected_combo)
        form.addRow("Duration", self.duration_spin)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.kind_combo.currentIndexChanged.connect(self._update_fields)
        self._load_guard(self._guard)

    @property
    def guard(self) -> Guard:
        return self._guard

    def _load_guard(self, guard: Guard):
        if isinstance(guard, GuardLevel):
            kind, channel, expected, duration = "level", guard.channel, guard.expected, 100
        elif isinstance(guard, GuardEdge):
            kind, channel, expected, duration = guard.kind, guard.channel, True, 100
        elif isinstance(guard, GuardTimer):
            kind, channel, expected, duration = "timer", 1, True, guard.duration_ms
        else:
            kind, channel, expected, duration = "always", 1, True, 100
        index = self.kind_combo.findData(kind)
        self.kind_combo.setCurrentIndex(max(index, 0))
        self.channel_spin.setValue(channel)
        self.expected_combo.setCurrentIndex(self.expected_combo.findData(expected))
        self.duration_spin.setValue(duration)
        self._update_fields()

    def _update_fields(self, *_args):
        kind = self.kind_combo.currentData()
        self.channel_spin.setEnabled(kind in ("level", "rising", "falling"))
        self.expected_combo.setEnabled(kind == "level")
        self.duration_spin.setEnabled(kind == "timer")

    def accept(self):
        kind = self.kind_combo.currentData()
        if kind == "level":
            self._guard = GuardLevel(self.channel_spin.value(), bool(self.expected_combo.currentData()))
        elif kind in ("rising", "falling"):
            self._guard = GuardEdge(kind, self.channel_spin.value())
        elif kind == "timer":
            self._guard = GuardTimer(self.duration_spin.value())
        else:
            self._guard = GuardAlways()
        super().accept()


class GuardGroupDialog(QDialog):
    """Recursively edit one nested AND/OR group without changing its caller."""

    def __init__(
        self,
        guard: GuardGroup | None = None,
        parent=None,
        *,
        depth: int = 0,
        nodes_before: int = 0,
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit AND/OR condition group" if guard is not None else "Add AND/OR condition group")
        self.setMinimumWidth(360)
        self._depth = depth
        self._nodes_before = nodes_before
        self._group_terms = list(guard.terms) if guard is not None else []
        self._guard: GuardGroup | None = guard

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.group_op = QComboBox(self)
        self.group_op.addItem("All conditions (AND)", "and")
        self.group_op.addItem("Any condition (OR)", "or")
        self.group_op.setAccessibleName("Nested condition group operator")
        if guard is not None:
            self.group_op.setCurrentIndex(self.group_op.findData(guard.op))
        form.addRow("Combine as", self.group_op)
        layout.addLayout(form)

        help_text = QLabel(
            "Parentheses show nested groups. Every group needs at least two conditions.",
            self,
        )
        help_text.setProperty("uiRole", "secondary-text")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)

        self.conditions = QListWidget(self)
        self.conditions.setAccessibleName("Nested transition condition list")
        self.conditions.setMinimumHeight(120)
        layout.addWidget(self.conditions, 1)

        actions = QGridLayout()
        self.add_condition = QPushButton("Add condition", self)
        self.add_group = QPushButton("Add group", self)
        self.edit_condition = QPushButton("Edit selected", self)
        self.remove_condition = QPushButton("Remove", self)
        self.add_condition.setAccessibleName("Add condition to nested group")
        self.add_condition.setToolTip("Add a digital input, edge, timer, or Always condition.")
        self.add_group.setAccessibleName("Add nested AND/OR group")
        self.add_group.setToolTip("Add a parenthesized group with its own AND/OR operator.")
        self.edit_condition.setAccessibleName("Edit selected nested condition or group")
        self.remove_condition.setAccessibleName("Remove selected nested condition or group")
        actions.addWidget(self.add_condition, 0, 0)
        actions.addWidget(self.add_group, 0, 1)
        actions.addWidget(self.edit_condition, 1, 0)
        actions.addWidget(self.remove_condition, 1, 1)
        layout.addLayout(actions)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save,
            parent=self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        layout.addWidget(buttons)

        self.group_op.currentIndexChanged.connect(self._update_buttons)
        self.add_condition.clicked.connect(self._add_condition)
        self.add_group.clicked.connect(self._add_group)
        self.edit_condition.clicked.connect(self._edit_condition)
        self.remove_condition.clicked.connect(self._remove_condition)
        self.conditions.currentRowChanged.connect(self._update_condition_buttons)
        self._refresh_conditions()

    @property
    def guard(self) -> GuardGroup | None:
        return self._guard

    def _node_count(self) -> int:
        return 1 + sum(_guard_node_count(term) for term in self._group_terms)

    def _can_add_condition(self) -> bool:
        if self._depth + 1 >= _MAX_GUARD_DEPTH:
            return False
        nodes_after_add = self._nodes_before + self._node_count() + 1
        still_needed = max(0, 2 - (len(self._group_terms) + 1))
        return nodes_after_add + still_needed <= _MAX_GUARD_NODES

    def _can_add_group(self) -> bool:
        # A new group must have room for its own node and two direct conditions.
        return (
            self._depth + 2 < _MAX_GUARD_DEPTH
            and self._nodes_before + self._node_count() + 3 <= _MAX_GUARD_NODES
        )

    def _is_valid(self) -> bool:
        if len(self._group_terms) < 2:
            return False
        guard = GuardGroup(str(self.group_op.currentData()), tuple(self._group_terms))
        return (
            self._nodes_before + _guard_node_count(guard) <= _MAX_GUARD_NODES
            and _guard_max_depth(guard, self._depth) < _MAX_GUARD_DEPTH
            and _guard_groups_valid(guard)
        )

    def _update_buttons(self, *_args):
        self.save_button.setEnabled(self._is_valid())
        self.add_condition.setEnabled(self._can_add_condition())
        self.add_group.setEnabled(self._can_add_group())

    def _refresh_conditions(self):
        self.conditions.clear()
        for index, guard in enumerate(self._group_terms, start=1):
            item = QListWidgetItem(f"{index}. {guard_label(guard)}")
            item.setToolTip(_guard_expression(guard))
            self.conditions.addItem(item)
        if self.conditions.count():
            self.conditions.setCurrentRow(0)
        self._update_condition_buttons()
        self._update_buttons()

    def _update_condition_buttons(self, *_args):
        valid = 0 <= self.conditions.currentRow() < len(self._group_terms)
        self.edit_condition.setEnabled(valid)
        self.remove_condition.setEnabled(valid)

    def _add_condition(self):
        if not self._can_add_condition():
            return
        dialog = GuardConditionDialog(parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._group_terms.append(dialog.guard)
            self._refresh_conditions()
            self.conditions.setCurrentRow(len(self._group_terms) - 1)

    def _add_group(self):
        if not self._can_add_group():
            return
        dialog = GuardGroupDialog(
            parent=self,
            depth=self._depth + 1,
            nodes_before=self._nodes_before + self._node_count(),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.guard is not None:
            self._group_terms.append(dialog.guard)
            self._refresh_conditions()
            self.conditions.setCurrentRow(len(self._group_terms) - 1)

    def _edit_condition(self):
        row = self.conditions.currentRow()
        if not 0 <= row < len(self._group_terms):
            return
        guard = self._group_terms[row]
        if isinstance(guard, GuardGroup):
            dialog = GuardGroupDialog(
                guard,
                self,
                depth=self._depth + 1,
                nodes_before=(
                    self._nodes_before + self._node_count() - _guard_node_count(guard)
                ),
            )
        else:
            dialog = GuardConditionDialog(guard, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.guard is not None:
            self._group_terms[row] = dialog.guard
            self._refresh_conditions()
            self.conditions.setCurrentRow(row)

    def _remove_condition(self):
        row = self.conditions.currentRow()
        if 0 <= row < len(self._group_terms):
            del self._group_terms[row]
            self._refresh_conditions()

    def accept(self):
        if len(self._group_terms) < 2:
            QMessageBox.information(self, "Condition group", "Add at least two conditions to this group.")
            return
        guard = GuardGroup(str(self.group_op.currentData()), tuple(self._group_terms))
        if (
            self._nodes_before + _guard_node_count(guard) > _MAX_GUARD_NODES
            or _guard_max_depth(guard, self._depth) >= _MAX_GUARD_DEPTH
            or not _guard_groups_valid(guard)
        ):
            QMessageBox.information(
                self,
                "Condition group",
                f"Groups are limited to {_MAX_GUARD_DEPTH} levels and {_MAX_GUARD_NODES} guard nodes.",
            )
            return
        self._guard = guard
        super().accept()


class SFCInspector(QWidget):
    """Staged Step/Transition forms. The parent owns chart history and updates."""

    step_applied = Signal(object)
    transition_applied = Signal(object)
    edit_actions_requested = Signal(str)
    delete_requested = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._chart: SFCChart | None = None
        self._selection: tuple[str, str] | None = None
        self._step: Step | None = None
        self._transition: Transition | None = None
        self._runtime_status = "Stopped"
        self._dirty = False
        self._original_guard: Guard | None = None
        self._group_terms: list[Guard] = []
        self._active_guard_kind: str | None = None
        self._guard_touched = False
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)
        self.title = QLabel("Selection", self)
        self.title.setProperty("uiRole", "section-title")
        self.title.setWordWrap(True)
        self.identity = QLabel("Select a Step or Transition to inspect it.", self)
        self.identity.setProperty("uiRole", "secondary-text")
        self.identity.setWordWrap(True)
        self.runtime = QLabel("Runtime: Stopped", self)
        self.runtime.setWordWrap(True)
        self.runtime.setProperty("uiRole", "secondary-text")
        root.addWidget(self.title)
        root.addWidget(self.identity)
        self.runtime_scroll = QScrollArea(self)
        self.runtime_scroll.setWidgetResizable(True)
        self.runtime_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.runtime_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.runtime_scroll.setMinimumHeight(48)
        self.runtime_scroll.setMaximumHeight(148)
        self.runtime_scroll.setWidget(self.runtime)
        root.addWidget(self.runtime_scroll)

        self.pages = QStackedWidget(self)
        self.empty_page = QLabel("Choose a Step or Transition in the chart.", self.pages)
        self.empty_page.setWordWrap(True)
        self.empty_page.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.step_page = self._build_step_page()
        self.transition_page = self._build_transition_page()
        self.pages.addWidget(self.empty_page)
        self.pages.addWidget(self.step_page)
        self.pages.addWidget(self.transition_page)

        self.form_scroll = QScrollArea(self)
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setWidget(self.pages)
        root.addWidget(self.form_scroll, 1)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.delete_button = QPushButton("Delete", self)
        self.apply_button = QPushButton("Apply", self)
        apply_role(self.delete_button, "secondary")
        apply_role(self.apply_button, "primary")
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)
        self.apply_button.clicked.connect(self.apply_changes)
        self.delete_button.clicked.connect(self._delete_selection)
        self.setMinimumWidth(300)
        self._set_dirty(False)

    @property
    def dirty(self) -> bool:
        return self._dirty

    def set_runtime_status(self, status):
        diagnostics = runtime_diagnostic_lines(status)
        if isinstance(status, dict):
            self._runtime_status = self._format_runtime_status(
                status.get("state") or status.get("status") or "Running",
                status.get("active_step_id") or status.get("step_id"),
                status.get("active_transition_id") or status.get("eligible_transition_id"),
                status.get("action_index"),
                status.get("action_count"),
                status.get("deadline_remaining_ms"),
                status.get("fault"),
            )
        elif status is None:
            self._runtime_status = "Stopped"
        elif hasattr(status, "state") or hasattr(status, "active_step_id"):
            state = getattr(status, "state", "Running")
            self._runtime_status = self._format_runtime_status(
                getattr(state, "value", state),
                getattr(status, "active_step_id", None) or getattr(status, "step_id", None),
                getattr(status, "active_transition_id", None)
                or getattr(status, "eligible_transition_id", None)
                or ", ".join(getattr(status, "eligible_transition_ids", ())),
                getattr(status, "action_index", None),
                getattr(status, "action_count", None),
                getattr(status, "deadline_remaining_ms", None),
                getattr(status, "fault", None),
            )
        else:
            self._runtime_status = str(status)
        if diagnostics:
            self._runtime_status += "\n" + "\n".join(diagnostics)
        self.runtime.setText(f"Runtime: {self._runtime_status}")

    @staticmethod
    def _format_runtime_status(
        state,
        active_step,
        active_transition,
        action_index,
        action_count,
        deadline_remaining,
        fault,
    ) -> str:
        state = getattr(state, "value", state)
        parts = [str(state)]
        if active_step:
            parts.append(f"Step {active_step}")
        if active_transition:
            parts.append(f"Transition {active_transition}")
        if action_index is not None and action_count is not None:
            parts.append(f"action {action_index}/{action_count}")
        if deadline_remaining is not None:
            parts.append(f"{deadline_remaining} ms remaining")
        if fault:
            parts.append(f"Fault: {fault}")
        return " · ".join(parts)

    def set_step(self, step: Step, chart: SFCChart):
        self._chart = chart
        self._step = step
        self._transition = None
        self._selection = ("step", step.id)
        self._loading = True
        self.title.setText("Step properties")
        self.identity.setText(f"{step.name} · {step.id}")
        self.pages.setCurrentWidget(self.step_page)
        self.step_name.setText(step.name)
        self.step_timeout.setValue(step.step_timeout_ms)
        self._show_actions(step.entry_actions)
        self._loading = False
        self._set_dirty(False)

    def set_transition(self, transition: Transition, chart: SFCChart):
        self._chart = chart
        self._step = None
        self._transition = transition
        self._selection = ("transition", transition.id)
        self._loading = True
        self.title.setText("Transition properties")
        source = next((step for step in chart.steps if step.id == transition.from_step_id), None)
        target = next((step for step in chart.steps if step.id == transition.to_step_id), None)
        source_name = source.name if source else transition.from_step_id
        target_name = target.name if target else transition.to_step_id
        self.identity.setText(f"{source_name} → {target_name} · {transition.id}")
        self.pages.setCurrentWidget(self.transition_page)
        self._load_steps(chart, transition)
        self.stable_ms.setValue(transition.stable_ms)
        self.wait_timeout.setValue(transition.wait_timeout_ms)
        self.priority.setValue(transition.priority)
        self._load_guard(transition.guard)
        self._loading = False
        self._set_dirty(False)

    def clear_selection(self, chart: SFCChart):
        self._chart = chart
        self._step = None
        self._transition = None
        self._selection = None
        self.title.setText("Selection")
        self.identity.setText("Select a Step or Transition to inspect it.")
        self.pages.setCurrentWidget(self.empty_page)
        self._set_dirty(False)

    def _build_step_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 4, 2, 8)
        form = QFormLayout()
        self.step_name = QLineEdit(page)
        self.step_name.setMaxLength(80)
        self.step_timeout = QSpinBox(page)
        self.step_timeout.setRange(1, 600_000)
        self.step_timeout.setSuffix(" ms")
        form.addRow("Step name", self.step_name)
        form.addRow("Step timeout", self.step_timeout)
        layout.addLayout(form)
        actions_title = QLabel("Entry actions", page)
        actions_title.setProperty("uiRole", "section-title")
        layout.addWidget(actions_title)
        self.edit_actions_button = QPushButton("Add / edit actions…", page)
        self.edit_actions_button.setAccessibleName("Add or edit Step entry actions")
        apply_role(self.edit_actions_button, "primary")
        layout.addWidget(self.edit_actions_button)
        self.edit_actions_button.clicked.connect(self._request_action_edit)
        self.actions = QListWidget(page)
        self.actions.setMinimumHeight(110)
        self.actions.setMaximumHeight(200)
        self.actions.setAccessibleName("Step entry actions")
        layout.addWidget(self.actions)
        layout.addStretch(1)
        self.step_name.textEdited.connect(self._mark_dirty)
        self.step_timeout.valueChanged.connect(self._mark_dirty)
        return page

    def _build_transition_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(2, 4, 2, 8)
        form = QFormLayout()
        self.from_step = QComboBox(page)
        self.to_step = QComboBox(page)
        self.guard_kind = QComboBox(page)
        for text, value in (
            ("Always", "always"),
            ("Digital input level", "level"),
            ("Rising edge", "rising"),
            ("Falling edge", "falling"),
            ("Timer", "timer"),
            ("Payload result", "payload_result"),
            ("Condition group (AND/OR)", "group"),
        ):
            self.guard_kind.addItem(text, value)
        form.addRow("From Step", self.from_step)
        form.addRow("To Step", self.to_step)
        form.addRow("Guard type", self.guard_kind)
        layout.addLayout(form)

        self.guard_pages = QStackedWidget(page)
        self.simple_guard_page = self._build_simple_guard_page()
        self.payload_result_page = self._build_payload_result_page()
        self.group_guard_page = self._build_group_guard_page()
        self.guard_pages.addWidget(QWidget(self.guard_pages))
        self.guard_pages.addWidget(self.simple_guard_page)
        self.guard_pages.addWidget(self.payload_result_page)
        self.guard_pages.addWidget(self.group_guard_page)
        layout.addWidget(self.guard_pages)

        limits = QFormLayout()
        self.stable_ms = QSpinBox(page)
        self.stable_ms.setRange(0, 5000)
        self.stable_ms.setSuffix(" ms")
        self.wait_timeout = QSpinBox(page)
        self.wait_timeout.setRange(1, 600_000)
        self.wait_timeout.setSuffix(" ms")
        self.priority = QSpinBox(page)
        self.priority.setRange(0, 65_535)
        limits.addRow("Stable interval", self.stable_ms)
        limits.addRow("Wait timeout", self.wait_timeout)
        limits.addRow("Branch priority", self.priority)
        layout.addLayout(limits)
        note = QLabel("Lower priority values are checked first when a Step has multiple outgoing Transitions.", page)
        note.setProperty("uiRole", "secondary-text")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)

        self.from_step.currentIndexChanged.connect(self._mark_dirty)
        self.to_step.currentIndexChanged.connect(self._mark_dirty)
        self.guard_kind.currentIndexChanged.connect(self._guard_kind_changed)
        self.stable_ms.valueChanged.connect(self._mark_dirty)
        self.wait_timeout.valueChanged.connect(self._mark_dirty)
        self.priority.valueChanged.connect(self._mark_dirty)
        return page

    def _build_simple_guard_page(self) -> QWidget:
        page = QWidget(self)
        form = QFormLayout(page)
        self.channel = QSpinBox(page)
        self.channel.setRange(1, 16)
        self.expected = QComboBox(page)
        self.expected.addItem("ON", True)
        self.expected.addItem("OFF", False)
        self.timer_duration = QSpinBox(page)
        self.timer_duration.setRange(1, 600_000)
        self.timer_duration.setSuffix(" ms")
        form.addRow("Digital input", self.channel)
        form.addRow("Expected level", self.expected)
        form.addRow("Timer duration", self.timer_duration)
        self.channel.valueChanged.connect(self._mark_dirty)
        self.expected.currentIndexChanged.connect(self._mark_dirty)
        self.timer_duration.valueChanged.connect(self._mark_dirty)
        return page

    def _build_group_guard_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        group_form = QFormLayout()
        self.group_op = QComboBox(page)
        self.group_op.addItem("All conditions (AND)", "and")
        self.group_op.addItem("Any condition (OR)", "or")
        self.group_op.setAccessibleName("Condition group operator")
        group_form.addRow("Combine as", self.group_op)
        layout.addLayout(group_form)
        self.group_help = QLabel(
            "Add at least two conditions. AND requires all; OR requires any one. Add group to nest a parenthesized AND/OR expression.",
            page,
        )
        self.group_help.setProperty("uiRole", "secondary-text")
        self.group_help.setWordWrap(True)
        layout.addWidget(self.group_help)
        self.conditions = QListWidget(page)
        self.conditions.setMinimumHeight(100)
        self.conditions.setAccessibleName("Transition condition list")
        layout.addWidget(self.conditions)
        row = QGridLayout()
        self.add_condition = QPushButton("Add condition", page)
        self.add_group = QPushButton("Add group", page)
        self.edit_condition = QPushButton("Edit condition", page)
        self.remove_condition = QPushButton("Remove", page)
        self.add_condition.setAccessibleName("Add condition to AND/OR group")
        self.add_condition.setToolTip("Add a digital input, edge, timer, or Always condition.")
        self.add_group.setAccessibleName("Add nested AND/OR group")
        self.add_group.setToolTip("Add a parenthesized group with its own AND/OR operator.")
        self.edit_condition.setAccessibleName("Edit selected group condition")
        self.edit_condition.setToolTip("Edit the selected condition or nested group.")
        self.remove_condition.setAccessibleName("Remove selected group condition")
        row.addWidget(self.add_condition, 0, 0)
        row.addWidget(self.add_group, 0, 1)
        row.addWidget(self.edit_condition, 1, 0)
        row.addWidget(self.remove_condition, 1, 1)
        layout.addLayout(row)
        self.group_op.currentIndexChanged.connect(self._mark_dirty)
        self.add_condition.clicked.connect(self._add_condition)
        self.add_group.clicked.connect(self._add_group)
        self.edit_condition.clicked.connect(self._edit_condition)
        self.remove_condition.clicked.connect(self._remove_condition)
        self.conditions.currentRowChanged.connect(self._update_condition_buttons)
        return page

    def _build_payload_result_page(self) -> QWidget:
        page = QWidget(self)
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self.payload_result = QComboBox(page)
        self.payload_result.setAccessibleName("Payload result condition")
        for result in ("underload", "good", "oversize", "overload"):
            self.payload_result.addItem(result.title(), result)
        form.addRow("Payload result", self.payload_result)
        layout.addLayout(form)
        self.payload_result_help = QLabel(
            "Supported by Studio-hosted execution. The source Step must end with a Move Z (counts) "
            "action with payload estimation enabled. "
            "Every outgoing Transition from that Step must use a direct Payload result condition, "
            "with each result used once. Legacy three-result charts request a controlled STOP if "
            "the estimate is Overload; add an explicit Overload path to route it.",
            page,
        )
        self.payload_result_help.setProperty("uiRole", "secondary-text")
        self.payload_result_help.setWordWrap(True)
        layout.addWidget(self.payload_result_help)
        layout.addStretch(1)
        self.payload_result.currentIndexChanged.connect(self._mark_dirty)
        return page

    def _load_steps(self, chart: SFCChart, transition: Transition):
        self.from_step.blockSignals(True)
        self.to_step.blockSignals(True)
        for combo in (self.from_step, self.to_step):
            combo.clear()
            for step in chart.steps:
                combo.addItem(f"{step.name} · {step.id}", step.id)
        self.from_step.setCurrentIndex(max(0, self.from_step.findData(transition.from_step_id)))
        self.to_step.setCurrentIndex(max(0, self.to_step.findData(transition.to_step_id)))
        self.from_step.blockSignals(False)
        self.to_step.blockSignals(False)

    def _load_guard(self, guard: Guard):
        self._original_guard = guard
        self._group_terms = list(guard.terms) if isinstance(guard, GuardGroup) else []
        self._guard_touched = False
        if isinstance(guard, GuardAlways):
            kind = "always"
        elif isinstance(guard, GuardLevel):
            kind = "level"
            self.channel.setValue(guard.channel)
            self.expected.setCurrentIndex(self.expected.findData(guard.expected))
        elif isinstance(guard, GuardEdge):
            kind = guard.kind
            self.channel.setValue(guard.channel)
        elif isinstance(guard, GuardTimer):
            kind = "timer"
            self.timer_duration.setValue(guard.duration_ms)
        elif isinstance(guard, GuardPayloadResult):
            kind = "payload_result"
            self.payload_result.setCurrentIndex(self.payload_result.findData(guard.result))
        else:
            kind = "group"
            self.group_op.setCurrentIndex(self.group_op.findData(guard.op))
            self._refresh_conditions()
        self.guard_kind.blockSignals(True)
        self.guard_kind.setCurrentIndex(max(0, self.guard_kind.findData(kind)))
        self.guard_kind.blockSignals(False)
        self._active_guard_kind = kind
        self._show_guard_page(kind)

    def _show_guard_page(self, kind: str):
        if kind == "group":
            self.guard_pages.setCurrentWidget(self.group_guard_page)
        elif kind == "payload_result":
            self.guard_pages.setCurrentWidget(self.payload_result_page)
        elif kind in ("level", "rising", "falling", "timer"):
            self.guard_pages.setCurrentWidget(self.simple_guard_page)
        else:
            self.guard_pages.setCurrentIndex(0)
        self.channel.setEnabled(kind in ("level", "rising", "falling"))
        self.expected.setEnabled(kind == "level")
        self.timer_duration.setEnabled(kind == "timer")
        self.payload_result.setEnabled(kind == "payload_result")

    def _guard_kind_changed(self, *_args):
        if self._loading:
            return
        kind = str(self.guard_kind.currentData())
        if kind == "group":
            if not self._group_terms:
                current_guard = self._current_simple_guard(self._active_guard_kind)
                if current_guard is not None:
                    self._group_terms.append(current_guard)
                self.group_op.setCurrentIndex(self.group_op.findData("and"))
            self._refresh_conditions()
        self._active_guard_kind = kind
        self._guard_touched = True
        self._show_guard_page(kind)
        self._mark_dirty()

    def _current_simple_guard(self, kind: str | None) -> Guard | None:
        """Capture the current simple editor values before showing the group page."""
        if kind == "level":
            return GuardLevel(self.channel.value(), bool(self.expected.currentData()))
        if kind in ("rising", "falling"):
            return GuardEdge(kind, self.channel.value())
        if kind == "timer":
            return GuardTimer(self.timer_duration.value())
        return None

    def _refresh_conditions(self):
        self.conditions.clear()
        for index, guard in enumerate(self._group_terms, start=1):
            item = QListWidgetItem(f"{index}. {guard_label(guard)}")
            item.setToolTip(_guard_expression(guard))
            item.setData(Qt.ItemDataRole.UserRole, index - 1)
            self.conditions.addItem(item)
        if self.conditions.count():
            self.conditions.setCurrentRow(0)
        self._update_condition_buttons()

    def _group_node_count(self) -> int:
        return 1 + sum(_guard_node_count(term) for term in self._group_terms)

    def _can_add_group_condition(self) -> bool:
        nodes_after_add = self._group_node_count() + 1
        still_needed = max(0, 2 - (len(self._group_terms) + 1))
        return nodes_after_add + still_needed <= _MAX_GUARD_NODES

    def _can_add_nested_group(self) -> bool:
        return self._group_node_count() + 3 <= _MAX_GUARD_NODES

    def _update_condition_buttons(self, *_args):
        row = self.conditions.currentRow()
        valid = 0 <= row < len(self._group_terms)
        self.edit_condition.setEnabled(valid)
        self.remove_condition.setEnabled(valid)
        self.add_condition.setEnabled(self._can_add_group_condition())
        self.add_group.setEnabled(self._can_add_nested_group())

    def _add_condition(self):
        if not self._can_add_group_condition():
            return
        dialog = GuardConditionDialog(parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._group_terms.append(dialog.guard)
            self._refresh_conditions()
            self.conditions.setCurrentRow(len(self._group_terms) - 1)
            self._guard_touched = True
            self._mark_dirty()

    def _add_group(self):
        if not self._can_add_nested_group():
            return
        dialog = GuardGroupDialog(
            parent=self,
            depth=1,
            nodes_before=self._group_node_count(),
        )
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.guard is not None:
            self._group_terms.append(dialog.guard)
            self._refresh_conditions()
            self.conditions.setCurrentRow(len(self._group_terms) - 1)
            self._guard_touched = True
            self._mark_dirty()

    def _edit_condition(self):
        row = self.conditions.currentRow()
        if not 0 <= row < len(self._group_terms):
            return
        guard = self._group_terms[row]
        if isinstance(guard, GuardGroup):
            dialog = GuardGroupDialog(
                guard,
                self,
                depth=1,
                nodes_before=self._group_node_count() - _guard_node_count(guard),
            )
        else:
            dialog = GuardConditionDialog(guard, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.guard is not None:
            self._group_terms[row] = dialog.guard
            self._refresh_conditions()
            self.conditions.setCurrentRow(row)
            self._guard_touched = True
            self._mark_dirty()

    def _remove_condition(self):
        row = self.conditions.currentRow()
        if 0 <= row < len(self._group_terms):
            del self._group_terms[row]
            self._refresh_conditions()
            self._guard_touched = True
            self._mark_dirty()

    def _show_actions(self, actions: tuple[ProgramNode, ...]):
        self.actions.clear()
        if not actions:
            self.actions.addItem("No entry actions")
            return
        for index, action in enumerate(actions, start=1):
            label = f"{index}. {action.type.replace('_', ' ').title()} · {action.id}"
            item = QListWidgetItem(label)
            item.setToolTip(label)
            self.actions.addItem(item)

    def _request_action_edit(self):
        if self._step is not None:
            step_id = self._step.id
            if self._dirty:
                self.apply_changes()
                if self._dirty:
                    return
            self.edit_actions_requested.emit(step_id)

    def _mark_dirty(self, *_args):
        if self._loading:
            return
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool):
        self._dirty = bool(dirty)
        enabled = self._selection is not None
        self.apply_button.setEnabled(enabled and self._dirty)
        self.delete_button.setEnabled(enabled)

    def apply_changes(self):
        if not self._dirty:
            return
        if self._step is not None:
            name = self.step_name.text().strip()
            if not name:
                self.step_name.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            self.step_applied.emit(
                Step(self._step.id, name, self._step.entry_actions, self.step_timeout.value())
            )
            return
        if self._transition is None:
            return
        guard = self._build_guard()
        if guard is None:
            return
        source_id = self.from_step.currentData()
        target_id = self.to_step.currentData()
        if source_id is None or target_id is None:
            return
        self.transition_applied.emit(
            Transition(
                self._transition.id,
                str(source_id),
                str(target_id),
                guard,
                self.stable_ms.value(),
                self.wait_timeout.value(),
                self.priority.value(),
            )
        )

    def _build_guard(self) -> Guard | None:
        kind = self.guard_kind.currentData()
        if kind == "always":
            return GuardAlways()
        if kind == "level":
            return GuardLevel(self.channel.value(), bool(self.expected.currentData()))
        if kind in ("rising", "falling"):
            return GuardEdge(str(kind), self.channel.value())
        if kind == "timer":
            return GuardTimer(self.timer_duration.value())
        if kind == "payload_result":
            return GuardPayloadResult(str(self.payload_result.currentData()))
        if kind == "group":
            if len(self._group_terms) < 2:
                QMessageBox.information(self, "Condition group", "Add at least two conditions to form an AND/OR group.")
                return None
            guard = GuardGroup(str(self.group_op.currentData()), tuple(self._group_terms))
            if (
                _guard_node_count(guard) > _MAX_GUARD_NODES
                or _guard_max_depth(guard) >= _MAX_GUARD_DEPTH
                or not _guard_groups_valid(guard)
            ):
                QMessageBox.information(
                    self,
                    "Condition group",
                    f"Groups need at least two conditions and are limited to {_MAX_GUARD_DEPTH} levels and {_MAX_GUARD_NODES} guard nodes.",
                )
                return None
            return guard
        return self._original_guard

    def _delete_selection(self):
        if self._selection is not None:
            self.delete_requested.emit(*self._selection)


__all__ = ["GuardConditionDialog", "GuardGroupDialog", "SFCInspector", "guard_label"]
