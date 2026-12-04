from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from scara_studio import user_paths
from scara_studio.user_paths import (
    app_data_directory,
    configure_logging,
    projects_directory,
)


def test_app_data_directory_is_created_under_requested_root(tmp_path):
    directory = app_data_directory(tmp_path / "local-app-data")
    assert directory == tmp_path / "local-app-data"
    assert directory.is_dir()


def test_projects_directory_is_created_inside_user_documents(tmp_path):
    directory = projects_directory(tmp_path / "Documents")
    assert directory == tmp_path / "Documents" / "SCARA Studio"
    assert directory.is_dir()
    (directory / "smoke.scara.json").write_text("{}", encoding="utf-8")
    assert Path(directory / "smoke.scara.json").is_file()


def test_configure_logging_writes_rotating_app_log_under_requested_root(tmp_path, isolated_app_logging):
    log_path = configure_logging(tmp_path / "local-app-data")
    assert log_path == tmp_path / "local-app-data" / "scara_studio.log"
    assert log_path.parent.is_dir()
    logger = logging.getLogger("scara_studio")
    assert len(logger.handlers) == 1
    queue_handler = logger.handlers[0]
    listener = user_paths._QUEUE_LISTENER
    assert listener is not None
    assert configure_logging(tmp_path / "local-app-data") == log_path
    assert logger.handlers == [queue_handler]
    assert user_paths._QUEUE_LISTENER is listener

    file_handler = listener.handlers[0]
    assert file_handler.maxBytes == 2 * 1024 * 1024
    assert file_handler.backupCount == 3
    logger.info("user-path logging smoke")
    assert _wait_for_log(log_path, "user-path logging smoke")


def test_full_log_queue_drops_without_blocking_modbus_caller_or_writing_inline(
    tmp_path, monkeypatch, isolated_app_logging
):
    log_path = configure_logging(tmp_path / "local-app-data")
    logger = logging.getLogger("scara_studio")
    listener = user_paths._QUEUE_LISTENER
    assert listener is not None
    sink = listener.handlers[0]
    queue_handler = logger.handlers[0]
    work_queue = queue_handler.queue
    assert queue_handler.dropped_records == 0
    listener_entered = threading.Event()
    release_listener = threading.Event()
    sink_threads = []
    original_emit = sink.emit

    def stalled_emit(record):
        sink_threads.append(threading.get_ident())
        if record.getMessage() == "listener-blocker":
            listener_entered.set()
            assert release_listener.wait(2.0)
        original_emit(record)

    monkeypatch.setattr(sink, "emit", stalled_emit)
    logger.info("listener-blocker")
    assert listener_entered.wait(1.0)
    while not work_queue.full():
        work_queue.put_nowait(
            logging.LogRecord("scara_studio", logging.INFO, __file__, 1, "queued filler", (), None)
        )

    caller_returned = threading.Event()
    caller_ident = []

    def log_from_modbus_caller():
        caller_ident.append(threading.get_ident())
        logging.getLogger("scara_studio.modbus").warning(
            "Modbus exchange failed tid=0001 unit=255 function=4 "
            "sendall_ms=1.000 response_ms=2.000 total_ms=3.000"
        )
        caller_returned.set()

    caller = threading.Thread(target=log_from_modbus_caller)
    caller.start()
    try:
        assert caller_returned.wait(0.5), "full logging queue blocked its caller"
        caller.join(0.5)
        assert not caller.is_alive()
        assert sink_threads == [listener._thread.ident]
        assert sink_threads[0] != caller_ident[0]
        assert work_queue.full()
        assert queue_handler.dropped_records == 1
    finally:
        release_listener.set()

    deadline = time.monotonic() + 2.0
    while work_queue.full() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not work_queue.full()
    logger.info("queue-drained-marker")
    assert _wait_for_log(log_path, "queue-drained-marker")
    assert "Modbus exchange failed tid=0001" not in log_path.read_text(encoding="utf-8")


def _wait_for_log(path: Path, text: str, timeout_s: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists() and text in path.read_text(encoding="utf-8"):
            return True
        time.sleep(0.01)
    return False
