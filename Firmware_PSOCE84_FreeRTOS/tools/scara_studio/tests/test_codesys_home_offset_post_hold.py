from types import SimpleNamespace
import threading

import pytest

from test_opcua_control_ui import _home_hold_panel


def _motion_identity(sequence, command_code, axis_mask, generation=31):
    return SimpleNamespace(
        sequence=sequence,
        command_code=command_code,
        axis_mask=axis_mask,
        session_generation=generation,
    )


def _dispatch_single_axis_home(panel, worker, monkeypatch, axis=1):
    service_session = (id(worker), worker._client_session)
    previous_identity = _motion_identity(40, 10, 1 << axis)
    panel._on_drive_state(True, False, "done", previous_identity, service_session)
    flow = panel._new_home_offset_flow(
        axis, 12345, 30, 20, config_sequence=12, config_session=31,
        stage="confirming",
    )
    panel._home_offset_flow = flow
    monkeypatch.setattr(panel, "_home_offset_context_current", lambda *_a, **_k: True)
    panel._confirm_and_dispatch_home_offset(flow)
    assert len(worker.actions) == 1
    return flow, worker.actions[0][2], service_session, previous_identity


def _dispatch_all_axis_home(panel, worker, monkeypatch):
    service_session = (id(worker), worker._client_session)
    previous_identity = _motion_identity(50, 10, 0x0007)
    panel._on_drive_state(True, False, "done", previous_identity, service_session)
    flow = panel._new_home_offset_flow(
        0, 100, 30, 20, stage="confirming",
    )
    flow.update({
        "is_all": True,
        "axes": (0, 1, 2),
        "selected_axis": 0,
        "targets": (100, 200, 300),
        "speed_inputs": (30, 30, 30),
        "config_states": {},
        "current_config_axis": None,
    })
    panel._home_offset_flow = flow
    monkeypatch.setattr(panel, "_home_offset_all_context_current", lambda *_a, **_k: True)
    panel._confirm_and_dispatch_home_offset_all(flow)
    assert len(worker.actions) == 1
    return flow, worker.actions[0][2], service_session, previous_identity


def test_codesys_home_ack_waits_for_exact_fresh_terminal_then_selected_axis_hold(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, service_session, previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )

    assert flow is panel._home_offset_flow
    assert flow["stage"] == "waiting_home_ack"
    panel._on_action_finished(home_token, True, "Home + Offset command accepted; waiting for matching DONE")
    assert flow["stage"] == "waiting_home_done"
    assert len(worker.actions) == 1  # ACK is not terminal DONE.

    # A repeated old identity, a different command, or a different mask cannot
    # trigger an OP_ENABLE after the home request.
    panel._on_drive_state(True, False, "done", previous_identity, service_session)
    panel._on_drive_state(True, False, "done", _motion_identity(41, 2, 0x0002), service_session)
    assert len(worker.actions) == 1

    home_identity = _motion_identity(41, 10, 0x0002)
    panel._on_drive_state(True, False, "done", home_identity, service_session)
    assert len(worker.actions) == 2
    assert worker.actions[1][:2] == ("teach_drive_state", (True, 0x0002))
    assert flow["stage"] == "waiting_hold"
    hold_token = worker.actions[1][2]

    panel._on_action_finished(hold_token, True, "Enable command accepted; awaiting correlated DONE")
    assert panel._home_offset_flow is flow
    assert len(worker.actions) == 2  # HOLD ACK is not OP_ENABLE DONE.

    enable_identity = _motion_identity(42, 2, 0x0002)
    panel._on_drive_state(True, False, "done", enable_identity, service_session)
    panel._on_drive_enable_state(0x0002, 0x0002)
    panel._on_teach_hold_required_changed(True)  # Partial mask must not enable other axes.
    panel._check_home_auto_hold_safety()
    assert panel._home_offset_flow is None
    assert worker.actions[1][:2] == ("teach_drive_state", (True, 0x0002))


def test_codesys_home_failure_cancels_without_post_home_enable(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    _flow, home_token, _service_session, _previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )

    panel._on_action_finished(home_token, False, "PLC rejected Home + Offset")

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["submit"]


def test_codesys_home_terminal_callback_before_ack_still_waits_then_queues_hold(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, service_session, _previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )

    # A fast command can be terminal before the worker delivers its action ACK.
    panel._on_drive_state(
        True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
    )
    assert len(worker.actions) == 1
    assert flow["stage"] == "waiting_home_ack"

    panel._on_action_finished(home_token, True, "accepted")

    assert len(worker.actions) == 2
    assert worker.actions[1][:2] == ("teach_drive_state", (True, 0x0002))
    assert flow["stage"] == "waiting_hold"


def test_sync_worker_publishes_terminal_identity_when_state_tuple_is_unchanged(qtbot):
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    class FakeClient:
        connected = False
        connection_generation = 77
        endpoint = "opc.tcp://127.0.0.1:4840"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

    class FakeService:
        def __init__(self, client):
            self.client = client
            self.enabled = False
            self.busy = False
            self.command_status = "done"
            self.enabled_mask = 0
            self.enable_known_mask = 0
            self.referenced_axis_mask = 0
            self.teach_hold_required = False
            self.active_motion_identity = None

        def set_interrupt_check(self, _callback):
            pass

        def set_damaged_do_channels(self, _channels):
            pass

        def arm(self):
            self.enabled = True

        def submit(self, command, axis, _target, _speed, _acceleration, _timeout):
            assert command == "home_offset"
            self.active_motion_identity = _motion_identity(71, 10, 1 << axis, 77)
            # Model an immediate correlated terminal result. The drive tuple
            # remains (enabled, not busy, done), exactly as after ARM.
            return 71

        def home_config_for_axis(self, _axis):
            return None

        def poll(self):
            return SimpleNamespace(map_supported=False)

        def close(self):
            self.client.close()

    client = FakeClient()
    service = FakeService(client)
    worker = _DirectPsocWorker(lambda: client, lambda _client: service)
    drive_states = []
    action_results = []
    worker.drive_state_changed.connect(lambda *state: drive_states.append(state))
    worker.action_finished.connect(lambda *result: action_results.append(result))
    worker.start()
    assert qtbot.waitUntil(lambda: worker.isRunning(), timeout=1000) is None
    try:
        assert worker.queue_action("arm", token="arm")
        assert qtbot.waitUntil(lambda: any(result[0] == "arm" for result in action_results), timeout=1000) is None
        assert worker.queue_action(
            "submit", "home_offset", 1, 123, 30, 20, 1000, token="home",
        )
        assert qtbot.waitUntil(lambda: any(result[0] == "home" for result in action_results), timeout=1000) is None
        assert qtbot.waitUntil(
            lambda: any(
                state[-2] is not None and getattr(state[-2], "sequence", None) == 71
                for state in drive_states
            ),
            timeout=1000,
        ) is None
        terminal_state = next(
            state for state in drive_states
            if state[-2] is not None and getattr(state[-2], "sequence", None) == 71
        )
        assert terminal_state[:3] == (True, False, "done")
    finally:
        worker.request_disconnect()
        assert worker.wait(2000)


@pytest.mark.parametrize("terminal_on_submit", [True, False])
def test_repeated_teach_hold_publishes_new_confirmation_with_unchanged_masks(
    qtbot, monkeypatch, terminal_on_submit,
):
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    class Client:
        connected = False
        connection_generation = 77
        endpoint = "opc.tcp://127.0.0.1:4840"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

    class Service:
        enabled = False
        busy = False
        command_status = "done"
        enabled_mask = 7
        enable_known_mask = 7
        referenced_axis_mask = 7
        teach_hold_required = False
        active_motion_identity = None
        _pending = None

        def set_interrupt_check(self, callback):
            pass

        def set_damaged_do_channels(self, channels):
            pass

        def arm(self):
            self.enabled = True

        def submit(self, command, *, axis_mask):
            assert (command, axis_mask) == ("enable", 7)
            if not terminal_on_submit:
                self.busy = True
                self.command_status = "executing"
                self._pending = SimpleNamespace(session_id=11, request_id=12)

        def poll(self):
            if self._pending is not None:
                self.busy = False
                self.command_status = "done"
                self._pending = None
            return SimpleNamespace(map_supported=False)

        def close(self):
            client.close()

    client = Client()
    service = Service()
    worker = _DirectPsocWorker(lambda: client, lambda _: service)
    panel, _ = _home_hold_panel(qtbot, monkeypatch, "codesys")
    panel._worker = worker
    worker.drive_enable_state_changed.connect(panel._on_drive_enable_state)
    worker.drive_state_changed.connect(panel._on_drive_state)
    worker.action_finished.connect(panel._on_action_finished)
    confirmations = []
    actions = []
    worker.drive_enable_state_changed.connect(lambda *args: confirmations.append(args))
    worker.action_finished.connect(lambda *args: actions.append(args))
    worker.start()
    try:
        qtbot.waitUntil(lambda: bool(confirmations), timeout=1500)
        worker.queue_action("arm", token="arm")
        qtbot.waitUntil(lambda: any(a[0] == "arm" for a in actions), timeout=1500)
        previous_count = len(confirmations)
        panel._teach_hold_required = False
        panel._pending_teach_drive_state = (
            "hold", True, 7, False, panel._enable_state_generation
        )
        panel._active_action_token = "hold"
        panel._action_waiting = True
        worker.queue_action("teach_drive_state", True, 7, token="hold")
        qtbot.waitUntil(lambda: len(confirmations) > previous_count, timeout=1500)
        qtbot.waitUntil(lambda: panel._pending_teach_drive_state is None, timeout=1500)
        assert not panel._action_waiting
        assert confirmations[-1] == confirmations[-2]
        assert not service.busy
    finally:
        worker.request_disconnect()
        assert worker.wait(2000)


def test_codesys_home_all_reenables_all_only_after_both_correlated_completions(
    qtbot, monkeypatch,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, service_session, _previous_identity = _dispatch_all_axis_home(
        panel, worker, monkeypatch,
    )
    panel._on_drive_enable_state(0x0007, 0x0007)

    panel._on_action_finished(home_token, True, "accepted")
    assert len(worker.actions) == 1
    panel._on_drive_state(
        True, False, "done", _motion_identity(51, 10, 0x0007), service_session,
    )
    assert worker.actions[1][:2] == ("teach_drive_state", (True, 0x0007))
    hold_token = worker.actions[1][2]
    panel._on_drive_enable_state(0, 0)  # Correlated OP11 revokes the old cache.
    panel._on_action_finished(hold_token, True, "accepted")
    assert panel._home_offset_flow is flow
    panel._on_drive_state(
        True, False, "done", _motion_identity(52, 2, 0x0007), service_session,
    )
    panel._on_drive_enable_state(0x0007, 0x0007)
    panel._on_teach_hold_required_changed(False)

    assert panel._home_offset_flow is None
    assert len(worker.actions) == 2


def test_codesys_canceled_home_never_queues_late_post_home_hold(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, service_session, _previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )
    panel._on_action_finished(home_token, True, "accepted")
    panel._cancel_home_offset_flow("stop_requested", clear_pending=True)

    panel._on_drive_state(
        True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
    )

    assert panel._home_offset_flow is None
    assert len(worker.actions) == 1
    assert flow["stage"] == "waiting_home_done"


@pytest.mark.parametrize("cancel_kind", ["stale", "session", "disconnect"])
def test_codesys_home_safety_change_never_queues_post_home_hold(
    qtbot, monkeypatch, cancel_kind,
):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    _flow, home_token, service_session, _previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )
    panel._on_action_finished(home_token, True, "accepted")

    if cancel_kind == "stale":
        monkeypatch.setattr(
            panel, "_home_offset_safety_reason", lambda *_a, **_k: "J2 feedback became stale",
        )
        panel._on_drive_state(
            True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
        )
    elif cancel_kind == "session":
        panel._on_drive_state(
            True, False, "done", _motion_identity(41, 10, 0x0002),
            (id(worker), worker._client_session + 1),
        )
    else:
        panel._set_connected_ui(False)
        panel._on_drive_state(
            True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
        )

    assert panel._home_offset_flow is None
    assert len(worker.actions) == 1


def test_codesys_post_home_hold_timeout_does_not_retry(qtbot, monkeypatch):
    import scara_studio.ui.psoc_direct_panel as panel_module

    monkeypatch.setattr(panel_module, "HOME_OFFSET_TEACH_HOLD_TIMEOUT_S", 0.01)
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "codesys")
    flow, home_token, service_session, _previous_identity = _dispatch_single_axis_home(
        panel, worker, monkeypatch,
    )
    panel._on_action_finished(home_token, True, "accepted")
    panel._on_drive_state(
        True, False, "done", _motion_identity(41, 10, 0x0002), service_session,
    )
    hold_token = worker.actions[1][2]
    panel._on_action_finished(hold_token, True, "accepted")

    qtbot.wait(100)

    assert panel._home_offset_flow is None
    assert len(worker.actions) == 2


def test_direct_home_flow_keeps_existing_dispatch_completion_behavior(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, "direct_psoc")
    flow = panel._new_home_offset_flow(
        1, 12345, 30, 20, config_sequence=12, config_session=31,
        stage="confirming",
    )
    panel._home_offset_flow = flow
    monkeypatch.setattr(panel, "_home_offset_context_current", lambda *_a, **_k: True)

    panel._confirm_and_dispatch_home_offset(flow)

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["submit"]
