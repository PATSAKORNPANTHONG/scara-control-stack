"""Writable per-user locations used by the desktop application."""

from __future__ import annotations

import logging
import queue
import threading
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import QStandardPaths

_LOG_QUEUE_CAPACITY = 256
_LOGGING_LOCK = threading.RLock()
_QUEUE_HANDLER: _NonBlockingQueueHandler | None = None
_QUEUE_LISTENER: _BlockingQueueListener | None = None
_FILE_HANDLER: RotatingFileHandler | None = None
_LOG_PATH: Path | None = None


class _NonBlockingQueueHandler(QueueHandler):
    """Drop records when the bounded background log queue is full."""

    def __init__(
        self,
        log_queue: queue.Queue[logging.LogRecord],
        listener: _BlockingQueueListener,
    ) -> None:
        super().__init__(log_queue)
        self._listener = listener
        self._dropped_records = 0
        self._dropped_records_lock = threading.Lock()

    @property
    def dropped_records(self) -> int:
        """Count records dropped because the bounded queue was full."""
        with self._dropped_records_lock:
            return self._dropped_records

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            with self._dropped_records_lock:
                self._dropped_records += 1

    def flush(self) -> None:
        worker = self._listener._thread
        if worker is None or not worker.is_alive():
            return
        flushed = threading.Event()
        barrier = logging.LogRecord("scara_studio", logging.NOTSET, "", 0, "", (), None)
        barrier._scara_studio_flush_event = flushed
        self.queue.put(barrier)
        flushed.wait()


class _BlockingQueueListener(QueueListener):
    """Drain queued records before shutdown, even if the queue is full."""

    def handle(self, record: logging.LogRecord) -> None:
        flushed = getattr(record, "_scara_studio_flush_event", None)
        if flushed is not None:
            try:
                for handler in self.handlers:
                    handler.flush()
            finally:
                flushed.set()
            return
        super().handle(record)

    def enqueue_sentinel(self) -> None:
        self.queue.put(self._sentinel)


def app_data_directory(root: str | Path | None = None) -> Path:
    """Return the platform's local application-data directory and create it."""
    if root is None:
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
        if not location:
            raise OSError("Windows did not provide a writable application-data location")
        directory = Path(location)
    else:
        directory = Path(root)
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def projects_directory(root: str | Path | None = None) -> Path:
    """Return a user Documents folder for SCARA recipes and create it."""
    if root is None:
        location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        if not location:
            raise OSError("Windows did not provide a user Documents location")
        documents = Path(location)
    else:
        documents = Path(root)
    directory = documents / "SCARA Studio"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def configure_logging(root: str | Path | None = None) -> Path:
    """Configure asynchronous rotating logs in the per-user app-data folder."""
    global _FILE_HANDLER, _LOG_PATH, _QUEUE_HANDLER, _QUEUE_LISTENER

    directory = app_data_directory(root)
    log_path = directory / "scara_studio.log"
    logger = logging.getLogger("scara_studio")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    log_path = log_path.resolve()
    with _LOGGING_LOCK:
        if (
            log_path == _LOG_PATH
            and _QUEUE_HANDLER in logger.handlers
            and _QUEUE_LISTENER is not None
            and _QUEUE_LISTENER._thread is not None
            and _QUEUE_LISTENER._thread.is_alive()
        ):
            return log_path

        if _QUEUE_HANDLER is not None:
            logger.removeHandler(_QUEUE_HANDLER)
        if _QUEUE_LISTENER is not None:
            _QUEUE_LISTENER.stop()
        if _FILE_HANDLER is not None:
            _FILE_HANDLER.close()
        _QUEUE_HANDLER = None
        _QUEUE_LISTENER = None
        _FILE_HANDLER = None
        _LOG_PATH = None

        for handler in tuple(logger.handlers):
            if isinstance(handler, RotatingFileHandler):
                logger.removeHandler(handler)
                handler.close()

        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        record_queue: queue.Queue[logging.LogRecord] = queue.Queue(
            maxsize=_LOG_QUEUE_CAPACITY
        )
        listener = _BlockingQueueListener(
            record_queue,
            file_handler,
            respect_handler_level=True,
        )
        queue_handler = _NonBlockingQueueHandler(record_queue, listener)
        logger.addHandler(queue_handler)
        try:
            listener.start()
        except Exception:
            logger.removeHandler(queue_handler)
            file_handler.close()
            raise
        _FILE_HANDLER = file_handler
        _QUEUE_HANDLER = queue_handler
        _QUEUE_LISTENER = listener
        _LOG_PATH = log_path
    return log_path
