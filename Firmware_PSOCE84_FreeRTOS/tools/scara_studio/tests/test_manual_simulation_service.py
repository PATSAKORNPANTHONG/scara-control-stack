from __future__ import annotations

import json
from pathlib import Path

import pytest
from scara_studio.manual_simulation import SimulationManualService
from scara_studio.simulation import ProgramState, SimulationBackend

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"


class ManualClock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def _backend() -> SimulationBackend:
    backend = SimulationBackend()
    backend.connect()
    backend.upload(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    return backend


def test_manual_service_changes_only_virtual_endpoint_and_output():
    backend = _backend()
    service = SimulationManualService(backend)

    service.jog_endpoint(0, 12.5)
    service.set_virtual_do(4, True)
    snapshot = backend.snapshot()
    assert snapshot.pose_mm == (12.5, 0.0, 0.0)
    assert snapshot.digital_outputs[3] is True
    assert backend.mode == "simulation"

    service.set_preview_origin()
    assert backend.snapshot().pose_mm == (0.0, 0.0, 0.0)


@pytest.mark.parametrize("state", [ProgramState.RUNNING, ProgramState.PAUSED])
def test_manual_service_locks_virtual_controls_during_program_execution(state):
    if state == ProgramState.PAUSED:
        backend = SimulationBackend(clock=ManualClock())
        backend.connect()
        backend.upload(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    else:
        backend = _backend()
    service = SimulationManualService(backend)
    backend.run()
    if state == ProgramState.PAUSED:
        backend.pause()
        backend._clock.now += 1.0
        backend.tick()
    assert backend.status().state == state

    with pytest.raises(RuntimeError, match="locked"):
        service.jog_endpoint(0, 1.0)
    with pytest.raises(RuntimeError, match="locked"):
        service.set_preview_origin()
    with pytest.raises(RuntimeError, match="locked"):
        service.set_virtual_do(1, True)


def test_manual_service_accepts_only_simulation_backends():
    class LiveLikeBackend:
        mode = "live"

    with pytest.raises(TypeError, match="offline simulation"):
        SimulationManualService(LiveLikeBackend())  # type: ignore[arg-type]
