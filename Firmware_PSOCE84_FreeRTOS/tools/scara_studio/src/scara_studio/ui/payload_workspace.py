"""Setup guide for Move Z payload capture annotations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

from PySide6.QtWidgets import QGroupBox, QLabel, QVBoxLayout, QWidget

from .industrial_theme import apply_role


class PayloadWorkspace(QWidget):
    """Explain how payload capture is configured on each Move Z action."""

    _TEXT: ClassVar[dict[str, dict[str, str]]] = {
        "en": {
            "title": "Payload capture setup",
            "intro": (
                "Payload mass belongs to each Move Z action. Configure it in that action's "
                "Properties; this page has no global mass setting."
            ),
            "steps_title": "Setup",
            "step_direct": "1. Select Direct PSoC and connect it from the controller bar first.",
            "step_move_z": "2. In Sequence or SFC, select the Move Z action you want to annotate.",
            "step_capture": "3. In Properties, enable Capture payload and enter that Move Z action's mass.",
            "step_runtime": (
                "4. When PSoC accepts Move Z, it marks the payload start. PSoC marks DONE "
                "at the Move Z action's DONE end."
            ),
            "backend_title": "Direct PSoC connection",
            "backend_unselected": "Select Direct PSoC before running payload capture.",
            "backend_disconnected": "Direct PSoC selected. Connect it from the controller bar before running.",
            "backend_starting": "Direct PSoC selected. Finish connecting before running.",
            "backend_connected": "Direct PSoC connected. Configure Capture payload on each Move Z action.",
            "deepcraft": (
                "DEEPCRAFT owns the USB connection. SCARA Studio does not open or read the "
                "DeepCraft USB port."
            ),
        },
        "th": {
            "title": "ตั้งค่าการบันทึก Payload",
            "intro": (
                "น้ำหนัก Payload เป็นค่าประจำแต่ละคำสั่ง Move Z ให้ตั้งค่าใน Properties "
                "ของคำสั่งนั้น หน้านี้ไม่มีค่ามวลส่วนกลาง"
            ),
            "steps_title": "วิธีตั้งค่า",
            "step_direct": "1. เลือกและเชื่อมต่อ Direct PSoC จากแถบควบคุมก่อน",
            "step_move_z": "2. ใน Sequence หรือ SFC ให้เลือกคำสั่ง Move Z ที่ต้องการใส่คำอธิบาย",
            "step_capture": "3. ใน Properties เปิด Capture payload แล้วระบุน้ำหนักของคำสั่ง Move Z นี้",
            "step_runtime": (
                "4. เมื่อ PSoC ยอมรับ Move Z จะทำเครื่องหมายเริ่ม Payload และทำเครื่องหมาย DONE "
                "เมื่อคำสั่ง Move Z จบด้วย DONE"
            ),
            "backend_title": "การเชื่อมต่อ Direct PSoC",
            "backend_unselected": "เลือก Direct PSoC ก่อนเริ่มบันทึก Payload",
            "backend_disconnected": "เลือก Direct PSoC แล้ว เชื่อมต่อจากแถบควบคุมก่อนเริ่มทำงาน",
            "backend_starting": "เลือก Direct PSoC แล้ว เชื่อมต่อให้เสร็จก่อนเริ่มทำงาน",
            "backend_connected": "เชื่อมต่อ Direct PSoC แล้ว ตั้งค่า Capture payload แยกตามคำสั่ง Move Z",
            "deepcraft": (
                "DEEPCRAFT เป็นเจ้าของการเชื่อมต่อ USB และ SCARA Studio จะไม่เปิดหรืออ่านพอร์ต USB ของ DeepCraft"
            ),
        },
    }

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        panel_provider: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self._panel_provider = panel_provider or (lambda: None)
        self._language = "en"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 18)
        layout.setSpacing(12)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("payloadSetupTitle")
        apply_role(self.title_label, "workspace-title")
        layout.addWidget(self.title_label)

        self.intro_label = QLabel(self)
        self.intro_label.setObjectName("payloadSetupIntro")
        self.intro_label.setWordWrap(True)
        apply_role(self.intro_label, "secondary-text")
        layout.addWidget(self.intro_label)

        self.steps_group = QGroupBox(self)
        self.steps_group.setObjectName("payloadSetupSteps")
        steps_layout = QVBoxLayout(self.steps_group)
        steps_layout.setSpacing(10)
        self.step_labels: list[QLabel] = []
        for index, key in enumerate(
            ("step_direct", "step_move_z", "step_capture", "step_runtime"), start=1
        ):
            label = QLabel(self.steps_group)
            label.setObjectName(f"payloadSetupStep{index}")
            label.setWordWrap(True)
            self.step_labels.append(label)
            steps_layout.addWidget(label)
        layout.addWidget(self.steps_group)

        self.backend_group = QGroupBox(self)
        self.backend_group.setObjectName("payloadSetupBackend")
        backend_layout = QVBoxLayout(self.backend_group)
        self.backend_status_label = QLabel(self.backend_group)
        self.backend_status_label.setObjectName("payloadSetupBackendStatus")
        self.backend_status_label.setWordWrap(True)
        backend_layout.addWidget(self.backend_status_label)
        self.deepcraft_label = QLabel(self.backend_group)
        self.deepcraft_label.setObjectName("payloadSetupDeepcraftOwner")
        self.deepcraft_label.setWordWrap(True)
        apply_role(self.deepcraft_label, "secondary-text")
        backend_layout.addWidget(self.deepcraft_label)
        layout.addWidget(self.backend_group)
        layout.addStretch(1)

        self.set_language("en")
        self._connect_panel_signals()
        self._refresh_backend_status()

    def navigation_title(self, language: str | None = None) -> str:
        return "บันทึกข้อมูล Payload" if language == "th" else "Payload capture"

    def context_description(self, language: str | None = None) -> str:
        text = self._TEXT["th" if language == "th" else "en"]
        return f"{text['intro']}\n{text['deepcraft']}"

    def _connect_panel_signals(self) -> None:
        panel = self._panel_provider()
        if panel is None:
            return
        for signal_name in ("connection_changed", "backend_mode_changed", "status_changed"):
            signal = getattr(panel, signal_name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self._on_panel_state_changed)

    def _on_panel_state_changed(self, *_args) -> None:
        self._refresh_backend_status()

    def _refresh_backend_status(self) -> None:
        text = self._TEXT[self._language]
        panel = self._panel_provider()
        if panel is None or getattr(panel, "backend_mode", None) != "direct_psoc":
            message = text["backend_unselected"]
        elif not bool(getattr(panel, "is_connected", False)):
            message = text["backend_disconnected"]
        elif getattr(panel, "_connected", True) is False:
            message = text["backend_starting"]
        else:
            message = text["backend_connected"]
        self.backend_status_label.setText(message)

    def set_language(self, language: str) -> None:
        self._language = "th" if language == "th" else "en"
        text = self._TEXT[self._language]
        self.title_label.setText(text["title"])
        self.intro_label.setText(text["intro"])
        self.steps_group.setTitle(text["steps_title"])
        for label, key in zip(
            self.step_labels,
            ("step_direct", "step_move_z", "step_capture", "step_runtime"),
            strict=True,
        ):
            label.setText(text[key])
        self.backend_group.setTitle(text["backend_title"])
        self.deepcraft_label.setText(text["deepcraft"])
        self._refresh_backend_status()

    def shutdown(self, timeout_ms: int = 3000) -> bool:
        """Preserve the window lifecycle hook; the guide owns no worker."""
        del timeout_ms
        return True
