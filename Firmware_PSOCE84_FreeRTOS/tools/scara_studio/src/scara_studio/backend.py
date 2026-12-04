"""Backend service contract shared by offline and future PLC adapters.

Implementations must expose their mode explicitly. A simulation backend's
``connect`` and ``upload`` methods are local-only and must never imply that a
PLC or robot was contacted.
"""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

ProgramT = TypeVar("ProgramT", contravariant=True)
UploadT = TypeVar("UploadT", covariant=True)
StatusT = TypeVar("StatusT", covariant=True)
EventT = TypeVar("EventT", covariant=True)


@runtime_checkable
class ProgramBackend(Protocol[ProgramT, UploadT, StatusT, EventT]):
    """Application service API for a program execution backend."""

    @property
    def mode(self) -> str:
        """Return a truthful mode label such as ``simulation`` or ``live``."""
        ...

    def connect(self) -> None:
        """Prepare the backend; simulation implementations must stay offline."""
        ...

    def status(self) -> StatusT:
        """Return the latest backend-specific status snapshot."""
        ...

    def upload(self, program: ProgramT) -> UploadT:
        """Load/stage a program using the backend's explicit mode semantics."""
        ...

    def run(self) -> None: ...

    def step(self) -> None: ...

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...

    def events(self, after_sequence: int = 0) -> tuple[EventT, ...]:
        """Return retained events newer than the caller's monotonic cursor."""
        ...
