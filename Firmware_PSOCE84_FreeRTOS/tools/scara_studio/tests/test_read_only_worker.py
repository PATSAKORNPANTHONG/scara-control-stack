from __future__ import annotations

import json
import time
from pathlib import Path

from scara_studio.protocol import ControlRequest, Operation
from scara_studio.read_only_worker import SharedReadOnlyMonitorWorker, _Endpoint
from scara_studio.write_scheduler import ScheduledWrite, WritePriority

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"


def _prepare_request():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return ControlRequest(
        Operation.PREPARE_SETTINGS,
        10,
        session_id=3,
        boot_id=fixture["boot_id"],
        upload_id=91,
        program_revision=fixture["base_settings_crc32"],
        total_image_words=58,
        image_crc32=fixture["candidate_settings_crc32"],
        parameter=1,
        commit_token=2,
        settings_words=tuple(fixture["candidate_payload_words"]),
    )


def test_settings_write_gate_and_queue_are_separate_default_deny_paths():
    rejected = []
    worker = SharedReadOnlyMonitorWorker()
    worker.settings_request_rejected.connect(lambda request, reason: rejected.append((request, reason)))
    request = _prepare_request()
    assert not worker.queue_settings_request(request)
    assert rejected[-1] == (request, "Retained-settings writes are disabled in this GUI build")
    assert worker._settings_write_scheduler.pending_count == 0


def test_generic_write_gate_cannot_publish_settings_and_settings_queue_rejects_motion():
    generic_rejected = []
    worker = SharedReadOnlyMonitorWorker(write_gate=lambda *_: True)
    worker.request_rejected.connect(lambda request, reason: generic_rejected.append((request, reason)))
    worker._extension_endpoint = _Endpoint("127.0.0.1", 1503, 1)
    worker._extension_connected_generation = 4
    request = _prepare_request()
    assert not worker.queue_extension_request(request)
    assert "settings-only queue" in generic_rejected[-1][1]
    assert worker._write_scheduler.pending_count == 0

    settings_rejected = []
    worker = SharedReadOnlyMonitorWorker(settings_write_gate=lambda *_: True)
    worker.settings_request_rejected.connect(lambda request, reason: settings_rejected.append((request, reason)))
    worker._extension_endpoint = _Endpoint("127.0.0.1", 1503, 1)
    worker._extension_connected_generation = 9
    assert worker.queue_settings_request(
        ControlRequest(Operation.HELLO, 1, session_id=3, commit_token=1)
    ) is True
    assert worker._settings_write_scheduler.pending_count == 1
    assert worker._write_scheduler.pending_count == 0

    disallowed = ControlRequest(
        Operation.RUN,
        2,
        session_id=3,
        boot_id=0x12345678,
        run_id=1,
        commit_token=2,
    )
    assert not worker.queue_settings_request(disallowed)
    assert "only HELLO" in settings_rejected[-1][1]


def test_worker_announces_settings_publication_start_before_transport_write():
    events = []

    class FakeClient:
        def write_control_request(self, request):
            assert events == [("started", request)]
            events.append(("write", request))

    worker = SharedReadOnlyMonitorWorker(settings_write_gate=lambda *_: True)
    worker.settings_request_started.connect(lambda request: events.append(("started", request)))
    worker.settings_request_published.connect(lambda request: events.append(("published", request)))
    request = _prepare_request()
    item = ScheduledWrite(
        request,
        WritePriority.CONTROL,
        endpoint_generation=1,
        sequence=1,
        enqueued_at=0.0,
        expires_at=None,
    )

    assert worker._execute_scheduled_settings_write(FakeClient(), None, item) is None
    assert [event for event, _request in events] == ["started", "write", "published"]


def test_worker_classifies_any_post_start_write_failure_as_uncertain():
    events = []

    class FailingClient:
        def write_control_request(self, _request):
            raise OSError("connection lost during FC16")

    worker = SharedReadOnlyMonitorWorker(settings_write_gate=lambda *_: True)
    worker.settings_request_started.connect(lambda request: events.append(("started", request)))
    worker.settings_request_uncertain.connect(
        lambda request, reason: events.append(("uncertain", request, reason))
    )
    worker.settings_request_rejected.connect(
        lambda request, reason: events.append(("rejected", request, reason))
    )
    request = _prepare_request()
    item = ScheduledWrite(
        request,
        WritePriority.CONTROL,
        endpoint_generation=1,
        sequence=1,
        enqueued_at=0.0,
        expires_at=None,
    )

    result = worker._execute_scheduled_settings_write(FailingClient(), None, item)
    assert result is not None and "connection lost" in result
    assert [event[0] for event in events] == ["started", "uncertain"]
    assert "outcome is uncertain" in events[-1][2]


def test_stop_queued_after_generic_peek_atomically_preempts_settings_dispatch():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    worker = SharedReadOnlyMonitorWorker(
        write_gate=lambda *_: False,
        settings_write_gate=lambda *_: True,
    )
    worker._extension_endpoint = _Endpoint("127.0.0.1", 1503, 1)
    worker._extension_connected_generation = 4
    settings = _prepare_request()
    assert worker.queue_settings_request(settings)
    settings_rejected = []
    worker.settings_request_rejected.connect(
        lambda request, reason: settings_rejected.append((request, reason))
    )

    # Reproduce the event-loop's generic queue peek. STOP arrives after this
    # peek but before the settings scheduler's atomic dispatch claim.
    assert worker._next_scheduled_write(
        now=time.monotonic(), endpoint_generation=4, pop=False
    ) is None
    stop = ControlRequest(
        Operation.STOP,
        11,
        session_id=3,
        boot_id=fixture["boot_id"],
        run_id=1,
        commit_token=3,
    )
    assert worker.queue_extension_request(stop)

    settings_item, stop_item = worker._claim_settings_dispatch(
        now=time.monotonic(), endpoint_generation=4
    )
    assert settings_item is None
    assert stop_item is not None and stop_item.request == stop
    assert worker._settings_write_scheduler.pending_count == 0

    writes = []
    started = []
    stop_rejected = []

    class FakeClient:
        def write_control_request(self, request):
            writes.append(request)

    worker.settings_request_started.connect(lambda request: started.append(request))
    worker.request_rejected.connect(lambda request, reason: stop_rejected.append((request, reason)))
    assert worker._execute_scheduled_write(FakeClient(), None, stop_item) is None
    assert writes == []
    assert started == []
    assert settings_rejected == [
        (settings, "Retained-settings request rejected because STOP preempted the settings transaction")
    ]
    assert stop_rejected == [(stop, "Extension write safety gate is closed")]

    settings_item, stop_item = worker._claim_settings_dispatch(
        now=time.monotonic(), endpoint_generation=4
    )
    assert stop_item is None
    assert settings_item is None
    assert worker._settings_write_scheduler.pending_count == 0
    assert writes == []
    assert started == []


def test_stop_arriving_before_publication_start_clears_selected_and_pending_settings():
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    worker = SharedReadOnlyMonitorWorker(
        write_gate=lambda *_: False,
        settings_write_gate=lambda *_: True,
    )
    worker._extension_endpoint = _Endpoint("127.0.0.1", 1503, 1)
    worker._extension_connected_generation = 4
    settings = _prepare_request()
    pending_cancel = ControlRequest(
        Operation.CANCEL_SETTINGS,
        12,
        session_id=3,
        boot_id=fixture["boot_id"],
        upload_id=91,
        program_revision=fixture["base_settings_crc32"],
        image_crc32=fixture["candidate_settings_crc32"],
        parameter=1,
        commit_token=3,
    )
    assert worker.queue_settings_request(settings)
    assert worker.queue_settings_request(pending_cancel)
    selected = worker._next_scheduled_settings_write(
        now=time.monotonic(), endpoint_generation=4, pop=True
    )
    assert selected is not None and selected.request == settings

    stop = ControlRequest(
        Operation.STOP,
        11,
        session_id=3,
        boot_id=fixture["boot_id"],
        run_id=1,
        commit_token=4,
    )
    assert worker.queue_extension_request(stop)

    writes = []
    started = []
    published = []
    uncertain = []
    settings_rejected = []
    stop_rejected = []

    class FakeClient:
        def write_control_request(self, request):
            writes.append(request)

    worker.settings_request_started.connect(lambda request: started.append(request))
    worker.settings_request_published.connect(lambda request: published.append(request))
    worker.settings_request_uncertain.connect(
        lambda request, reason: uncertain.append((request, reason))
    )
    worker.settings_request_rejected.connect(
        lambda request, reason: settings_rejected.append((request, reason))
    )
    worker.request_rejected.connect(lambda request, reason: stop_rejected.append((request, reason)))

    assert worker._execute_scheduled_settings_write(FakeClient(), None, selected) is None
    assert writes == []
    assert started == []
    assert published == []
    assert uncertain == []
    assert worker._settings_write_scheduler.pending_count == 0
    assert {request for request, _reason in settings_rejected} == {settings, pending_cancel}
    assert all("STOP preempted" in reason for _request, reason in settings_rejected)
    assert stop_rejected == [(stop, "Extension write safety gate is closed")]

