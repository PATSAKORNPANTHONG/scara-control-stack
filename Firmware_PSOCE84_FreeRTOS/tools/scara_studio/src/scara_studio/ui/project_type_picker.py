"""Project-type choices shared by the startup page and New Project dialog."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .industrial_theme import COLORS, apply_role

_TEXT = {
    "en": {
        "title": "Choose a project type",
        "intro": "Start with a sequence or a step-based control chart.",
        "sequence_title": "Sequence",
        "sequence_subtitle": "Linear blocks",
        "sequence_description": "Build a list of robot actions and run them in order.",
        "sfc_title": "SFC",
        "sfc_subtitle": "Steps and conditions",
        "sfc_description": "Connect steps with conditions for waits and branching.",
        "open_existing": "Open an existing project",
        "cancel": "Cancel",
        "sequence_accessible": "Create Sequence project. Linear blocks run in order.",
        "sfc_accessible": "Create SFC project. Steps use transition conditions.",
    },
    "th": {
        "title": "เลือกรูปแบบโปรเจกต์",
        "intro": "เริ่มด้วยลำดับคำสั่งหรือแผนภาพควบคุมแบบขั้นตอน",
        "sequence_title": "Sequence",
        "sequence_subtitle": "บล็อกคำสั่งแบบลำดับ",
        "sequence_description": "จัดคำสั่งหุ่นยนต์เป็นรายการ แล้วทำงานตามลำดับ",
        "sfc_title": "SFC",
        "sfc_subtitle": "ขั้นตอนและเงื่อนไข",
        "sfc_description": "เชื่อมขั้นตอนด้วยเงื่อนไข เพื่อรอสัญญาณหรือแยกทาง",
        "open_existing": "เปิดโปรเจกต์ที่มีอยู่",
        "cancel": "ยกเลิก",
        "sequence_accessible": "สร้างโปรเจกต์ Sequence บล็อกคำสั่งทำงานตามลำดับ",
        "sfc_accessible": "สร้างโปรเจกต์ SFC โดยใช้ขั้นตอนและเงื่อนไขเปลี่ยนผ่าน",
    },
}


class ProjectTypePicker(QWidget):
    """Present explicit Sequence and SFC choices without selecting by default."""

    kind_selected = Signal(str)
    open_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, language: str = "en") -> None:
        super().__init__(parent)
        self.language = "en"
        self.chosen_kind: str | None = None

        self.setObjectName("projectTypePicker")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.title = QLabel(self)
        self.title.setObjectName("projectTypeTitle")
        self.title.setProperty("uiRole", "workspace-title")
        self.title.setWordWrap(True)

        self.intro = QLabel(self)
        self.intro.setObjectName("projectTypeIntro")
        self.intro.setProperty("uiRole", "secondary-text")
        self.intro.setWordWrap(True)

        self.sequence_button, self.sequence_title, self.sequence_subtitle, self.sequence_description = (
            self._create_card("createSequenceButton")
        )
        self.sfc_button, self.sfc_title, self.sfc_subtitle, self.sfc_description = self._create_card(
            "createSfcButton"
        )

        self.open_existing_button = QPushButton(self)
        self.open_existing_button.setObjectName("openExistingProjectButton")
        self.open_existing_button.setProperty("uiRole", "secondary")
        apply_role(self.open_existing_button, "secondary")
        self.open_existing_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_existing_button.setAutoDefault(False)
        self.open_existing_button.setDefault(False)
        self.open_existing_button.clicked.connect(self.open_requested.emit)

        cards = QHBoxLayout()
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(12)
        cards.addWidget(self.sequence_button, 1)
        cards.addWidget(self.sfc_button, 1)

        open_row = QHBoxLayout()
        open_row.setContentsMargins(0, 0, 0, 0)
        open_row.addStretch(1)
        open_row.addWidget(self.open_existing_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 12)
        layout.setSpacing(0)
        layout.addWidget(self.title)
        layout.addSpacing(6)
        layout.addWidget(self.intro)
        layout.addSpacing(16)
        layout.addLayout(cards, 1)
        layout.addSpacing(12)
        layout.addLayout(open_row)

        self.sequence_button.clicked.connect(lambda: self._select_kind("sequence"))
        self.sfc_button.clicked.connect(lambda: self._select_kind("sfc"))
        self.set_language(language)

    def _create_card(
        self, object_name: str
    ) -> tuple[QPushButton, QLabel, QLabel, QLabel]:
        button = QPushButton(self)
        button.setObjectName(object_name)
        button.setProperty("uiRole", "secondary")
        apply_role(button, "secondary")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setMinimumHeight(176)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        title = QLabel(button)
        title.setObjectName(f"{object_name}Title")
        title.setProperty("uiRole", "workspace-title")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        subtitle = QLabel(button)
        subtitle.setObjectName(f"{object_name}Subtitle")
        subtitle.setProperty("uiRole", "section-title")
        subtitle.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        description = QLabel(button)
        description.setObjectName(f"{object_name}Description")
        description.setProperty("uiRole", "secondary-text")
        description.setWordWrap(True)
        description.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        description.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        card_layout = QVBoxLayout(button)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(6)
        card_layout.addWidget(title)
        card_layout.addWidget(subtitle)
        card_layout.addSpacing(4)
        card_layout.addWidget(description, 1, Qt.AlignmentFlag.AlignTop)

        accent = COLORS["accent"]
        border = COLORS["border"]
        surface = COLORS["surface"]
        selection = COLORS["selection"]
        button.setStyleSheet(
            f"""
            QPushButton#{object_name} {{
                background: {surface};
                border: 1px solid {border};
                border-radius: 2px;
                padding: 0;
            }}
            QPushButton#{object_name}:hover {{
                background: #F4F7F9;
                border-color: {accent};
            }}
            QPushButton#{object_name}:focus {{
                border: 2px solid {accent};
            }}
            QPushButton#{object_name}:pressed {{
                background: {selection};
            }}
            """
        )
        return button, title, subtitle, description

    def _select_kind(self, kind: str) -> None:
        self.chosen_kind = kind
        self.kind_selected.emit(kind)

    def set_language(self, language: str) -> None:
        """Update all visible and accessible copy in English or Thai."""
        self.language = "th" if str(language).lower().startswith("th") else "en"
        copy = _TEXT[self.language]
        self.title.setText(copy["title"])
        self.intro.setText(copy["intro"])

        self.sequence_title.setText(copy["sequence_title"])
        self.sequence_subtitle.setText(copy["sequence_subtitle"])
        self.sequence_description.setText(copy["sequence_description"])
        self.sequence_button.setAccessibleName(copy["sequence_accessible"])
        self.sequence_button.setAccessibleDescription(copy["sequence_description"])

        self.sfc_title.setText(copy["sfc_title"])
        self.sfc_subtitle.setText(copy["sfc_subtitle"])
        self.sfc_description.setText(copy["sfc_description"])
        self.sfc_button.setAccessibleName(copy["sfc_accessible"])
        self.sfc_button.setAccessibleDescription(copy["sfc_description"])

        self.open_existing_button.setText(copy["open_existing"])
        self.open_existing_button.setAccessibleName(copy["open_existing"])


class NewProjectDialog(QDialog):
    """Modal project-type chooser for the File > New action."""

    open_requested = Signal()

    def __init__(self, parent: QWidget | None = None, *, language: str = "en") -> None:
        super().__init__(parent)
        self.chosen_kind: str | None = None
        self.setObjectName("newProjectDialog")
        self.setWindowTitle(_TEXT["th" if str(language).lower().startswith("th") else "en"]["title"])
        self.resize(760, 440)
        self.setMinimumSize(680, 420)

        self.picker = ProjectTypePicker(self, language=language)
        self.cancel_button = QPushButton(self)
        self.cancel_button.setObjectName("cancelButton")
        self.cancel_button.setProperty("uiRole", "secondary")
        apply_role(self.cancel_button, "secondary")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.setDefault(False)
        self.cancel_button.clicked.connect(self.reject)

        footer = QHBoxLayout()
        footer.setContentsMargins(24, 0, 24, 18)
        footer.addStretch(1)
        footer.addWidget(self.cancel_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.picker, 1)
        layout.addLayout(footer)

        self.picker.kind_selected.connect(self._select_kind)
        self.picker.open_requested.connect(self._open_existing)
        self.set_language(language)

    def _select_kind(self, kind: str) -> None:
        self.chosen_kind = kind
        self.accept()

    def _open_existing(self) -> None:
        self.open_requested.emit()
        self.reject()

    def set_language(self, language: str) -> None:
        """Update dialog chrome and its embedded picker language."""
        normalized = "th" if str(language).lower().startswith("th") else "en"
        self.setWindowTitle(_TEXT[normalized]["title"])
        self.cancel_button.setText(_TEXT[normalized]["cancel"])
        self.cancel_button.setAccessibleName(_TEXT[normalized]["cancel"])
        self.picker.set_language(normalized)

    @staticmethod
    def ask(parent: QWidget | None = None, language: str = "en") -> str | None:
        """Show the chooser and return the selected project kind, if any."""
        dialog = NewProjectDialog(parent, language=language)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            return dialog.chosen_kind
        return None
