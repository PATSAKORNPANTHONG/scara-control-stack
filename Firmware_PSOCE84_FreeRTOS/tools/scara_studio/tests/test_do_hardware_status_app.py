"""The user annotation is shared and persisted without a controller action."""

from copy import deepcopy

from scara_studio.app import MainWindow
from scara_studio.hardware_status import DEFAULT_DAMAGED_DO_CHANNELS
from scara_studio.settings import AppPreferences, load_preferences, save_preferences


def test_hardware_status_edit_updates_editor_and_persists_without_io(qtbot, tmp_path):
    path = tmp_path / "preferences.json"
    window = MainWindow(settings_path=path)
    qtbot.addWidget(window)
    before = deepcopy(window.document)
    panel = window.direct_psoc_panel
    assert panel.damaged_do_channels == DEFAULT_DAMAGED_DO_CHANNELS
    assert panel._worker is None

    # Physical row 3 is DO4; its saved annotation remains one-based.
    panel.hardware_status_combos[3].setCurrentIndex(1)
    expected = DEFAULT_DAMAGED_DO_CHANNELS | {4}
    assert panel.damaged_do_channels == expected
    assert window._damaged_do_channels == expected
    assert window.editor._damaged_do_channels == expected
    assert frozenset(load_preferences(path).preferences.damaged_do_channels) == expected
    assert window.document == before
    assert panel._worker is None
    assert not panel._armed and not panel.sequence_active
    window.close()

    restored = MainWindow(settings_path=path)
    qtbot.addWidget(restored)
    assert restored.direct_psoc_panel.damaged_do_channels == expected
    assert restored.editor._damaged_do_channels == expected
    assert restored.direct_psoc_panel._worker is None
    restored.close()


def test_all_normal_preference_survives_close_and_load(qtbot, tmp_path):
    path = tmp_path / "preferences.json"
    save_preferences(AppPreferences(damaged_do_channels=()), path)
    window = MainWindow(settings_path=path)
    qtbot.addWidget(window)
    assert window.direct_psoc_panel.damaged_do_channels == frozenset()
    assert window.editor._damaged_do_channels == frozenset()
    window.close()
    assert load_preferences(path).preferences.damaged_do_channels == ()


def test_status_save_does_not_commit_or_depend_on_invalid_opcua_endpoint_draft(qtbot, tmp_path):
    path = tmp_path / "preferences.json"
    endpoint = "opc.tcp://127.0.0.1:4840"
    save_preferences(AppPreferences(opcua_endpoint=endpoint), path)
    window = MainWindow(settings_path=path)
    qtbot.addWidget(window)
    window.opcua_endpoint_edit.setText("opc.tcp://192.168.1.50:4840")
    window.direct_psoc_panel.hardware_status_combos[3].setCurrentIndex(1)
    saved = load_preferences(path).preferences
    assert saved.opcua_endpoint == endpoint
    assert saved.damaged_do_channels == (4,)
    assert window.direct_psoc_panel._worker is None
    window.opcua_endpoint_edit.setText(endpoint)
    window.close()
