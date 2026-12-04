"""DO-first sequence integration using real runner, worker, and service offline."""

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.psoc_direct import (
    DO_GROUP_MASKED_WRITE_CAPABILITY, DirectPsocService, DirectPsocSnapshot,
    DO_RELAY_SYNC_READY,
)
from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker


class _Client:
    connected = True
    connection_generation = 1

    def __init__(self):
        self.writes = []

    def write_multiple_registers(self, offset, values):
        self.writes.append((offset, tuple(values)))

    def write_single_coil(self, *args):
        raise AssertionError("group must not fall back to individual coils")


def test_do_on_delay_off_runs_through_real_service_for_nested_and_sequence_loops():
    clock = [10.0]
    client = _Client()
    service = DirectPsocService(client, clock=lambda: clock[0])
    service._armed = True
    service._armed_since_s = clock[0]
    service._last_heartbeat_s = clock[0]
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    worker._armed = True
    actions = []
    statuses = []

    def fresh_snapshot():
        words = [0] * 125
        words[80] = 7
        words[81] = DO_GROUP_MASKED_WRITE_CAPABILITY | DO_RELAY_SYNC_READY
        return DirectPsocSnapshot(tuple(words), (0, 0, 0, 0), clock[0])

    def queue(kind, *args, token):
        actions.append((kind, args, token))
        return True

    runner = DirectPsocSequenceRunner(
        queue_action=queue, snapshot_supplier=fresh_snapshot,
        precondition=lambda **kwargs: None,
        stop_allowed=lambda: True, disarm_allowed=lambda: True,
        session_supplier=lambda: (1, 1), armed_supplier=lambda: True,
        motion_identity_supplier=lambda: service.active_motion_identity,
        status_changed=statuses.append, monotonic=lambda: clock[0],
    )
    document = {
        "schema_version": 1, "document_id": "do_pipeline", "name": "DO first",
        "revision": 1, "execution_mode": "direct_psoc", "simulation_only": False,
        "machine_binding": None, "points": [], "tools": [],
        "do_names": {"1": "Motor 1", "4": "Relay 4"}, "sequence_loop_count": 2,
        "blocks": [{"id": "for", "type": "repeat", "count": 3, "children": [
            {"id": "on", "type": "set_do_group", "channels": [1, 4], "value": True, "timeout_ms": 1000},
            {"id": "delay", "type": "wait_time", "duration_ms": 100},
            {"id": "off", "type": "set_do_group", "channels": [1, 4], "value": False, "timeout_ms": 1000},
        ]}],
    }
    assert runner.start(document, confirmed_exclusive_control=True)
    for _ in range(100):
        # Model the existing independent worker keepalive; this test exercises
        # sequence dispatch, not a live transport or watchdog timing claim.
        service._last_heartbeat_s = clock[0]
        service.snapshot = fresh_snapshot()
        if actions:
            action = actions.pop(0)
            token, ok, message, _kind = worker._handle_action(service, action)
            runner.on_action_finished(token, ok, message)
        runner.tick()
        if not runner.active:
            break
        clock[0] += 0.05
    assert runner.state == "completed", statuses[-1]
    mask = (1 << 0) | (1 << 3)
    assert client.writes == [(120, (mask, mask)), (120, (mask, 0))] * 6
    assert statuses[-1].completed_blocks == 18
