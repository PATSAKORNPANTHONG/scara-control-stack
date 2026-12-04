"""Service boundary for manual controls that exist only in the offline simulator."""

from __future__ import annotations

from .simulation import ProgramState, SimulationBackend


class SimulationManualService:
    """Expose bounded virtual preview controls without depending on Qt widgets.

    These controls nudge the simulator's illustrative Cartesian endpoint. They
    are not joint jog, inverse kinematics, homing, or robot I/O operations.
    """

    def __init__(self, backend: SimulationBackend) -> None:
        if not isinstance(backend, SimulationBackend):
            raise TypeError("Manual preview controls require the offline simulation backend")
        self._backend = backend

    def jog_endpoint(self, axis: int, delta_mm: float) -> None:
        self._require_idle()
        self._backend.virtual_jog_endpoint(axis, delta_mm)

    def set_preview_origin(self) -> None:
        self._require_idle()
        self._backend.virtual_set_origin()

    def set_virtual_do(self, channel: int, value: bool) -> None:
        self._require_idle()
        self._backend.virtual_set_do(channel, value)

    def _require_idle(self) -> None:
        if self._backend.status().state in (ProgramState.RUNNING, ProgramState.PAUSED):
            raise RuntimeError("Virtual manual preview controls are locked while a simulation is running or paused")
