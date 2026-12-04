"""Focused layout and safety checks for the embedded Properties inspector."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication, QScrollArea, QSizePolicy

from scara_studio.app import MainWindow
from scara_studio.domain import DIRECT_PSOC_DISABLED_DO_CHANNELS
from scara_studio.ui.sequence_editor import PropertyInspector, _DoChannelSelector


def _document() -> dict:
    return {
        "points": [],
        "tools": [],
        "do_names": {
            "1": "Clamp ready output alias with a descriptive name",
            "10": "Vacuum release",
        },
    }


def _node(channels=(1,)) -> dict:
    return {
        "id": "group-1",
        "type": "set_do_group",
        "channels": list(channels),
        "value": True,
        "timeout_ms": 2000,
    }


@pytest.mark.parametrize("language", ("en", "th"))
def test_do_channel_labels_fit_a_300px_properties_inspector(qtbot, language):
    inspector = PropertyInspector(language=language)
    qtbot.addWidget(inspector)
    inspector.resize(300, 760)
    inspector.set_node(_node(), _document(), language)
    inspector.show()
    qtbot.wait(10)

    dialog = inspector._dialog
    assert dialog is not None
    selector = dialog.findChild(_DoChannelSelector, "doChannelSelector")
    assert selector is not None
    assert selector.width() <= inspector.width() - 12
    assert selector.column_count == 2
    usable_channels = set(range(1, 5)) - set(DIRECT_PSOC_DISABLED_DO_CHANNELS)
    assert set(dialog.channel_checks) == usable_channels
    assert not dialog.damage_note.isVisible()

    for channel, check in dialog.channel_checks.items():
        assert check.text() == f"DO{channel}"
        row = dialog.channel_rows[channel]
        assert row.geometry().right() <= selector.rect().right()

        description = dialog.channel_descriptions[channel]
        assert description.wordWrap()
        assert check.isEnabled()
        assert channel not in DIRECT_PSOC_DISABLED_DO_CHANNELS

    alias = dialog.channel_descriptions[1]
    assert alias.text().replace("\u200b", "") == _document()["do_names"]["1"]
    assert alias.accessibleName() == _document()["do_names"]["1"]
    assert alias.width() > 0
    assert dialog.fields["timeout_ms"].sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Expanding

    # The actions follow the form directly instead of being pinned below a
    # stretched blank region; the buttons remain a compact, aligned pair.
    gap = inspector.action_row.geometry().top() - inspector.form_scroll.geometry().bottom()
    assert 0 <= gap <= 12
    form_top = dialog.mapTo(inspector, QPoint(0, 0)).y()
    assert 0 <= form_top - inspector.details.geometry().bottom() <= 24
    assert inspector.action_row.spacing() == 6
    assert inspector.height() == 760
    assert len(inspector.findChildren(QScrollArea)) == 1
    assert inspector.apply_button.isVisibleTo(inspector)
    apply_rect = inspector.apply_button.geometry()
    revert_rect = inspector.revert_button.geometry()
    assert apply_rect.center().y() == revert_rect.center().y()


def test_do_channel_selector_adapts_columns_without_expanding_damage_labels(qtbot):
    selector = _DoChannelSelector()
    qtbot.addWidget(selector)
    selector.resize(300, 500)
    selector.show()
    qtbot.wait(10)

    assert selector.column_count == 2
    assert _DoChannelSelector.columns_for_width(300) == 2
    assert _DoChannelSelector.columns_for_width(500) == 3
    assert _DoChannelSelector.columns_for_width(700) == 4


def test_do_channel_rows_restore_their_width_after_2_to_4_to_2_column_resize(qtbot):
    inspector = PropertyInspector(language="en")
    qtbot.addWidget(inspector)
    inspector.set_node(_node(), _document(), "en")
    inspector.resize(300, 500)
    inspector.show()
    qtbot.wait(10)

    dialog = inspector._dialog
    selector = dialog.findChild(_DoChannelSelector, "doChannelSelector")
    assert selector.column_count == 2
    channels = sorted(set(range(1, 5)) - set(DIRECT_PSOC_DISABLED_DO_CHANNELS))
    initial_widths = [dialog.channel_rows[channel].width() for channel in channels]

    inspector.resize(700, 500)
    qtbot.wait(10)
    assert selector.column_count == 4
    wide_widths = [dialog.channel_rows[channel].width() for channel in channels]
    assert min(wide_widths) > min(initial_widths)

    inspector.resize(300, 500)
    qtbot.wait(10)
    assert selector.column_count == 2
    compact_widths = [dialog.channel_rows[channel].width() for channel in channels]
    assert min(compact_widths) >= min(initial_widths) - 2


def test_integrated_properties_inspector_uses_dock_height_for_the_form(
    qtbot, tmp_path, monkeypatch
):
    class SimulatedScreen:
        def availableGeometry(self):
            return QRect(0, 0, 1280, 800)

    monkeypatch.setattr(QApplication, "primaryScreen", lambda: SimulatedScreen())
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    window._set_program_kind("sequence")
    window._settings_can_persist = False
    qtbot.addWidget(window)
    window.resize(1280, 800)
    window.show()
    qtbot.wait(30)

    shell = window.industrial_workspace
    shell._show_context("nav_program")
    dock = shell.properties_dock
    inspector = shell.sequence_inspector
    assert inspector is not None
    inspector.set_node(_node(), _document(), "en")
    dock.show()
    qtbot.wait(30)

    content_height = dock.widget().contentsRect().height()
    assert dock.width() >= 300
    assert inspector.height() >= content_height * 0.6
    assert inspector.form_scroll.height() >= content_height * 0.4
    assert inspector.apply_button.isVisibleTo(dock)
    assert inspector.revert_button.isVisibleTo(dock)
    for button in (inspector.apply_button, inspector.revert_button):
        top_left = button.mapTo(dock.widget(), QPoint(0, 0))
        assert dock.widget().rect().contains(QRect(top_left, button.size()))

    window.close()


def test_damaged_selected_output_is_reported_and_requires_explicit_removal(qtbot):
    damaged = 2
    inspector = PropertyInspector(
        language="en", damaged_do_channels=frozenset({damaged})
    )
    qtbot.addWidget(inspector)
    inspector.resize(300, 760)
    inspector.set_node(_node(channels=(damaged, 3)), _document(), "en")
    inspector.show()
    qtbot.wait(10)

    dialog = inspector._dialog
    assert damaged not in dialog.channel_checks
    assert damaged in dialog._selected_damaged_channels
    assert dialog.remove_damaged_button.isVisibleTo(inspector)
    assert f"DO{damaged}" in dialog.damage_note.text()
    dialog.remove_damaged_button.click()
    assert damaged not in dialog._selected_damaged_channels
    dialog.apply()
    assert damaged not in dialog.node["channels"]


def test_apply_and_revert_callbacks_still_use_staged_channel_edits(qtbot):
    inspector = PropertyInspector(language="en")
    qtbot.addWidget(inspector)
    inspector.resize(300, 760)
    inspector.set_node(_node(), _document(), "en")
    inspector.show()
    qtbot.wait(10)

    applied = []
    reverted = []
    inspector.apply_requested.connect(applied.append)
    inspector.revert_requested.connect(lambda: reverted.append(True))

    inspector._dialog.channel_checks[2].setChecked(True)
    assert inspector.dirty
    inspector.apply_button.click()
    assert applied and applied[-1]["channels"] == [1, 2]

    inspector._dialog.channel_checks[3].setChecked(True)
    qtbot.wait(0)
    assert inspector.dirty and inspector.revert_button.isEnabled()
    inspector.revert_button.click()
    assert reverted == [True]
