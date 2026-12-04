from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QScrollArea, QSplitter, QWidget

from scara_studio.ui.industrial_theme import COLORS, build_stylesheet, configure_light_palette


def _render(widget: QWidget, qtbot) -> object:
    qtbot.addWidget(widget)
    widget.show()
    qtbot.wait(0)
    return widget.grab().toImage()


def test_frame_separators_use_the_subtle_divider_color(qtbot):
    stylesheet = build_stylesheet("Segoe UI")
    separator_rule = (
        f'QFrame[frameShape="4"], QFrame[frameShape="5"] '
        f'{{ color: {COLORS["divider"]}; }}'
    )
    inherited_text_stylesheet = stylesheet.replace(separator_rule, "")
    assert inherited_text_stylesheet != stylesheet

    before_root = QWidget()
    before_root.setStyleSheet(inherited_text_stylesheet)
    before_root.setFixedSize(120, 90)
    before_horizontal = QFrame(before_root)
    before_horizontal.setFrameShape(QFrame.Shape.HLine)
    before_horizontal.setFrameShadow(QFrame.Shadow.Plain)
    before_horizontal.setLineWidth(1)
    before_horizontal.setGeometry(10, 10, 80, 5)
    before_vertical = QFrame(before_root)
    before_vertical.setFrameShape(QFrame.Shape.VLine)
    before_vertical.setFrameShadow(QFrame.Shadow.Plain)
    before_vertical.setLineWidth(1)
    before_vertical.setGeometry(10, 25, 5, 50)
    before_image = _render(before_root, qtbot)

    root = QWidget()
    root.setStyleSheet(stylesheet)
    root.setFixedSize(120, 90)

    horizontal = QFrame(root)
    horizontal.setFrameShape(QFrame.Shape.HLine)
    horizontal.setFrameShadow(QFrame.Shadow.Plain)
    horizontal.setLineWidth(1)
    horizontal.setGeometry(10, 10, 80, 5)

    vertical = QFrame(root)
    vertical.setFrameShape(QFrame.Shape.VLine)
    vertical.setFrameShadow(QFrame.Shadow.Plain)
    vertical.setLineWidth(1)
    vertical.setGeometry(10, 25, 5, 50)

    image = _render(root, qtbot)
    for frame in (before_horizontal, before_vertical):
        point = frame.mapTo(before_root, frame.rect().center())
        assert before_image.pixelColor(point).name() == COLORS["text"].lower()
    for frame in (horizontal, vertical):
        point = frame.mapTo(root, frame.rect().center())
        assert image.pixelColor(point).name() == COLORS["divider"].lower()


def test_scroll_area_frame_is_soft_and_no_frame_stays_unframed(qtbot):
    root = QWidget()
    root.setStyleSheet(build_stylesheet("Segoe UI"))
    root.setFixedSize(140, 70)

    framed = QScrollArea(root)
    framed.setFrameShape(QFrame.Shape.StyledPanel)
    framed.setGeometry(10, 10, 50, 50)

    unframed = QScrollArea(root)
    unframed.setFrameShape(QFrame.Shape.NoFrame)
    unframed.setGeometry(80, 10, 50, 50)

    image = _render(root, qtbot)
    frame_point = framed.mapTo(root, framed.rect().topLeft())
    assert image.pixelColor(frame_point.x(), frame_point.y() + 25).name() == COLORS["divider"].lower()
    assert framed.frameWidth() == 1
    assert unframed.frameWidth() == 0


def test_splitter_handle_keeps_resize_area_with_a_soft_hover_treatment(qtbot):
    root = QWidget()
    root.setStyleSheet(build_stylesheet("Segoe UI"))
    root.setFixedSize(140, 60)

    splitter = QSplitter(Qt.Orientation.Horizontal, root)
    splitter.setGeometry(10, 10, 120, 40)
    splitter.addWidget(QLabel("left"))
    splitter.addWidget(QLabel("right"))

    image = _render(root, qtbot)
    handle = splitter.handle(1)
    point = handle.mapTo(root, handle.rect().center())
    assert splitter.handleWidth() > 0
    assert handle.isVisible()
    assert image.pixelColor(point).name() == COLORS["divider"].lower()
    assert f"QSplitter::handle:hover {{ background: {COLORS['border']}; }}" in build_stylesheet("Segoe UI")


def test_light_palette_keeps_standalone_widgets_light_on_a_dark_system_palette(qtbot):
    app = QApplication.instance()
    assert app is not None
    original_palette = app.palette()
    try:
        app.setPalette(QPalette(QColor("#202020")))
        stylesheet = build_stylesheet("Segoe UI")

        before = QWidget()
        before.setStyleSheet(stylesheet)
        before.setFixedSize(140, 70)
        before_image = _render(before, qtbot)
        assert before_image.pixelColor(130, 60).name() == "#202020"

        configure_light_palette(app)
        after = QWidget()
        after.setStyleSheet(stylesheet)
        after.setFixedSize(140, 70)
        button = QPushButton(after)
        button.setGeometry(10, 10, 90, 30)
        image = _render(after, qtbot)

        assert after.palette().color(QPalette.ColorRole.Window).name() == COLORS["background"].lower()
        assert image.pixelColor(130, 60).name() == COLORS["background"].lower()
        button_center = button.mapTo(after, button.rect().center())
        assert image.pixelColor(button_center).name() == COLORS["surface"].lower()
    finally:
        app.setPalette(original_palette)
