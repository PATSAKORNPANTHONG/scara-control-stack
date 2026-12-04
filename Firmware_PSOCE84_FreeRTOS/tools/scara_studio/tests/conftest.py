"""Keep every app test away from the operator's persisted preferences."""

from __future__ import annotations

import importlib.util
import logging

import pytest


@pytest.fixture(autouse=True)
def discard_unobserved_document_edits(monkeypatch):
    """Legacy non-lifecycle cases may close edited windows without a modal.

    Lifecycle tests replace this handler explicitly to exercise Cancel/keep.
    Controller confirmations and every other dialog retain their real behavior.
    """
    if importlib.util.find_spec("PySide6") is None:
        return
    from PySide6.QtWidgets import QMessageBox

    original = QMessageBox.question

    def question(parent, title, text, buttons=QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, *args, **kwargs):
        if title in {"Unsaved Sequence", "Unsaved SFC"}:
            if buttons & QMessageBox.StandardButton.Discard:
                return QMessageBox.StandardButton.Discard
            return QMessageBox.StandardButton.Yes
        return original(parent, title, text, buttons, *args, **kwargs)

    monkeypatch.setattr(QMessageBox, "question", question)


@pytest.fixture(autouse=True)
def isolated_app_preferences(tmp_path, monkeypatch):
    # Domain tests still run when the optional Qt test environment is absent.
    if importlib.util.find_spec("PySide6") is None:
        return None
    from scara_studio import settings

    path = tmp_path / "app-config" / "preferences.json"
    monkeypatch.setattr(settings, "default_settings_path", lambda: path)
    return path


@pytest.fixture
def isolated_app_logging(monkeypatch):
    """Give filesystem logging tests their own handlers and queue listener."""
    from scara_studio import user_paths

    logger = logging.getLogger("scara_studio")
    previous_level = logger.level
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", logger.propagate)
    for attr in ("_QUEUE_HANDLER", "_QUEUE_LISTENER", "_FILE_HANDLER", "_LOG_PATH"):
        monkeypatch.setattr(user_paths, attr, None)

    try:
        yield
    finally:
        if user_paths._QUEUE_LISTENER is not None:
            user_paths._QUEUE_LISTENER.stop()
        if user_paths._FILE_HANDLER is not None:
            user_paths._FILE_HANDLER.close()
        logger.setLevel(previous_level)
