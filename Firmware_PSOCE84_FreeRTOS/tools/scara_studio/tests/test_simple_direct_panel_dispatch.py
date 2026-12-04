"""Offline verification of the sequence-to-worker command boundary."""

from types import SimpleNamespace

import pytest

from scara_studio.ui.psoc_direct_panel import DirectPsocPanel, _DirectPsocWorker


@pytest.mark.parametrize(
    "kind,args,method",
    [
        ("write_do_group", ((0, 3), True), "write_do_group"),
        ("move_counts", (3, (-100, 200, 0), 10, 10, 2000), "move_counts"),
    ],
)
def test_sequence_worker_dispatch_preserves_exact_arguments(kind, args, method):
    calls = []
    service = SimpleNamespace(**{method: lambda *values: calls.append(values)})
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    worker._armed = True
    token, ok, message, result_kind = worker._handle_action(
        service, (kind, args, "sequence-token")
    )
    assert (token, ok, result_kind) == ("sequence-token", True, kind)
    assert calls == [args]
    if kind == "move_counts":
        assert worker._action_pending
        assert "matching DONE" in message


@pytest.mark.parametrize("kind", ["write_do_group", "move_counts"])
def test_sequence_worker_disarmed_does_not_dispatch(kind):
    calls = []
    service = SimpleNamespace(**{kind: lambda *values: calls.append(values)})
    worker = _DirectPsocWorker(lambda: None, lambda _client: None)
    result = worker._handle_action(service, (kind, (), "sequence-token"))
    assert result[1] is False
    assert "disabled" in result[2]
    assert calls == []


def _pending_panel(*, safe=True):
    return SimpleNamespace(
        _worker=SimpleNamespace(_armed=True), _connected=True,
        is_connected=True, _closing=False, _armed=True,
        _drive_command_status="executing", _busy=True, _action_waiting=True,
        _home_offset_flow=None, _home_speed_flow=None,
        _pending_teach_drive_state=None, _last_snapshot=object(),
        _snapshot_controls_fresh=lambda: safe,
        _snapshot_motion_block_reason=lambda *args, **kwargs: None,
    )


def test_pending_sequence_allows_own_busy_but_preserves_safety():
    panel = _pending_panel()
    assert "busy" in DirectPsocPanel._direct_sequence_precondition(panel)
    assert DirectPsocPanel._direct_sequence_precondition(panel, for_pending=True) is None
    panel._snapshot_controls_fresh = lambda: False
    assert "unavailable" in DirectPsocPanel._direct_sequence_precondition(panel, for_pending=True)
    panel._snapshot_controls_fresh = lambda: True
    panel._snapshot_motion_block_reason = lambda *args, **kwargs: "fault"
    assert "fault" in DirectPsocPanel._direct_sequence_precondition(panel, for_pending=True)
