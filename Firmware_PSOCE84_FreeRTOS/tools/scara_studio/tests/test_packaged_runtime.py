from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import scara_studio.app as app_module
from scara_studio import __version__
from scara_studio.domain import validate_project
from scara_studio import payload_opcua, user_paths
from PySide6.QtCore import QStandardPaths
from scara_studio.user_paths import projects_directory


def test_bundled_example_loads_from_arbitrary_install_working_directory(tmp_path, monkeypatch):
    install_dir = tmp_path / "Program Files" / "SCARA Studio"
    install_dir.mkdir(parents=True)
    monkeypatch.chdir(install_dir)

    example = app_module._load_bundled_example()

    assert validate_project(example).data == example
    assert example["document_id"] == "example_pick_place_v1"
    assert list(install_dir.iterdir()) == []


def test_save_and_open_dialogs_use_user_documents_not_install_directory(
    qtbot, tmp_path, monkeypatch, isolated_app_logging
):
    install_dir = tmp_path / "Program Files" / "SCARA Studio"
    install_dir.mkdir(parents=True)
    documents = tmp_path / "User Documents"
    local_app_data = tmp_path / "User AppData" / "SCARA Studio"

    def writable_location(location):
        if location == QStandardPaths.StandardLocation.DocumentsLocation:
            return str(documents)
        if location == QStandardPaths.StandardLocation.AppLocalDataLocation:
            return str(local_app_data)
        raise AssertionError(f"Unexpected Qt standard path: {location}")

    monkeypatch.setattr(user_paths.QStandardPaths, "writableLocation", staticmethod(writable_location))
    default_projects = projects_directory()
    monkeypatch.chdir(install_dir)

    saved_path = default_projects / "operator_recipe.scara.json"
    save_dialog_calls: list[tuple[str, str]] = []

    def choose_save_path(*args):
        save_dialog_calls.append((args[1], args[2]))
        return str(saved_path), "SCARA programs (*.scara.json)"

    monkeypatch.setattr(app_module.QFileDialog, "getSaveFileName", staticmethod(choose_save_path))
    window = app_module.MainWindow()
    qtbot.addWidget(window)
    window.project_type_picker.sequence_button.click()
    assert window.program_kind == "sequence"
    original_document = copy.deepcopy(window.document)
    window.save_project()

    assert save_dialog_calls
    assert Path(save_dialog_calls[0][1]).parent == default_projects
    assert saved_path.is_file()
    assert window.document == original_document

    window.editor._insert_type("wait_time", None, len(window.document["blocks"]))
    open_dialog_calls: list[tuple[str, str]] = []

    def choose_open_path(*args):
        open_dialog_calls.append((args[1], args[2]))
        return str(saved_path), "SCARA programs (*.scara.json)"

    monkeypatch.setattr(app_module.QFileDialog, "getOpenFileName", staticmethod(choose_open_path))
    window.open_project()

    assert open_dialog_calls
    assert Path(open_dialog_calls[0][1]) == default_projects
    assert window.document == original_document

    log_path = app_module.configure_logging()
    app_module.LOGGER.info("packaged runtime user-data smoke")
    for handler in app_module.LOGGER.handlers:
        handler.flush()

    assert log_path == local_app_data / "scara_studio.log"
    assert "packaged runtime user-data smoke" in log_path.read_text(encoding="utf-8")
    assert list(install_dir.iterdir()) == []
    window.close()


def test_main_logs_runtime_version_before_creating_window(monkeypatch, tmp_path):
    events = []
    publisher = Mock()
    payload_signal = Mock()
    emergency_signal = Mock()
    quit_signal = Mock()

    class FakeApplication:
        aboutToQuit = quit_signal

        def __init__(self, _argv):
            pass

        def setApplicationName(self, _name):
            pass

        def setOrganizationName(self, _name):
            pass

        def setWindowIcon(self, _icon):
            pass

        def exec(self):
            return 0

    class FakeWindow:
        direct_psoc_panel = SimpleNamespace(
            payload_decision_changed=payload_signal,
            emergency_changed=emergency_signal,
        )

        def __init__(self):
            events.append("window created")

        def show(self):
            events.append("window shown")

    monkeypatch.setattr(app_module, "QApplication", FakeApplication)
    monkeypatch.setattr(app_module, "_application_icon", lambda: None)
    monkeypatch.setattr(app_module, "configure_logging", lambda: tmp_path / "scara_studio.log")
    monkeypatch.setattr(app_module, "MainWindow", FakeWindow)
    monkeypatch.setattr(payload_opcua, "PayloadPublisher", Mock(return_value=publisher))
    monkeypatch.setattr(app_module.LOGGER, "info", lambda message, *args: events.append(message % args))

    assert app_module.main() == 0

    version_line = f"SCARA Studio version: {__version__}"
    assert events.count(version_line) == 1
    assert events.index(version_line) < events.index("window created") < events.index("window shown")
    payload_signal.connect.assert_called_once_with(publisher.update)
    emergency_signal.connect.assert_called_once_with(publisher.update_emergency)
    quit_signal.connect.assert_called_once_with(publisher.close)
    publisher.start.assert_called_once_with()
