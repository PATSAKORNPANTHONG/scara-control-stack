from PySide6.QtCore import QSettings

from scara_studio.payload_range import PayloadRange, classify_payload
from scara_studio.app import MainWindow
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


def test_payload_limits_persist_and_invalid_restored_threshold_stays_unavailable(
    qtbot, tmp_path
):
    path = str(tmp_path / "layout.ini")
    settings = QSettings(path, QSettings.Format.IniFormat)
    settings.setValue("window/geometry", "keep-existing-value")

    first = DirectPsocPanel(settings=settings)
    qtbot.addWidget(first)
    assert first.payload_overload_g.value() == 400.0
    first.payload_target_g.setValue(140.0)
    first.payload_tolerance_g.setValue(20.0)
    first.payload_overload_g.setValue(410.0)
    settings.sync()

    restored = DirectPsocPanel(settings=QSettings(path, QSettings.Format.IniFormat))
    qtbot.addWidget(restored)
    assert restored.payload_target_g.value() == 140.0
    assert restored.payload_tolerance_g.value() == 20.0
    assert restored.payload_overload_g.value() == 410.0
    assert settings.value("window/geometry") == "keep-existing-value"

    # Equality with the Good upper bound is invalid and must survive restart
    # as an unavailable classification, with a visible explanation.
    restored.payload_overload_g.setValue(160.0)
    settings.sync()
    invalid = DirectPsocPanel(settings=QSettings(path, QSettings.Format.IniFormat))
    qtbot.addWidget(invalid)
    limits = (
        invalid.payload_target_g.value(),
        invalid.payload_tolerance_g.value(),
        invalid.payload_overload_g.value(),
    )
    assert invalid.payload_overload_g.value() == 160.0
    assert classify_payload(160.0, *limits) is PayloadRange.UNAVAILABLE
    assert "Overload threshold must be greater" in invalid.payload_good_range_label.text()


def test_main_window_persists_payload_limits_in_its_existing_layout_settings(
    qtbot, tmp_path
):
    preferences_path = tmp_path / "preferences.json"
    first = MainWindow(settings_path=preferences_path)
    qtbot.addWidget(first)
    first.direct_psoc_panel.payload_target_g.setValue(150.0)
    first.direct_psoc_panel.payload_tolerance_g.setValue(25.0)
    first.direct_psoc_panel.payload_overload_g.setValue(425.0)
    first.close()

    reopened = MainWindow(settings_path=preferences_path)
    qtbot.addWidget(reopened)
    panel = reopened.direct_psoc_panel
    assert panel.payload_target_g.value() == 150.0
    assert panel.payload_tolerance_g.value() == 25.0
    assert panel.payload_overload_g.value() == 425.0
    reopened.close()
