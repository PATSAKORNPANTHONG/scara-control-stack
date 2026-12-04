"""Bounded, deterministic scheduling for extension mailbox writes.

The scheduler itself is transport-free. The shared worker is responsible for
placing these writes ahead of heartbeat/status work and for keeping upload
chunks below due telemetry. It never grants permission to write; that remains
an explicit worker gate and is disabled in the shipped GUI.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from .protocol import ControlRequest, Operation


class WritePriority(IntEnum):
    STOP = 0
    CONTROL = 1
    HEARTBEAT = 2
    UPLOAD_CHUNK = 4


@dataclass(frozen=True)
class ScheduledWrite:
    request: ControlRequest
    priority: WritePriority
    endpoint_generation: int
    sequence: int
    enqueued_at: float
    expires_at: float | None


class BoundedWriteScheduler:
    """A small FIFO-with-priorities queue; not a motion-safety authority."""

    def __init__(
        self,
        *,
        max_pending: int = 32,
        reserved_control_slots: int = 4,
        reserved_stop_slots: int = 1,
        max_upload_pending: int = 4,
    ) -> None:
        if max_pending < 4:
            raise ValueError("max_pending must be at least 4")
        if not 1 <= reserved_control_slots < max_pending:
            raise ValueError("reserved_control_slots must be in 1..max_pending-1")
        if not 1 <= reserved_stop_slots < max_pending - reserved_control_slots:
            raise ValueError("reserved_stop_slots must leave capacity for control and upload")
        if not 1 <= max_upload_pending <= max_pending - reserved_control_slots - reserved_stop_slots:
            raise ValueError("max_upload_pending exceeds the non-reserved queue capacity")
        self.max_pending = max_pending
        self.reserved_control_slots = reserved_control_slots
        self.reserved_stop_slots = reserved_stop_slots
        self.max_upload_pending = max_upload_pending
        self._items: list[ScheduledWrite] = []
        self._sequence = 0

    @staticmethod
    def priority_for(request: ControlRequest) -> WritePriority:
        if request.operation == Operation.STOP:
            return WritePriority.STOP
        if request.operation == Operation.HEARTBEAT:
            return WritePriority.HEARTBEAT
        if request.operation == Operation.UPLOAD_CHUNK:
            return WritePriority.UPLOAD_CHUNK
        return WritePriority.CONTROL

    @property
    def pending_count(self) -> int:
        return len(self._items)

    @property
    def pending_upload_count(self) -> int:
        return sum(item.priority == WritePriority.UPLOAD_CHUNK for item in self._items)

    def submit(
        self,
        request: ControlRequest,
        *,
        endpoint_generation: int,
        now: float,
        expires_at: float | None,
    ) -> bool:
        priority = self.priority_for(request)

        # A queued heartbeat that has not yet reached the PLC can be replaced
        # by the newest lease token/request ID; publishing both is redundant.
        if priority == WritePriority.HEARTBEAT:
            for index, item in enumerate(self._items):
                if (
                    item.priority == WritePriority.HEARTBEAT
                    and item.endpoint_generation == endpoint_generation
                ):
                    self._items[index] = ScheduledWrite(
                        request, priority, endpoint_generation, item.sequence, now, expires_at
                    )
                    return True

        if priority == WritePriority.UPLOAD_CHUNK:
            if self.pending_upload_count >= self.max_upload_pending:
                return False
            if len(self._items) >= (
                self.max_pending - self.reserved_control_slots - self.reserved_stop_slots
            ):
                return False
        elif priority != WritePriority.STOP and len(self._items) >= (
            self.max_pending - self.reserved_stop_slots
        ):
            return False
        elif priority == WritePriority.STOP and len(self._items) >= self.max_pending:
        # STOP may displace a not-yet-published bulk chunk, but never a
        # control request or heartbeat. A reserved slot keeps the first STOP
        # from being crowded out by normal queued work. All other full-queue
        # submissions are rejected rather than silently discarded.
            if priority == WritePriority.STOP:
                upload_indices = [
                    index for index, item in enumerate(self._items)
                    if item.priority == WritePriority.UPLOAD_CHUNK
                ]
                if not upload_indices:
                    return False
                del self._items[upload_indices[-1]]
            else:
                return False

        self._sequence += 1
        self._items.append(
            ScheduledWrite(
                request, priority, endpoint_generation, self._sequence, now, expires_at
            )
        )
        return True

    def peek_next(
        self, *, now: float, endpoint_generation: int
    ) -> tuple[ScheduledWrite | None, tuple[ScheduledWrite, ...]]:
        expired = self._discard_expired(now)
        stale = [item for item in self._items if item.endpoint_generation != endpoint_generation]
        if stale:
            stale_ids = {item.sequence for item in stale}
            self._items = [item for item in self._items if item.sequence not in stale_ids]
        dropped = tuple((*expired, *stale))
        if not self._items:
            return None, dropped
        item = min(self._items, key=lambda entry: (entry.priority, entry.sequence))
        return item, dropped

    def pop_next(
        self, *, now: float, endpoint_generation: int
    ) -> tuple[ScheduledWrite | None, tuple[ScheduledWrite, ...]]:
        item, dropped = self.peek_next(now=now, endpoint_generation=endpoint_generation)
        if item is not None:
            self._items.remove(item)
        return item, dropped

    def clear(self) -> tuple[ScheduledWrite, ...]:
        items = tuple(self._items)
        self._items.clear()
        return items

    def _discard_expired(self, now: float) -> tuple[ScheduledWrite, ...]:
        expired = tuple(
            item for item in self._items
            if item.expires_at is not None and now >= item.expires_at
        )
        if expired:
            expired_ids = {item.sequence for item in expired}
            self._items = [item for item in self._items if item.sequence not in expired_ids]
        return expired
