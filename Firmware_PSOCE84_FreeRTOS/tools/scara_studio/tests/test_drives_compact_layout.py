import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QBoxLayout

from scara_studio.ui.industrial_theme import build_stylesheet
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


@pytest.fixture
def direct_panel_theme(qapp):
    previous_font = QFont(qapp.font())
    previous_stylesheet = qapp.styleSheet()
    qapp.setFont(QFont("Segoe UI", 10))
    qapp.setStyleSheet(build_stylesheet("Segoe UI"))
    try:
        yield
    finally:
        qapp.setStyleSheet(previous_stylesheet)
        qapp.setFont(previous_font)


def _new_panel(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    return panel


def _required_side_by_side_width(panel):
    return (
        panel.motion_group.minimumSizeHint().width()
        + panel.home_group.minimumSizeHint().width()
        + panel._drives_form_layout.spacing()
    )


def _assert_compact_groups(panel):
    required_width = _required_side_by_side_width(panel)
    expected_direction = (
        QBoxLayout.Direction.TopToBottom
        if panel._drives_viewport.width() < required_width
        else QBoxLayout.Direction.LeftToRight
    )
    assert panel._drives_form_layout.direction() == expected_direction
    for group in (panel.motion_group, panel.home_group):
        assert group.height() <= group.sizeHint().height() + 6

    assert panel.motion_group.geometry().top() == 0
    if expected_direction == QBoxLayout.Direction.TopToBottom:
        assert panel.home_group.geometry().top() == (
            panel.motion_group.geometry().bottom()
            + panel._drives_form_layout.spacing()
            + 1
        )
    else:
        assert panel.home_group.geometry().top() == 0
        right_edge = max(
            panel.motion_group.geometry().right(),
            panel.home_group.geometry().right(),
        )
        assert panel.drives_form_contents.width() <= panel._drives_viewport.width()
        assert right_edge < panel._drives_viewport.width()


def _resize_to_narrow_form(panel, qtbot):
    required_width = _required_side_by_side_width(panel)
    viewport_slack = panel.width() - panel._drives_viewport.width()
    target_viewport_width = required_width - max(48, required_width // 20)
    panel.resize(target_viewport_width + viewport_slack, panel.height())
    qtbot.wait(10)
    assert panel._drives_viewport.width() < required_width


@pytest.mark.parametrize(
    "size",
    [
        (1705, 1018),
        (1280, 800),
        (900, 620),
    ],
)
def test_drives_jog_and_home_groups_stay_compact_and_top_aligned(
    qtbot, direct_panel_theme, size
):
    panel = _new_panel(qtbot)
    panel.resize(*size)
    panel.tabs.setCurrentWidget(panel.drives_page)
    panel.show()
    qtbot.wait(10)

    _assert_compact_groups(panel)

    assert panel.shutdown()


def test_drives_layout_stays_compact_when_resized_across_breakpoint(
    qtbot, direct_panel_theme
):
    panel = _new_panel(qtbot)
    panel.tabs.setCurrentWidget(panel.drives_page)
    panel.resize(1705, 1018)
    panel.show()
    qtbot.wait(10)
    _assert_compact_groups(panel)
    _resize_to_narrow_form(panel, qtbot)
    _assert_compact_groups(panel)

    for size in (
        (1280, 800),
        (900, 620),
        (1705, 1018),
    ):
        panel.resize(*size)
        qtbot.wait(10)
        _assert_compact_groups(panel)

    assert panel.shutdown()
