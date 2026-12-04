"""Dock layout and controller shell for the industrial SCARA workspace."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDockWidget,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .industrial_theme import apply_role, configure_table, icon
from .payload_workspace import PayloadWorkspace


def _sidebar_icon(name: str) -> QIcon:
    """Use a white icon while selected against the saturated blue menu row."""
    source = icon(name)
    pixmap = source.pixmap(QSize(20, 20))
    selected = QPixmap(pixmap.size())
    selected.fill(Qt.GlobalColor.transparent)
    painter = QPainter(selected)
    painter.drawPixmap(0, 0, pixmap)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(selected.rect(), Qt.GlobalColor.white)
    painter.end()
    result = QIcon(source)
    result.addPixmap(selected, QIcon.Mode.Selected)
    return result


class _SidebarNavigationTree(QTreeWidget):
    """Keep the tree model while presenting expandable menu rows with right chevrons."""

    NAV_ROLE = int(Qt.ItemDataRole.UserRole)

    def mousePressEvent(self, event) -> None:
        point = event.position().toPoint()
        item = self.itemAt(point)
        if item is not None and item.childCount():
            target = item.data(0, self.NAV_ROLE) or {}
            row = self.visualItemRect(item)
            on_chevron = point.x() >= self.viewport().width() - 36
            if target.get("category") or (row.contains(point) and on_chevron):
                item.setExpanded(not item.isExpanded())
                self.viewport().update()
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(QPen(QColor("#526171"), 1.6, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

        def draw_children(parent_index) -> None:
            model = self.model()
            for row_index in range(model.rowCount(parent_index)):
                index = model.index(row_index, 0, parent_index)
                item = self.itemFromIndex(index)
                if item is None:
                    continue
                rect = self.visualRect(index)
                if item.childCount() and rect.isValid():
                    x = self.viewport().width() - 18
                    y = rect.center().y()
                    if item.isExpanded():
                        painter.drawLine(x - 4, y - 2, x, y + 2)
                        painter.drawLine(x, y + 2, x + 4, y - 2)
                    else:
                        painter.drawLine(x - 2, y - 4, x + 2, y)
                        painter.drawLine(x + 2, y, x - 2, y + 4)
                if item.isExpanded():
                    draw_children(index)

        draw_children(self.rootIndex())
        painter.end()


class _ElidedStatusLabel(QLabel):
    """Keep long endpoint text available as a tooltip without clipping the bar."""

    def paintEvent(self, event):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width())
        )
        painter.drawText(
            self.contentsRect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text
        )


_NAVIGATION_STYLESHEET = """
    QTreeWidget#industrialProjectTree {
        background: #F1F3F5;
        alternate-background-color: #F1F3F5;
        border: 0;
        outline: 0;
        selection-background-color: #006EE6;
        selection-color: #FFFFFF;
    }
    QTreeWidget#industrialProjectTree::item {
        min-height: 44px;
        padding: 0 10px;
        margin: 2px 6px;
        border: 0;
        border-radius: 4px;
    }
    QTreeWidget#industrialProjectTree::item:hover:!selected {
        background: #E6ECF2;
    }
    QTreeWidget#industrialProjectTree::item:selected {
        background: #006EE6;
        color: #FFFFFF;
        border-left: 3px solid #005FC9;
        padding-left: 7px;
        font-weight: 600;
    }
    QTreeWidget#industrialProjectTree:focus {
        border: 1px solid #245E8F;
    }
    QTreeWidget#industrialProjectTree::branch {
        background: transparent;
        border-image: none;
    }
    QTreeWidget#industrialProjectTree::branch:selected {
        background: #F1F3F5;
    }
"""


class IndustrialWorkspace:
    """Compose existing single-instance workspaces into the dock-based shell."""

    LAYOUT_VERSION = 3
    NAV_ROLE = int(Qt.ItemDataRole.UserRole)

    def __init__(self, window):
        self.window = window
        self._syncing_navigation = False
        self._selected_navigation_key = "nav_program"
        self._properties_auto_hidden_for_width = False
        self._program_kind = "sequence"
        self._language = window.language
        self._sequence_properties_visible: bool | None = None
        self._sequence_properties_auto_hidden_for_width = False
        self._sfc_workbench = None
        self.sfc_inspector = None
        self._context_labels: dict[str, QLabel] = {}
        self._page_items: dict[str, QTreeWidgetItem] = {}
        self._navigation_categories: dict[str, QTreeWidgetItem] = {}
        self._direct_controls = self._direct_action_buttons()

        self._configure_legacy_pages()
        self.payload_workspace = PayloadWorkspace(
            window.workspace_tabs,
            panel_provider=lambda: window.direct_psoc_panel,
        )
        self.payload_tab_index = window.workspace_tabs.addTab(
            self.payload_workspace, self.payload_workspace.navigation_title()
        )
        self._build_controller_dock()
        self._build_project_dock()
        window.direct_psoc_panel.tabs.currentChanged.connect(
            self._sync_from_direct_tab
        )
        window.direct_psoc_panel.tabs.tabBar().tabBarClicked.connect(
            self._sync_from_direct_tab
        )
        window.legacy_telemetry_view.tabs.currentChanged.connect(
            self._sync_from_legacy_telemetry_tab
        )
        window.legacy_telemetry_view.tabs.tabBar().tabBarClicked.connect(
            self._sync_from_legacy_telemetry_tab
        )
        window.monitor_tabs.currentChanged.connect(self._sync_from_monitor_tab)
        window.monitor_tabs.tabBar().tabBarClicked.connect(self._sync_from_monitor_tab)
        self._build_properties_dock()
        self._attach_messages_dock()
        self._set_default_dock_areas()
        window.workspace_tabs.currentChanged.connect(self.sync_to_workspace)
        self._update_controller_layout()
        self.set_language(window.language)
        self.refresh_controller_controls()

    def on_window_resized(self) -> None:
        self._update_controller_layout()
        self._apply_properties_width_policy()
        if (
            self._program_kind == "sequence"
            and self._properties_auto_hidden_for_width
            and self.window.width() >= 1200
        ):
            self._properties_auto_hidden_for_width = False
            self.properties_dock.show()

    def _apply_properties_width_policy(self) -> None:
        minimum = 300 if self.window.width() >= 1200 else 0
        if self.properties_dock.minimumWidth() != minimum:
            self.properties_dock.setMinimumWidth(minimum)
        if minimum and self.properties_dock.isVisible() and self.properties_dock.width() < minimum:
            self.window.resizeDocks(
                [self.properties_dock], [minimum], Qt.Orientation.Horizontal
            )

    def _configure_legacy_pages(self) -> None:
        window = self.window
        window.workspace_tabs.tabBar().hide()
        window.workspace_tabs.setDocumentMode(True)
        window.workspace_tabs.setUsesScrollButtons(False)
        window.simulation_toolbar.hide()
        window.removeToolBar(window.program_toolbar)
        window.removeToolBar(window.simulation_toolbar)
        window.file_toolbar.show()
        window.program_toolbar.hide()
        for key, icon_name in (("new", "new"), ("open", "open"), ("save", "save")):
            window.buttons[key].setIcon(icon(icon_name))
        window.simulation_workspace.hide()

        window.program_controls.hide()
        window.connect_monitor_button.hide()
        window.disconnect_monitor_button.hide()
        for button, name in (
            (window.program_connect_button, "connect"),
            (window.program_disconnect_button, "disconnect"),
            (window.program_arm_button, "enable"),
            (window.program_disarm_button, "disable"),
            (window.program_reset_fault_button, "reset"),
        ):
            button.setIcon(icon(name))
        if window.direct_psoc_panel is not None:
            embedded = getattr(window.direct_psoc_panel, "set_embedded_controls", None)
            if callable(embedded):
                embedded(True)
            else:
                for button in self._direct_controls.values():
                    button.hide()

        execution_stop = getattr(window.execution_status_panel, "stop_button", None)
        if execution_stop is not None:
            execution_stop.hide()

    def _build_controller_dock(self) -> None:
        window = self.window
        self.controller_dock = QDockWidget(window._workspace_copy("controller_title"), window)
        self.controller_dock.setObjectName("industrialControllerDock")
        self.controller_dock.setAllowedAreas(Qt.DockWidgetArea.TopDockWidgetArea)
        self.controller_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self.controller_dock.setTitleBarWidget(QWidget(self.controller_dock))

        container = QFrame(self.controller_dock)
        container.setObjectName("industrialControllerBar")
        controller_layout = QVBoxLayout(container)
        controller_layout.setContentsMargins(8, 4, 8, 4)
        controller_layout.setSpacing(2)
        self._controller_primary_row = QWidget(container)
        self._controller_primary_row.setMinimumHeight(36)
        self._controller_primary_layout = QHBoxLayout(self._controller_primary_row)
        self._controller_primary_layout.setContentsMargins(0, 0, 0, 0)
        self._controller_primary_layout.setSpacing(4)
        self._controller_secondary_row = QWidget(container)
        self._controller_secondary_row.setMinimumHeight(36)
        self._controller_secondary_layout = QHBoxLayout(self._controller_secondary_row)
        self._controller_secondary_layout.setContentsMargins(0, 0, 0, 0)
        self._controller_secondary_layout.setSpacing(4)
        controller_layout.addWidget(self._controller_primary_row)
        controller_layout.addWidget(self._controller_secondary_row)
        self._controller_separator = QFrame(container)
        self._controller_separator.setFrameShape(QFrame.Shape.VLine)
        self._controller_separator.setFrameShadow(QFrame.Shadow.Plain)
        self._controller_actions = []

        window.editor.execution_mode_label.setParent(container)
        window.editor.mode_combo.setParent(container)

        for name, widget in (
            ("connect", window.program_connect_button),
            ("disconnect", window.program_disconnect_button),
            ("enable", window.program_arm_button),
            ("disable", window.program_disarm_button),
            ("reset_fault", window.program_reset_fault_button),
        ):
            widget.setObjectName(f"controller{''.join(part.title() for part in name.split('_'))}Button")
            apply_role(widget, "primary" if name in ("connect", "enable") else "secondary")
            widget.setParent(container)
            self._controller_actions.append(widget)

        window.program_control_status_label.setWordWrap(False)
        window.program_control_status_label.setMinimumWidth(0)
        window.program_control_status_label.setParent(container)
        status = _ElidedStatusLabel(container)
        status.setObjectName("programControlStatus")
        status.setWordWrap(False)
        status.setMinimumWidth(0)
        status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status.setToolTip(window.program_control_status_label.toolTip())
        self.program_status_label = status

        self.properties_toggle_button = QPushButton(container)
        self.properties_toggle_button.setObjectName("propertiesDockToggle")
        self.properties_toggle_button.setIcon(icon("properties"))
        self.properties_toggle_button.clicked.connect(self.toggle_properties)
        apply_role(self.properties_toggle_button, "secondary")
        self._properties_toolbar_button = self.properties_toggle_button

        window.sequence_execute_button.setObjectName("controllerRunSequenceButton")
        window.sequence_execute_button.setIcon(icon("run_light"))
        apply_role(window.sequence_execute_button, "primary")
        for action in window.program_toolbar.actions():
            if window.program_toolbar.widgetForAction(action) is window.sequence_execute_button:
                window.program_toolbar.removeAction(action)
                break
        window.sequence_execute_button.setParent(container)
        self._run_toolbar_button = window.sequence_execute_button

        self.stop_button = QPushButton("STOP ALL", container)
        self.stop_button.setObjectName("controllerStopButton")
        self.stop_button.setIcon(icon("stop_light"))
        self.stop_button.setAccessibleName("STOP ALL")
        self.stop_button.setToolTip(window._workspace_copy("controller_stop_unavailable"))
        self.stop_button.clicked.connect(self._click_stop_source)
        apply_role(self.stop_button, "stop")
        self.stop_button.setMinimumHeight(36)
        self.stop_button.setMinimumWidth(max(64, self.stop_button.sizeHint().width()))
        self._controller_separator.show()
        self._controller_mode_widgets = (
            window.editor.execution_mode_label,
            window.editor.mode_combo,
            self._controller_separator,
        )
        self._controller_status_widgets = (
            self.program_status_label,
            self._properties_toolbar_button,
            self._run_toolbar_button,
            self.stop_button,
        )
        self._controller_primary_widgets = (
            *self._controller_mode_widgets,
            *self._controller_actions,
        )
        self.program_status_label.setAccessibleName(window.program_control_status_label.text())
        self.program_status_label.setToolTip(window.program_control_status_label.text())
        window.program_control_status_label.hide()

        self.controller_dock.setWidget(container)
        window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, self.controller_dock)

    def _update_controller_layout(self) -> None:
        primary = getattr(self, "_controller_primary_layout", None)
        secondary = getattr(self, "_controller_secondary_layout", None)
        if primary is None or secondary is None:
            return
        for layout in (primary, secondary):
            while layout.count():
                item = layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.setParent(self.controller_dock.widget())
        compact = self.window.width() < 1450
        if compact:
            for widget in self._controller_primary_widgets:
                primary.addWidget(widget)
            primary.addStretch(1)
            self.program_status_label.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            secondary.addWidget(self.program_status_label, 1)
            for widget in self._controller_status_widgets[1:]:
                secondary.addWidget(widget)
            self._controller_secondary_row.show()
        else:
            for widget in self._controller_primary_widgets:
                primary.addWidget(widget)
            self.program_status_label.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            primary.addWidget(self.program_status_label, 1)
            for widget in self._controller_status_widgets[1:]:
                primary.addWidget(widget)
            self._controller_secondary_row.hide()
        for widget in (*self._controller_primary_widgets, *self._controller_status_widgets):
            widget.show()

    @staticmethod
    def _separator(layout: QHBoxLayout, parent: QWidget) -> None:
        separator = QFrame(parent)
        separator.setFrameShape(QFrame.Shape.VLine)
        separator.setFrameShadow(QFrame.Shadow.Plain)
        layout.addWidget(separator)

    def _build_project_dock(self) -> None:
        window = self.window
        self.project_dock = QDockWidget(window._workspace_copy("project_title"), window)
        self.project_dock.setObjectName("industrialProjectDock")
        self.project_dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea)
        self.project_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        self.project_tree = _SidebarNavigationTree(self.project_dock)
        self.project_tree.setObjectName("industrialProjectTree")
        self.project_tree.setHeaderHidden(True)
        self.project_tree.setRootIsDecorated(True)
        self.project_tree.setUniformRowHeights(True)
        self.project_tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        configure_table(self.project_tree)
        self.project_tree.setAlternatingRowColors(False)
        self.project_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.project_tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.project_tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.project_tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.project_tree.setIconSize(QSize(20, 20))
        self.project_tree.setAccessibleName("Workspace navigation")
        self.project_tree.setAccessibleDescription(
            "Expand Program, Controller, Monitor, or Settings to choose a workspace."
        )
        self.project_tree.setStyleSheet(
            f"{self.project_tree.styleSheet()}\n{_NAVIGATION_STYLESHEET}"
        )
        self.project_tree.currentItemChanged.connect(self._navigate_item)
        self._populate_project_tree()
        self.project_dock.setWidget(self.project_tree)
        self.project_dock.setMinimumWidth(240)
        window.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.project_dock)
        window.resizeDocks([self.project_dock], [240], Qt.Orientation.Horizontal)

    def _populate_project_tree(self) -> None:
        window = self.window
        self.project_tree.clear()
        self._page_items.clear()
        self._navigation_categories.clear()
        root = QTreeWidgetItem([window._workspace_copy("project_root")])
        root.setIcon(0, icon("folder"))
        self.project_tree.addTopLevelItem(root)

        def add(
            parent, key: str, icon_name: str, *, workspace=None, monitor_tab=None,
            direct_tab=None, telemetry_tab=None,
        ):
            text = self._navigation_label(key)
            item = QTreeWidgetItem([text])
            item.setIcon(0, _sidebar_icon(icon_name))
            item.setToolTip(0, item.text(0))
            item.setData(0, self.NAV_ROLE, {
                "workspace": workspace,
                "monitor_tab": monitor_tab,
                "direct_tab": direct_tab,
                "telemetry_tab": telemetry_tab,
                "key": key,
            })
            parent.addChild(item)
            self._page_items[key] = item
            return item

        def add_category(parent, section: str, label_key: str, icon_name: str):
            item = QTreeWidgetItem([window._workspace_copy(label_key)])
            item.setIcon(0, _sidebar_icon(icon_name))
            item.setData(0, self.NAV_ROLE, {"category": True, "section": section})
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            item.setToolTip(0, item.text(0))
            category_font = item.font(0)
            category_font.setBold(True)
            item.setFont(0, category_font)
            parent.addChild(item)
            self._navigation_categories[section] = item
            return item

        program = add_category(root, "program", "nav_group_program", "program")
        add(program, "nav_program", "program", workspace=window.program_workspace)
        add(program, "nav_teach", "teach", workspace=window.teach_workspace)

        controller = add_category(root, "controller", "nav_controller", "folder")
        io_item = add(
            controller, "nav_io", "io", workspace=window.direct_psoc_panel,
            direct_tab=0, telemetry_tab=1,
        )
        add(
            io_item, "nav_digital_io", "io", workspace=window.direct_psoc_panel,
            direct_tab=0, telemetry_tab=1,
        )
        add(
            io_item, "nav_analog_io", "io", workspace=window.direct_psoc_panel,
            direct_tab=1, telemetry_tab=2,
        )
        add(
            controller, "nav_drives", "drive", workspace=window.direct_psoc_panel,
            direct_tab=2, telemetry_tab=0,
        )
        add(
            controller, "nav_home_speed", "drive", workspace=window.direct_psoc_panel,
            direct_tab=5,
        )

        monitor = add_category(root, "monitor", "nav_group_monitor", "monitor")
        add(monitor, "nav_monitor", "monitor", workspace=window.monitor_workspace, monitor_tab=0)
        add(monitor, "nav_trends", "monitor", workspace=window.monitor_workspace, monitor_tab=1)
        data_collection = add_category(
            monitor, "data_collection", "nav_data_collection", "monitor"
        )
        add(data_collection, "nav_payload", "monitor", workspace=self.payload_workspace)
        add(
            monitor, "nav_diagnostics", "diagnostics",
            workspace=window.direct_psoc_panel, direct_tab=3, telemetry_tab=0,
        )

        settings = add_category(root, "settings", "nav_group_settings", "parameters")
        add(settings, "nav_profile", "teach", workspace=window.monitor_workspace, monitor_tab=2)
        add(
            settings, "nav_parameters", "parameters",
            workspace=window.monitor_workspace, monitor_tab=3,
        )
        root.setExpanded(True)
        program.setExpanded(True)
        controller.setExpanded(True)
        io_item.setExpanded(True)
        monitor.setExpanded(True)
        settings.setExpanded(True)
        # Keep the project root in the model for compatibility and localization,
        # but show its children as the first menu rows instead of a folder tree.
        self.project_tree.setRootIndex(self.project_tree.indexFromItem(root))
        self.project_tree.setCurrentItem(self._page_items["nav_program"])

    def _build_properties_dock(self) -> None:
        window = self.window
        self.properties_dock = QDockWidget(window._workspace_copy("properties_title"), window)
        self.properties_dock.setObjectName("industrialPropertiesDock")
        self.properties_dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea)
        self.properties_dock.setMinimumWidth(300 if window.width() >= 1200 else 0)
        self.properties_dock.setFeatures(
            QDockWidget.DockWidgetFeature.DockWidgetClosable
            | QDockWidget.DockWidgetFeature.DockWidgetMovable
        )
        content = QWidget(self.properties_dock)
        self.properties_layout = QVBoxLayout(content)
        self.properties_layout.setContentsMargins(8, 8, 8, 8)
        self.properties_layout.setSpacing(8)
        self.sequence_inspector = None
        take_inspector = getattr(window.editor, "take_inspector_widget", None)
        if callable(take_inspector):
            self.sequence_inspector = take_inspector()
            if self.sequence_inspector is not None:
                self.properties_layout.addWidget(self.sequence_inspector, 1)
        for key in (
            "nav_program", "nav_teach", "nav_io", "nav_digital_io", "nav_analog_io", "nav_drives", "nav_monitor",
            "nav_trends", "nav_profile", "nav_diagnostics", "nav_parameters", "nav_home_speed",
            "nav_payload",
        ):
            label = QLabel(self._context_text(key), content)
            label.setWordWrap(True)
            label.setObjectName("propertiesContext")
            apply_role(label, "secondary-text")
            self._context_labels[key] = label
            if key == "nav_program" and self.sequence_inspector is not None:
                self.properties_layout.addWidget(label)
            else:
                self.properties_layout.addWidget(label)
                if key != "nav_program":
                    label.hide()
        self._properties_bottom_stretch_index = self.properties_layout.count()
        self.properties_layout.addStretch(1)
        self.properties_dock.setWidget(content)
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.properties_dock)

        signal = getattr(window.editor, "inspector_requested", None)
        if signal is not None and hasattr(signal, "connect"):
            signal.connect(self.show_properties)

    @staticmethod
    def _program_kind_label(kind: str, language: str | None = None) -> str:
        if language is None:
            language = "en"
        labels = {
            "welcome": {"en": "Program", "th": "โปรแกรม"},
            "sequence": {"en": "Sequence", "th": "ลำดับงาน"},
            "sfc": {"en": "SFC", "th": "SFC"},
        }
        return labels[kind]["th" if language == "th" else "en"]

    def _navigation_label(self, key: str, language: str | None = None) -> str:
        language = language or self._language
        if key == "nav_program":
            return self._program_kind_label(self._program_kind, language)
        if key == "nav_monitor":
            return self.window._workspace_copy("nav_status", language)
        if key == "nav_payload":
            return self.payload_workspace.navigation_title(language)
        if key == "nav_profile" and language != "th":
            return "Install Profile"
        return self.window._workspace_copy(key, language)

    def _update_program_item_label(self, language: str | None = None) -> None:
        item = self._page_items.get("nav_program")
        if item is not None:
            item.setText(
                0,
                self._program_kind_label(
                    self._program_kind, language or self._language
                ),
            )
            item.setToolTip(0, item.text(0))

    def _attach_sfc_workbench(self, workbench) -> None:
        if workbench is None or workbench is self._sfc_workbench:
            return
        editor = getattr(workbench, "editor", None)
        take_inspector = getattr(editor, "take_inspector_widget", None)
        if not callable(take_inspector):
            return

        inspector = take_inspector()
        self._sfc_workbench = workbench
        if inspector is not None:
            self.sfc_inspector = inspector
            self.properties_layout.insertWidget(0, inspector, 1)

        signal = getattr(editor, "inspector_requested", None)
        if signal is not None and hasattr(signal, "connect"):
            signal.connect(self.show_properties)

    def set_program_kind(self, kind: str, workbench=None) -> None:
        """Update the selected program context without recreating its editor."""
        if kind not in {"welcome", "sequence", "sfc"}:
            raise ValueError(f"unsupported program kind: {kind!r}")

        previous = self._program_kind
        if previous == "sequence" and kind != "sequence":
            self._sequence_properties_visible = not self.properties_dock.isHidden()
            self._sequence_properties_auto_hidden_for_width = (
                self._properties_auto_hidden_for_width
            )

        if kind == "sfc":
            self._attach_sfc_workbench(workbench)

        self._program_kind = kind
        self._update_program_item_label()

        if kind == "sequence":
            if previous != "sequence" and self._sequence_properties_visible is not None:
                self._properties_auto_hidden_for_width = (
                    self._sequence_properties_auto_hidden_for_width
                )
                self.properties_dock.setVisible(self._sequence_properties_visible)
                if (
                    self._properties_auto_hidden_for_width
                    and self.window.width() >= 1200
                ):
                    self._properties_auto_hidden_for_width = False
                    self.properties_dock.show()
        elif previous != kind:
            self._properties_auto_hidden_for_width = False
            self.properties_dock.hide()

        self._show_context(self._selected_navigation_key)

    def _attach_messages_dock(self) -> None:
        window = self.window
        window.log_dock.setWindowTitle(window._workspace_copy("messages_title"))
        window.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, window.log_dock)
        self.messages_dock = window.log_dock

    def _set_default_dock_areas(self) -> None:
        window = self.window
        window.resizeDocks([self.project_dock], [240], Qt.Orientation.Horizontal)
        window.resizeDocks([self.properties_dock], [300], Qt.Orientation.Horizontal)
        window.resizeDocks([self.messages_dock], [125], Qt.Orientation.Vertical)
        if window.width() < 1200:
            self.properties_dock.hide()
            self._properties_auto_hidden_for_width = True
        self.messages_dock.hide()

    def _context_text(self, key: str, language: str | None = None) -> str:
        window = self.window
        if key == "nav_payload":
            return self.payload_workspace.context_description(language)
        text = window._workspace_copy(f"properties_{key}", language)
        if key == "nav_parameters" and window.editor.execution_mode == "direct_psoc":
            text = f"{text}\n{window._workspace_copy('direct_parameters_unavailable', language)}"
        return text

    def refresh_backend_context(self) -> None:
        self._show_context(self._selected_navigation_key)

    def _navigate_item(self, current: QTreeWidgetItem | None, _previous=None) -> None:
        if self._syncing_navigation or current is None:
            return
        target = current.data(0, self.NAV_ROLE)
        if not isinstance(target, dict) or target.get("category"):
            return
        self._syncing_navigation = True
        try:
            self._selected_navigation_key = target["key"]
            self._apply_navigation_target(target)
        finally:
            self._syncing_navigation = False

    @staticmethod
    def _expand_navigation_ancestors(item: QTreeWidgetItem) -> None:
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()

    def _select_navigation_key(self, key: str) -> None:
        item = self._page_items.get(key)
        if item is None:
            return
        if self._selected_navigation_key == key and self.project_tree.currentItem() is item:
            return
        self._selected_navigation_key = key
        self._expand_navigation_ancestors(item)
        self._syncing_navigation = True
        try:
            self.project_tree.setCurrentItem(item)
        finally:
            self._syncing_navigation = False
        self._show_context(key)

    def _sync_from_direct_tab(self, index: int) -> None:
        window = self.window
        if (
            self._syncing_navigation
            or window.workspace_tabs.currentWidget() is not window.direct_psoc_panel
        ):
            return
        key = {
            0: "nav_digital_io",
            1: "nav_analog_io",
            2: "nav_drives",
            3: "nav_diagnostics",
            4: "nav_trends",
            5: "nav_home_speed",
        }.get(index)
        if key is not None:
            self._select_navigation_key(key)

    def _sync_from_legacy_telemetry_tab(self, index: int) -> None:
        window = self.window
        if (
            self._syncing_navigation
            or window.workspace_tabs.currentWidget() is not window.monitor_workspace
            or window.monitor_tabs.currentWidget() is not window.legacy_telemetry_scroll
        ):
            return
        key = {1: "nav_digital_io", 2: "nav_analog_io"}.get(index)
        if index == 0:
            if self._selected_navigation_key in {"nav_drives", "nav_diagnostics"}:
                key = self._selected_navigation_key
            else:
                key = "nav_drives"
        if key is not None:
            self._select_navigation_key(key)

    def _sync_from_monitor_tab(self, index: int) -> None:
        window = self.window
        if (
            self._syncing_navigation
            or window.workspace_tabs.currentWidget() is not window.monitor_workspace
        ):
            return
        key = {
            0: "nav_monitor",
            1: "nav_trends",
            2: "nav_profile",
            3: "nav_parameters",
        }.get(index)
        if key is not None:
            self._select_navigation_key(key)

    def _navigation_destination(self, target: dict) -> tuple[QWidget | None, int | None, int | None, int | None]:
        window = self.window
        if target.get("key") == "nav_home_speed" and window.direct_psoc_panel.backend_mode != "direct_psoc":
            return None, None, None, None
        if target.get("key") == "nav_trends":
            return window.direct_psoc_panel, None, 4, None
        if target.get("direct_tab") is not None:
            return window.direct_psoc_panel, None, target["direct_tab"], None
        return (
            target.get("workspace"), target.get("monitor_tab"),
            target.get("direct_tab"), None,
        )

    def _apply_navigation_target(self, target: dict) -> None:
        window = self.window
        workspace, monitor_tab, direct_tab, telemetry_tab = self._navigation_destination(target)
        if workspace is None:
            return
        window.workspace_tabs.setCurrentWidget(workspace)
        if monitor_tab is not None:
            window.monitor_tabs.setCurrentIndex(monitor_tab)
        if direct_tab is not None:
            window.direct_psoc_panel.tabs.setCurrentIndex(direct_tab)
        if telemetry_tab is not None:
            window.legacy_telemetry_view.tabs.setCurrentIndex(telemetry_tab)
        self._show_context(target["key"])

    def _sync_selected_navigation(self) -> None:
        if self._syncing_navigation:
            return
        item = self._page_items.get(self._selected_navigation_key)
        if item is None:
            return
        target = item.data(0, self.NAV_ROLE)
        if not isinstance(target, dict):
            return
        self._syncing_navigation = True
        try:
            self._apply_navigation_target(target)
        finally:
            self._syncing_navigation = False

    def _show_context(self, key: str) -> None:
        on_program_page = key == "nav_program"
        sequence_inspector = getattr(self, "sequence_inspector", None)
        if sequence_inspector is not None:
            sequence_inspector.setVisible(on_program_page and self._program_kind == "sequence")
        sfc_inspector = getattr(self, "sfc_inspector", None)
        if sfc_inspector is not None:
            sfc_inspector.setVisible(on_program_page and self._program_kind == "sfc")
        properties_layout = getattr(self, "properties_layout", None)
        bottom_stretch_index = getattr(self, "_properties_bottom_stretch_index", None)
        if properties_layout is not None and bottom_stretch_index is not None:
            inspector_active = (
                on_program_page and self._program_kind in {"sequence", "sfc"}
            )
            properties_layout.setStretch(
                bottom_stretch_index, 0 if inspector_active else 1
            )
        for label in self._context_labels.values():
            label.hide()
        label = self._context_labels.get(key)
        if label is not None:
            label.setText(self._context_text(key))
            label.show()

    def sync_to_workspace(self, index: int) -> None:
        if self._syncing_navigation:
            return
        window = self.window
        widget = window.workspace_tabs.widget(index)
        if widget is None:
            return
        current_direct_tab = window.direct_psoc_panel.tabs.currentIndex()
        current_monitor_tab = window.monitor_tabs.currentIndex()
        current_telemetry_tab = window.legacy_telemetry_view.tabs.currentIndex()
        candidates = []
        for key, item in self._page_items.items():
            data = item.data(0, self.NAV_ROLE) or {}
            destination, monitor_tab, direct_tab, telemetry_tab = self._navigation_destination(data)
            if destination is not widget:
                continue
            if monitor_tab is not None and monitor_tab != current_monitor_tab:
                continue
            if direct_tab is not None and direct_tab != current_direct_tab:
                continue
            if telemetry_tab is not None and telemetry_tab != current_telemetry_tab:
                continue
            candidates.append((key, item))
        match = next((entry for entry in candidates if entry[0] == self._selected_navigation_key), None)
        if match is None and candidates:
            match = candidates[0]
        if match is not None:
            key, item = match
            self._selected_navigation_key = key
            self._expand_navigation_ancestors(item)
            self._syncing_navigation = True
            try:
                self.project_tree.setCurrentItem(item)
            finally:
                self._syncing_navigation = False
            self._show_context(key)

    def set_language(self, language: str) -> None:
        window = self.window
        self._language = language
        self.controller_dock.setWindowTitle(window._workspace_copy("controller_title", language))
        self.project_dock.setWindowTitle(window._workspace_copy("project_title", language))
        self.properties_dock.setWindowTitle(window._workspace_copy("properties_title", language))
        self.messages_dock.setWindowTitle(window._workspace_copy("messages_title", language))
        for item in self._page_items.values():
            key = item.data(0, self.NAV_ROLE)["key"]
            item.setText(0, self._navigation_label(key, language))
            item.setToolTip(0, item.text(0))
        self._update_program_item_label(language)
        for section, item in self._navigation_categories.items():
            label_key = {
                "program": "nav_group_program",
                "controller": "nav_controller",
                "monitor": "nav_group_monitor",
                "data_collection": "nav_data_collection",
                "settings": "nav_group_settings",
            }[section]
            item.setText(0, window._workspace_copy(label_key, language))
            item.setToolTip(0, item.text(0))
        root = self.project_tree.topLevelItem(0)
        if root is not None:
            root.setText(0, window._workspace_copy("project_root", language))
        self.properties_toggle_button.setText(window._workspace_copy("properties_toggle", language))
        self.properties_toggle_button.setToolTip(window._workspace_copy("properties_toggle_tip", language))
        self.stop_button.setText("STOP ALL")
        self.stop_button.setAccessibleName("STOP ALL")
        self.stop_button.setToolTip(window._workspace_copy("controller_stop_unavailable", language))
        self._update_context_language(language)
        window.workspace_tabs.setTabText(
            self.payload_tab_index, self.payload_workspace.navigation_title(language)
        )
        self.payload_workspace.set_language(language)
        self.refresh_controller_controls()

    def _update_context_language(self, language: str) -> None:
        for key, label in self._context_labels.items():
            label.setText(self._context_text(key, language))

    def _controller_source_buttons(self) -> dict[str, QPushButton]:
        window = self.window
        return {
            "connect": window.program_connect_button,
            "disconnect": window.program_disconnect_button,
            "enable": window.program_arm_button,
            "disable": window.program_disarm_button,
            "reset_fault": window.program_reset_fault_button,
        }

    def _direct_action_buttons(self) -> dict[str, QPushButton]:
        panel = getattr(self.window, "direct_psoc_panel", None)
        if panel is None:
            return {}
        public = getattr(panel, "embedded_action_buttons", None)
        if callable(public):
            result = public()
            if isinstance(result, dict):
                return result
        return {
            "connect": panel.connect_button,
            "disconnect": panel.disconnect_button,
            "enable": panel.arm_button,
            "disable": panel.disarm_button,
            "reset_fault": panel.reset_fault_button,
            "stop": panel.stop_button,
        }

    def click_direct_action(self, name: str) -> None:
        button = self._direct_controls.get(name)
        if button is not None and button.isEnabled():
            button.click()

    def _direct_activity_active(self) -> bool:
        direct = self.window.direct_psoc_panel
        return bool(
            direct.sequence_active
            or getattr(direct, "_armed", False)
            or getattr(direct, "_busy", False)
            or getattr(direct, "_action_waiting", False)
            or getattr(direct, "_home_offset_flow", None) is not None
            or getattr(direct, "_fault_reset_pending", False)
        )

    def _stop_source(self) -> QPushButton | None:
        direct = self.window.direct_psoc_panel
        direct_connected = bool(getattr(direct, "is_connected", False))
        if direct_connected or self._direct_activity_active():
            return self._direct_action_buttons().get("stop")
        codesys_stop = getattr(self.window.execution_status_panel, "stop_button", None)
        if codesys_stop is not None and codesys_stop.isEnabled():
            return codesys_stop
        return self._direct_action_buttons().get("stop") or codesys_stop

    def _click_stop_source(self) -> None:
        source = self._stop_source()
        if source is not None and source.isEnabled():
            source.click()

    def refresh_controller_controls(self) -> None:
        window = self.window
        direct = window.direct_psoc_panel
        home_speed_item = self._page_items["nav_home_speed"]
        home_speed_item.setHidden(direct.backend_mode != "direct_psoc")
        if home_speed_item.isHidden() and self._selected_navigation_key == "nav_home_speed":
            self._select_navigation_key("nav_drives")
        direct_connected = bool(getattr(direct, "is_connected", False))
        direct_active = self._direct_activity_active()
        editor_locked = bool(getattr(window.editor, "_execution_locked", False))
        settings_transaction_active = bool(
            getattr(window, "_settings_transaction_active", False)
        )
        mode_lock_reason = ""
        if direct_active:
            mode_lock_reason = window._workspace_copy("direct_mode_locked_active")
        elif direct_connected:
            mode_lock_reason = window._workspace_copy("direct_mode_locked_connected")
        elif settings_transaction_active:
            mode_lock_reason = window._workspace_copy("settings_transaction_backend_locked")
        window.editor.mode_combo.setEnabled(
            not editor_locked and not direct_connected and not direct_active
            and not settings_transaction_active
        )
        window.editor.mode_combo.setToolTip(mode_lock_reason)
        direct_tab = window.workspace_tabs.indexOf(direct)
        if direct_tab >= 0:
            window.workspace_tabs.setTabVisible(direct_tab, True)
        self._sync_selected_navigation()
        sources = self._controller_source_buttons()
        for name, button in sources.items():
            button.setEnabled(sources[name].isEnabled())
        for key, unsupported in (("enable", "arm"), ("disable", "disarm"), ("reset_fault", "reset_fault")):
            button = sources[key]
            direct_source = self._direct_action_buttons().get(key)
            if direct_source is not None:
                button.setEnabled(direct_source.isEnabled())
                button.setToolTip(direct_source.toolTip())
        run_enabled = window.sequence_execute_button.isEnabled()
        window.sequence_execute_button.setEnabled(run_enabled)
        stop_source = self._stop_source()
        self.stop_button.setEnabled(bool(stop_source is not None and stop_source.isEnabled()))
        self.stop_button.setToolTip(
            stop_source.toolTip() if stop_source is not None else
            window._workspace_copy("controller_stop_unavailable")
        )
        status = window.program_control_status_label.text()
        display_status = " · ".join(part for part in (mode_lock_reason, status) if part)
        self.program_status_label.setText(display_status)
        self.program_status_label.setAccessibleName(display_status)
        self.program_status_label.setToolTip(display_status)

    def toggle_properties(self) -> None:
        visible = not self.properties_dock.isHidden()
        self.properties_dock.setVisible(not visible)
        if self._program_kind == "sequence":
            self._properties_auto_hidden_for_width = False
            self._sequence_properties_visible = not visible
            self._sequence_properties_auto_hidden_for_width = False

    def show_properties(self) -> None:
        self.properties_dock.show()
        self.properties_dock.raise_()
        if self._program_kind == "sequence":
            self._properties_auto_hidden_for_width = False
            self._sequence_properties_visible = True
            self._sequence_properties_auto_hidden_for_width = False

    def reset_layout(self, *, show_messages: bool = True) -> None:
        window = self.window
        window.showNormal()
        self._apply_properties_width_policy()
        window.addToolBar(Qt.ToolBarArea.TopToolBarArea, window.file_toolbar)
        window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, self.controller_dock)
        window.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.project_dock)
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.properties_dock)
        window.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.messages_dock)
        window.resizeDocks([self.project_dock], [240], Qt.Orientation.Horizontal)
        window.resizeDocks([self.properties_dock], [300], Qt.Orientation.Horizontal)
        window.resizeDocks([self.messages_dock], [125], Qt.Orientation.Vertical)
        window.teach_splitter.setSizes([210, 450])
        self.project_dock.show()
        self._properties_auto_hidden_for_width = window.width() < 1200
        self._sequence_properties_auto_hidden_for_width = self._properties_auto_hidden_for_width
        self._sequence_properties_visible = not self._properties_auto_hidden_for_width
        self.properties_dock.setVisible(not self._properties_auto_hidden_for_width)
        if self._program_kind != "sequence":
            self._properties_auto_hidden_for_width = False
            self.properties_dock.hide()
        self.messages_dock.setVisible(show_messages)

    def ensure_embedded_pages(self) -> None:
        """Reassert fixed controller actions after a legacy layout restore."""
        window = self.window
        self._apply_properties_width_policy()
        self._properties_auto_hidden_for_width = False
        # MainWindow restores the saved QDockWidget state after its initial
        # welcome selection. Capture that final visibility as the Sequence
        # preference before the user leaves the picker for a program.
        self._sequence_properties_visible = not self.properties_dock.isHidden()
        self._sequence_properties_auto_hidden_for_width = False
        for toolbar in (window.file_toolbar, window.program_toolbar, window.simulation_toolbar):
            if toolbar is not window.file_toolbar:
                window.removeToolBar(toolbar)
                toolbar.hide()
        window.file_toolbar.show()
        self.controller_dock.show()
        self.refresh_controller_controls()

