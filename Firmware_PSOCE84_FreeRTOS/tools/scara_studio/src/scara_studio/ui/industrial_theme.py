"""Shared light desktop theme and local icon assets for SCARA Studio."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QApplication,
    QHeaderView,
    QStyle,
    QTreeView,
    QWidget,
)

COLORS = {
    "background": "#EEF1F4",
    "surface": "#FFFFFF",
    "panel_header": "#E2E7EC",
    "text": "#202A35",
    "secondary_text": "#526171",
    "accent": "#245E8F",
    "selection": "#DDEAF5",
    "running": "#D7E4EC",
    "fault": "#A32020",
    "warning": "#744600",
    "good": "#28613B",
    "border": "#AAB4BE",
    "divider": "#D7DDE3",
    "focus": "#245E8F",
    "disabled": "#58636E",
}

_ICON_DIR = Path(__file__).parent / "icons" / "industrial"
_ICON_NAMES = frozenset({
    "program", "teach", "io", "drive", "monitor", "diagnostics", "parameters",
    "connect", "disconnect", "enable", "disable", "run", "stop", "reset",
    "save", "open", "new", "undo", "redo", "add", "delete", "duplicate",
    "properties", "warning", "error", "info", "folder", "loop", "move", "clock",
    "run_light", "stop_light",
})


def build_stylesheet(font_family: str) -> str:
    """Return the shared light engineering workspace stylesheet."""
    family = font_family.replace("\\", "\\\\").replace("'", "\\'")
    c = COLORS
    return f"""
        QWidget {{
            color: {c['text']};
            font-family: '{family}', 'Tahoma', 'Segoe UI';
            font-size: 10pt;
        }}
        QMainWindow, QDialog {{ background: {c['background']}; }}
        QFrame[uiRole="panel"], QDockWidget::widget, QTabWidget::pane {{
            background: {c['surface']};
            border: 1px solid {c['border']};
        }}
        QFrame[frameShape="4"], QFrame[frameShape="5"] {{ color: {c['divider']}; }}
        QScrollArea[frameShape="6"] {{
            background: {c['surface']};
            border: 1px solid {c['divider']};
        }}
        QSplitter::handle {{ background: {c['divider']}; }}
        QSplitter::handle:hover {{ background: {c['border']}; }}
        QGroupBox {{
            background: {c['surface']};
            border: 1px solid {c['border']};
            margin-top: 9px;
            padding: 8px;
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 8px;
            padding: 0 3px;
            font-weight: 600;
        }}
        QDockWidget::title, QTabBar::tab {{
            background: {c['panel_header']};
            color: {c['text']};
            border: 1px solid {c['border']};
            padding: 5px 9px;
        }}
        QTabBar::tab:selected {{ background: {c['surface']}; border-bottom-color: {c['surface']}; }}
        QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit {{
            background: {c['surface']};
            border: 1px solid {c['border']};
            border-radius: 2px;
            min-height: 26px;
            padding: 0 7px;
            selection-background-color: {c['selection']};
            selection-color: {c['text']};
        }}
        QPushButton, QToolButton {{
            background: {c['surface']};
            color: {c['text']};
            border: 1px solid {c['border']};
            border-radius: 2px;
            min-height: 26px;
            padding: 0 9px;
        }}
        QPushButton:hover, QToolButton:hover {{ background: #F4F7F9; border-color: {c['accent']}; }}
        QPushButton:pressed, QToolButton:pressed {{ background: {c['selection']}; }}
        QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus,
        QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTimeEdit:focus {{ border: 1px solid {c['focus']}; }}
        QPushButton:disabled, QToolButton:disabled {{ color: {c['disabled']}; background: #E7EAED; }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled,
        QDateEdit:disabled, QTimeEdit:disabled {{ color: {c['disabled']}; background: #E7EAED; border-color: {c['border']}; }}
        QComboBox::drop-down {{ border: 0; width: 22px; }}
        QCheckBox, QRadioButton {{ spacing: 6px; min-height: 28px; }}
        QCheckBox:focus, QRadioButton:focus {{ outline: 1px solid {c['focus']}; background: {c['selection']}; }}
        QCheckBox:disabled, QRadioButton:disabled {{ color: {c['disabled']}; }}
        QTableView, QTreeView, QListView {{
            background: {c['surface']};
            alternate-background-color: #F6F8FA;
            color: {c['text']};
            border: 1px solid {c['border']};
            gridline-color: {c['divider']};
            selection-background-color: {c['selection']};
            selection-color: {c['text']};
            outline: 0;
        }}
        QTableView::item, QTreeView::item, QListView::item {{ min-height: 28px; padding: 0 4px; }}
        QTreeView[industrialCommandRows="true"]::item {{ min-height: 32px; }}
        QHeaderView::section {{
            background: {c['panel_header']};
            color: {c['text']};
            border: 0;
            border-right: 1px solid {c['border']};
            border-bottom: 1px solid {c['border']};
            min-height: 27px;
            padding: 0 6px;
            font-weight: 600;
        }}
        QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{
            background: {c['selection']}; color: {c['text']};
        }}
        QTableView:focus, QTreeView:focus, QListView:focus {{ border: 1px solid {c['focus']}; }}
        QTableView:disabled, QTreeView:disabled, QListView:disabled {{
            color: {c['disabled']}; background: #F1F3F5;
        }}
        QScrollBar:vertical {{ background: #E7EAED; width: 12px; margin: 0; }}
        QScrollBar:horizontal {{ background: #E7EAED; height: 12px; margin: 0; }}
        QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
            background: #9AA6B2; min-width: 24px; min-height: 24px; border-radius: 2px;
        }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QProgressBar {{
            background: #E7EAED; color: {c['text']}; border: 1px solid {c['border']};
            text-align: center; min-height: 20px;
        }}
        QProgressBar::chunk {{ background: {c['accent']}; }}
        QLabel[uiRole="section-title"] {{ font-size: 10pt; font-weight: 600; color: {c['text']}; }}
        QLabel[uiRole="secondary-text"] {{ font-size: 9pt; color: {c['secondary_text']}; }}
        QLabel[uiRole="workspace-title"] {{ font-size: 12pt; font-weight: 600; }}
        QLabel[uiRole="value"] {{
            background: {c['surface']}; border: 1px solid {c['border']}; padding: 2px 6px;
            font-size: 12pt; font-weight: 600;
        }}
        QPushButton[uiRole="primary"], QToolButton[uiRole="primary"] {{ min-height: 30px; background: {c['accent']}; color: #FFFFFF; border-color: {c['accent']}; }}
        QPushButton[uiRole="primary"]:hover, QToolButton[uiRole="primary"]:hover {{ background: #1D527F; }}
        QPushButton[uiRole="primary"]:disabled, QToolButton[uiRole="primary"]:disabled {{ background: #E7EAED; color: {c['disabled']}; border-color: {c['border']}; }}
        QPushButton[uiRole="secondary"], QToolButton[uiRole="secondary"] {{ background: {c['surface']}; }}
        QPushButton[uiRole="stop"], QToolButton[uiRole="stop"] {{ min-height: 34px; background: {c['fault']}; color: #FFFFFF; border-color: {c['fault']}; font-weight: 700; }}
        QPushButton[uiRole="stop"]:hover, QToolButton[uiRole="stop"]:hover {{ background: #861919; }}
        QPushButton[uiRole="stop"]:disabled, QToolButton[uiRole="stop"]:disabled {{ background: #E7EAED; color: {c['disabled']}; border-color: {c['border']}; }}
    """


def configure_light_palette(app: QApplication | None = None) -> None:
    """Set native widget palette roles to the shared light-theme colors."""
    app = app or QApplication.instance()
    if app is None:
        return

    palette = app.palette()
    active_roles = {
        QPalette.ColorRole.Window: COLORS["background"],
        QPalette.ColorRole.WindowText: COLORS["text"],
        QPalette.ColorRole.Base: COLORS["surface"],
        QPalette.ColorRole.AlternateBase: "#F6F8FA",
        QPalette.ColorRole.ToolTipBase: "#FFF4DB",
        QPalette.ColorRole.ToolTipText: COLORS["text"],
        QPalette.ColorRole.Text: COLORS["text"],
        QPalette.ColorRole.Button: COLORS["surface"],
        QPalette.ColorRole.ButtonText: COLORS["text"],
        QPalette.ColorRole.BrightText: "#FFFFFF",
        QPalette.ColorRole.Light: "#FFFFFF",
        QPalette.ColorRole.Midlight: COLORS["panel_header"],
        QPalette.ColorRole.Dark: COLORS["border"],
        QPalette.ColorRole.Mid: COLORS["divider"],
        QPalette.ColorRole.Shadow: "#7E8B97",
        QPalette.ColorRole.Highlight: COLORS["accent"],
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.Link: COLORS["accent"],
        QPalette.ColorRole.LinkVisited: "#62568B",
        QPalette.ColorRole.PlaceholderText: COLORS["secondary_text"],
    }
    accent_role = getattr(QPalette.ColorRole, "Accent", None)
    if accent_role is not None:
        active_roles[accent_role] = COLORS["accent"]

    disabled_roles = {
        **active_roles,
        QPalette.ColorRole.WindowText: COLORS["disabled"],
        QPalette.ColorRole.Base: "#F1F3F5",
        QPalette.ColorRole.Text: COLORS["disabled"],
        QPalette.ColorRole.Button: "#E7EAED",
        QPalette.ColorRole.ButtonText: COLORS["disabled"],
        QPalette.ColorRole.Highlight: COLORS["selection"],
        QPalette.ColorRole.HighlightedText: COLORS["text"],
        QPalette.ColorRole.PlaceholderText: COLORS["disabled"],
    }
    for group, roles in (
        (QPalette.ColorGroup.Active, active_roles),
        (QPalette.ColorGroup.Inactive, active_roles),
        (QPalette.ColorGroup.Disabled, disabled_roles),
    ):
        for role, color in roles.items():
            palette.setColor(group, role, QColor(color))
    app.setPalette(palette)


def apply_role(widget: QWidget, role: str) -> None:
    """Apply one semantic style role and its logical action-button height."""
    widget.setProperty("uiRole", role)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    if isinstance(widget, QAbstractButton):
        nominal = 36 if role == "stop" else 32 if role == "primary" else 28
        widget.setMinimumHeight(max(nominal, widget.fontMetrics().height() + 4))
    widget.update()


def configure_table(table: QAbstractItemView, command_rows: bool = False) -> None:
    """Apply compact row, selection, and header defaults to a Qt table/tree."""
    if not isinstance(table, QAbstractItemView):
        raise TypeError("table must be a QTableWidget or QTreeWidget")
    row_height = max(32 if command_rows else 28, table.fontMetrics().height() + 8)
    table.setAlternatingRowColors(True)
    table.setIconSize(QSize(20 if command_rows else 16, 20 if command_rows else 16))
    if isinstance(table, QTreeView):
        table.setUniformRowHeights(True)
        table.setProperty("industrialCommandRows", command_rows)
        current_style = table.styleSheet()
        applied_style = table.property("_industrialAppliedStyleSheet")
        base_style = table.property("_industrialBaseStyleSheet")
        if base_style is None or current_style != applied_style:
            base_style = current_style
        table.setProperty("_industrialBaseStyleSheet", base_style)
        item_style = f"QTreeView::item {{ min-height: {row_height}px; padding: 0 4px; }}"
        table.setStyleSheet(f"{base_style}\n{item_style}" if base_style else item_style)
        table.setProperty("_industrialAppliedStyleSheet", table.styleSheet())
        table.header().setMinimumSectionSize(32)
    else:
        vertical_header = table.verticalHeader()
        vertical_header.setMinimumSectionSize(row_height)
        vertical_header.setDefaultSectionSize(row_height)
        vertical_header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.horizontalHeader().setMinimumSectionSize(32)


def icon(name: str) -> QIcon:
    """Load an original local SVG icon, falling back to Qt's generic file icon."""
    if name in _ICON_NAMES:
        asset = _ICON_DIR / f"{name}.svg"
        if asset.is_file():
            result = QIcon(str(asset))
            if not result.isNull():
                return result
    app = QApplication.instance()
    if app is not None:
        return app.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon)
    return QIcon.fromTheme("application-x-executable")
