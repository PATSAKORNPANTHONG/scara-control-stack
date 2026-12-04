"""Responsive layout checks for the embedded Sequence Properties form."""

from __future__ import annotations

import pytest

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLabel, QSpinBox

from scara_studio.ui.sequence_editor import PropertyInspector
from scara_studio.ui_text import translate


def _document() -> dict:
    return {
        "execution_mode": "direct_psoc",
        "simulation_only": True,
        "points": [
            {
                "id": "point-1",
                "name": "A deliberately long point name that used to widen the entire inspector",
                "encoder_counts": [123456, -654321, 456789],
            }
        ],
        "tools": [],
    }


def _node() -> dict:
    return {
        "id": "move-z-1",
        "type": "move_z_counts",
        "point_id": "point-1",
        "speed_rpm": 1200,
        "acceleration": 100,
        "timeout_ms": 10000,
        "payload_estimate": True,
        "payload_capture": {"mass_g": 250.0, "mass_known": True},
    }


@pytest.mark.parametrize("width", (260, 300))
@pytest.mark.parametrize("language", ("en", "th"))
def test_embedded_property_controls_fit_a_narrow_inspector(qtbot, width, language):
    inspector = PropertyInspector(language=language)
    qtbot.addWidget(inspector)
    inspector.resize(width, 760)
    inspector.set_node(_node(), _document(), language)
    inspector.show()
    qtbot.wait(10)

    dialog = inspector._dialog
    assert dialog is not None
    viewport = inspector.form_scroll.viewport()
    assert dialog.width() <= viewport.width()

    for widget in dialog.fields.values():
        if not isinstance(widget, (QCheckBox, QComboBox, QDoubleSpinBox, QSpinBox)):
            continue
        assert widget.isVisibleTo(inspector)
        assert widget.width() > 0
        assert widget.height() > 0
        top_left = widget.mapTo(viewport, QPoint(0, 0))
        assert top_left.x() >= 0
        assert top_left.x() + widget.width() <= viewport.width()

    for label in dialog.findChildren(QLabel):
        if label.isVisibleTo(inspector):
            top_left = label.mapTo(viewport, QPoint(0, 0))
            assert top_left.x() >= 0
            assert top_left.x() + label.width() <= viewport.width()

    for label_key, field_key in (
        ("property.encoder_point", "point_id"),
        ("property.speed", "speed_rpm"),
        ("property.acceleration", "acceleration"),
        ("property.timeout", "timeout_ms"),
        ("property.payload_capture", "_payload_capture_enabled"),
        ("property.mass_g", "_payload_capture_mass_g"),
        ("property.mass_known", "_payload_capture_mass_known"),
    ):
        text = translate(label_key, language)
        label = next(
            (candidate for candidate in dialog.findChildren(QLabel) if candidate.text() == text),
            None,
        )
        assert label is not None, f"missing visible label: {text}"
        assert label.isVisibleTo(inspector)
        assert label.width() >= min(viewport.width() * 0.7, label.sizeHint().width())
        assert label.height() > 0
        assert label.height() >= label.heightForWidth(label.width())
        field = dialog.fields[field_key]
        label_top = label.mapTo(dialog, QPoint(0, 0)).y()
        field_top = field.mapTo(dialog, QPoint(0, 0)).y()
        assert field_top >= label_top + label.height()

    assert dialog.payload_estimate_enabled.isVisibleTo(inspector)
    assert dialog.payload_capture_enabled.isVisibleTo(inspector)
    assert dialog.payload_capture_mass_known.isVisibleTo(inspector)
