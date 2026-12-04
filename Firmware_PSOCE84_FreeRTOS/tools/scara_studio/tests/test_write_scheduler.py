from __future__ import annotations

from scara_studio.protocol import ControlRequest, Operation
from scara_studio.write_scheduler import BoundedWriteScheduler, WritePriority


def request(operation: Operation, request_id: int) -> ControlRequest:
    if operation == Operation.UPLOAD_CHUNK:
        return ControlRequest(
            operation=operation,
            request_id=request_id,
            upload_id=1,
            total_image_words=40,
            chunk_words=(request_id,),
        )
    return ControlRequest(operation=operation, request_id=request_id)


def submit(queue, control_request, *, now=1.0, generation=7, ttl_s=10.0):
    return queue.submit(
        control_request,
        endpoint_generation=generation,
        now=now,
        expires_at=None if ttl_s is None else now + ttl_s,
    )


def pop(queue, *, now=1.0, generation=7):
    item, dropped = queue.pop_next(now=now, endpoint_generation=generation)
    assert dropped == ()
    return item


def test_scheduler_orders_stop_control_heartbeat_and_upload_fifo():
    queue = BoundedWriteScheduler()
    items = [
        request(Operation.UPLOAD_CHUNK, 1),
        request(Operation.HEARTBEAT, 2),
        request(Operation.RUN, 3),
        request(Operation.STOP, 4),
        request(Operation.PAUSE, 5),
    ]
    assert all(submit(queue, item) for item in items)

    observed = [pop(queue).request.request_id for _ in items]

    assert observed == [4, 3, 5, 2, 1]
    assert queue.pending_count == 0


def test_heartbeat_coalesces_to_latest_pending_request():
    queue = BoundedWriteScheduler()
    assert submit(queue, request(Operation.HEARTBEAT, 1))
    assert submit(queue, request(Operation.HEARTBEAT, 2))

    latest = pop(queue)

    assert latest.request.request_id == 2
    assert latest.priority == WritePriority.HEARTBEAT
    assert queue.pending_count == 0


def test_bulk_upload_is_bounded_and_control_capacity_is_reserved():
    queue = BoundedWriteScheduler(max_pending=8, reserved_control_slots=2, max_upload_pending=4)
    uploads = [request(Operation.UPLOAD_CHUNK, request_id) for request_id in range(1, 6)]
    assert all(submit(queue, item) for item in uploads[:4])
    assert not submit(queue, uploads[4])
    assert submit(queue, request(Operation.HEARTBEAT, 6))
    assert submit(queue, request(Operation.PAUSE, 7))
    assert submit(queue, request(Operation.RUN, 8))
    assert not submit(queue, request(Operation.RESET_RUN, 9))
    assert queue.pending_count == 7

    assert submit(queue, request(Operation.STOP, 10))
    assert queue.pending_count == 8
    assert queue.pending_upload_count == 4
    assert [pop(queue).request.request_id for _ in range(8)] == [10, 7, 8, 6, 1, 2, 3, 4]


def test_expired_and_old_endpoint_generation_requests_are_discarded():
    queue = BoundedWriteScheduler()
    expired = request(Operation.RUN, 1)
    stale_endpoint = request(Operation.PAUSE, 2)
    current = request(Operation.HEARTBEAT, 3)
    assert submit(queue, expired, now=1.0, ttl_s=0.1)
    assert submit(queue, stale_endpoint, generation=6)
    assert submit(queue, current)

    item, dropped = queue.peek_next(now=1.2, endpoint_generation=7)

    assert item.request.request_id == 3
    assert {entry.request.request_id for entry in dropped} == {1, 2}
    assert queue.pending_count == 1


def test_stop_has_reserved_capacity_and_can_displace_bulk_chunk_when_full():
    queue = BoundedWriteScheduler(max_pending=4, reserved_control_slots=1, max_upload_pending=2)
    assert submit(queue, request(Operation.UPLOAD_CHUNK, 1))
    assert submit(queue, request(Operation.UPLOAD_CHUNK, 2))
    assert submit(queue, request(Operation.PAUSE, 4))
    assert not submit(queue, request(Operation.RESUME, 5))

    assert submit(queue, request(Operation.STOP, 6))
    assert submit(queue, request(Operation.STOP, 7))
    ids = [pop(queue).request.request_id for _ in range(4)]
    assert ids == [6, 7, 4, 1]


def test_stop_slot_is_reserved_even_when_control_queue_is_full():
    queue = BoundedWriteScheduler(max_pending=4, reserved_control_slots=1, max_upload_pending=2)
    assert submit(queue, request(Operation.PAUSE, 1))
    assert submit(queue, request(Operation.RESUME, 2))
    assert submit(queue, request(Operation.RESET_RUN, 3))
    assert not submit(queue, request(Operation.RUN, 4))

    assert submit(queue, request(Operation.STOP, 5))
    assert [pop(queue).request.request_id for _ in range(4)] == [5, 1, 2, 3]


def test_scheduler_rejects_invalid_capacity_configuration():
    try:
        BoundedWriteScheduler(
            max_pending=4, reserved_control_slots=2, reserved_stop_slots=1,
            max_upload_pending=2,
        )
    except ValueError as exc:
        assert "max_upload_pending" in str(exc)
    else:
        raise AssertionError("invalid capacity should fail closed")
