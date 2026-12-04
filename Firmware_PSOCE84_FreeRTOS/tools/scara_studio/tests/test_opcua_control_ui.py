from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from scara_studio import app as app_module
from scara_studio.app import MainWindow
from scara_studio.domain import uses_count_backend
from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner


def _runner(*, backend_mode: str, actions: list, statuses: list):
    session = (object(), 3)
    return DirectPsocSequenceRunner(
        queue_action=lambda kind, *args, token="": actions.append((kind, args, token)) or True,
        snapshot_supplier=lambda: None,
        precondition=lambda **_kwargs: None,
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: session,
        motion_identity_supplier=lambda: None,
        armed_supplier=lambda: True,
        status_changed=statuses.append,
        backend_mode=backend_mode,
        monotonic=lambda: 10.0,
    )


def _count_document(*, explicit_profile: bool) -> dict:
    document = {
        "schema_version": 1,
        "document_id": "opcua_count_test",
        "name": "OPC UA count test",
        "revision": 1,
        "execution_mode": "codesys",
        "simulation_only": False,
        "machine_binding": {
            "machine_id": "unit100",
            "calibration_fingerprint": "00000000",
            "tool_fingerprint": "00000000",
            "verified_at": "2026-10-12T00:00:00Z",
        },
        "points": [{
            "id": "target",
            "name": "Raw target",
            "encoder_counts": [123456, -234567, 345678],
            "provenance": {"source": "manual", "calibration_fingerprint": None},
        }],
        "tools": [],
        "blocks": [{
            "id": "move",
            "type": "move_xy_counts",
            "point_id": "target",
            "speed_rpm": 120,
            "acceleration": 10,
            "timeout_ms": 1500,
        }],
    }
    if explicit_profile:
        document["codesys_execution"] = "encoder_counts"
    return document


def _set_legacy_cartesian_document(window: MainWindow) -> None:
    example = Path(__file__).resolve().parents[3] / "docs" / "scara_visual_programming" / "examples" / "pick_place.simulation.json"
    document = json.loads(example.read_text(encoding="utf-8"))
    document["execution_mode"] = "codesys"
    document.pop("codesys_execution", None)
    window._set_program_kind("sequence")
    window.editor.set_document(document)
    window._document_changed()


def test_codesys_runner_requires_explicit_count_profile_and_passes_raw_counts():
    actions = []
    statuses = []
    runner = _runner(backend_mode="codesys", actions=actions, statuses=statuses)

    assert not runner.start(
        _count_document(explicit_profile=False), confirmed_exclusive_control=True
    )
    assert actions == []
    assert "codesys_execution='encoder_counts'" in statuses[-1].message

    assert runner.start(
        _count_document(explicit_profile=True), confirmed_exclusive_control=True
    )
    assert actions[0][0] == "move_counts"
    assert actions[0][1] == (0x03, (123456, -234567, 345678), 120, 10, 1500)
    assert actions[0][2].startswith("codesys-count-sequence:")
    assert statuses[-1].mode == "codesys"


def test_home_and_jog_wait_for_hold_but_read_config_and_enable_remain_available(qtbot, monkeypatch):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._worker = SimpleNamespace(isRunning=lambda: True)
    panel._connected = True
    panel._armed = True
    monkeypatch.setattr(panel, "_snapshot_controls_fresh", lambda: True)
    monkeypatch.setattr(panel, "_axis_manual_data_fresh", lambda _axis: True)
    monkeypatch.setattr(panel, "_axis_enable_command_confirmed", lambda _axis: True)
    panel._on_teach_hold_required_changed(True)
    assert panel.read_home_config_button.isEnabled()
    assert panel.enable_button.isEnabled()
    assert panel.home_offset_button.isEnabled()
    assert panel.home_offset_all_button.isEnabled()
    assert not panel.jog_plus_button.isEnabled()
    assert "Teach HOLD" in panel.home_offset_button.toolTip()

    panel._on_teach_hold_required_changed(False)
    assert panel.home_offset_button.isEnabled()
    assert panel.home_offset_all_button.isEnabled()
    assert panel.jog_plus_button.isEnabled()
    assert panel.home_offset_button.toolTip() == ""
    panel._worker = None


class _HomeHoldWorker:
    def __init__(self, session=7):
        self._client_session = session
        self.actions = []

    def queue_action(self, kind, *args, token=""):
        self.actions.append((kind, args, token))
        return True

    def isRunning(self):
        return True


def _home_hold_panel(qtbot, monkeypatch, backend_mode="direct_psoc"):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    worker = _HomeHoldWorker()
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    panel._teach_hold_required = True
    panel._backend_mode = backend_mode
    panel._last_snapshot = SimpleNamespace(words=[0] * 125)
    monkeypatch.setattr(panel, "_require_armed", lambda: True)
    monkeypatch.setattr(panel, "_snapshot_controls_fresh", lambda: True)
    monkeypatch.setattr(panel, "_axis_manual_data_fresh", lambda _axis: True)
    monkeypatch.setattr(panel, "_home_offset_safety_reason", lambda *_a, **_k: None)
    monkeypatch.setattr(panel, "_home_offset_all_safety_reason", lambda *_a, **_k: None)
    monkeypatch.setattr(panel, "_home_config_state_for_axis", lambda _axis: None)
    monkeypatch.setattr(panel, "_confirm", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(panel, "_render_snapshot", lambda *_args, **_kwargs: None)
    return panel, worker


@pytest.mark.parametrize("backend_mode", ["direct_psoc"])
def test_home_automatically_requests_all_axis_hold_before_home_config(qtbot, monkeypatch, backend_mode):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, backend_mode)

    panel._home_offset()

    assert len(worker.actions) == 1
    kind, args, token = worker.actions[0]
    assert kind == "teach_drive_state"
    assert args == (True, 0x0007)
    assert token.startswith("home-auto-hold:")
    assert panel._home_offset_flow["stage"] == "waiting_hold"
    assert panel._home_offset_flow["session"] == 7

    panel._on_action_finished(token, True, "Enable command accepted; awaiting correlated DONE")
    assert len(worker.actions) == 1  # ACK alone must not start config or motion.

    panel._on_drive_enable_state(0x0007, 0x0007)
    panel._on_teach_hold_required_changed(False)
    panel._on_drive_state(True, False, "done")

    assert len(worker.actions) == 2
    assert worker.actions[1][0] == "submit"
    assert worker.actions[1][1][0] == "read_home_config"
    assert panel._home_offset_flow["stage"] == "reading_config"


@pytest.mark.parametrize("backend_mode", ["direct_psoc"])
def test_home_auto_hold_delayed_ack_waits_for_ack_after_terminal_feedback(qtbot, monkeypatch, backend_mode):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, backend_mode)
    panel._home_offset()
    token = worker.actions[0][2]

    panel._on_drive_enable_state(0x0007, 0x0007)
    panel._on_teach_hold_required_changed(False)
    panel._on_drive_state(True, False, "done")
    assert len(worker.actions) == 1

    panel._on_action_finished(token, True, "Enable command accepted; awaiting correlated DONE")
    assert len(worker.actions) == 2
    assert worker.actions[1][1][0] == "read_home_config"


def test_home_auto_hold_failure_cancels_without_reading_config(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()
    token = worker.actions[0][2]

    panel._on_action_finished(token, False, "PLC rejected HOLD")

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["teach_drive_state"]


def test_home_auto_hold_disconnect_cancels_without_reading_config(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()

    panel._set_connected_ui(False)

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["teach_drive_state"]


def test_home_auto_hold_timeout_cancels_without_retry_or_config(qtbot, monkeypatch):
    import scara_studio.ui.psoc_direct_panel as panel_module

    monkeypatch.setattr(panel_module, "HOME_OFFSET_TEACH_HOLD_TIMEOUT_S", 0.01)
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()

    qtbot.wait(100)

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["teach_drive_state"]


def test_home_auto_hold_is_not_duplicated_by_repeated_home_click(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()
    panel._home_offset()

    assert [action[0] for action in worker.actions] == ["teach_drive_state"]


def test_home_auto_hold_session_change_cancels_pending_flow(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()
    worker._client_session = 8

    panel._check_home_auto_hold_safety()

    assert panel._home_offset_flow is None
    assert [action[0] for action in worker.actions] == ["teach_drive_state"]


def test_programmatic_home_starts_hold_instead_of_reading_config_when_required(qtbot, monkeypatch):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()

    assert [action[0] for action in worker.actions] == ["teach_drive_state"]
    assert panel._home_offset_flow is not None


@pytest.mark.parametrize("backend_mode", ["direct_psoc"])
def test_all_axis_home_resumes_its_config_flow_only_after_hold(qtbot, monkeypatch, backend_mode):
    panel, worker = _home_hold_panel(qtbot, monkeypatch, backend_mode)
    panel._home_offset_all()
    token = worker.actions[0][2]
    assert worker.actions[0][:2] == ("teach_drive_state", (True, 7))
    panel._on_action_finished(token, True, "accepted")
    panel._on_drive_enable_state(7, 7)
    panel._on_teach_hold_required_changed(False)
    assert len(worker.actions) == 1
    panel._on_drive_state(True, False, "done")
    assert worker.actions[1][1][0] == "read_home_config"
    assert panel._home_offset_flow["is_all"]


@pytest.mark.parametrize("cancel", ["stop_requested", "disarm_requested", "input_changed"])
def test_canceled_auto_hold_never_resumes_on_late_success(qtbot, monkeypatch, cancel):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()
    token = worker.actions[0][2]
    panel._cancel_home_offset_flow(cancel, clear_pending=True)
    panel._on_action_finished(token, True, "late accepted")
    panel._on_drive_enable_state(7, 7)
    panel._on_teach_hold_required_changed(False)
    panel._on_drive_state(True, False, "done")
    assert panel._home_offset_flow is None
    assert len(worker.actions) == 1


def test_auto_hold_wait_cancels_on_stale_feedback(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._home_offset()
    monkeypatch.setattr(panel, "_axis_manual_data_fresh", lambda axis: axis != 1)
    panel._check_home_auto_hold_safety()
    assert panel._home_offset_flow is None
    assert len(worker.actions) == 1


def test_confirmed_hold_does_not_send_redundant_enable(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._teach_hold_required = False
    panel._enable_state_received = True
    panel._enable_known_mask = panel._enabled_axis_mask = 7
    panel._home_offset()
    assert [action[0] for action in worker.actions] == ["submit"]
    assert worker.actions[0][1][0] == "read_home_config"


def test_single_axis_home_with_only_selected_axis_enabled_still_holds_all(qtbot, monkeypatch):
    panel, worker = _home_hold_panel(qtbot, monkeypatch)
    panel._teach_hold_required = False
    panel._enable_state_received = True
    panel._enable_known_mask = panel._enabled_axis_mask = 1
    panel._home_offset()
    token = worker.actions[0][2]
    assert worker.actions[0][:2] == ("teach_drive_state", (True, 7))
    panel._on_action_finished(token, True, "accepted")
    panel._on_drive_enable_state(1, 1)
    panel._on_drive_state(True, False, "done")
    assert len(worker.actions) == 1
    panel._on_drive_enable_state(7, 7)
    panel._check_home_auto_hold_safety()
    assert worker.actions[1][1][0] == "read_home_config"


def test_panel_backend_injection_requires_endpoint_and_cannot_switch_while_connecting(qtbot):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    client_factory = lambda: object()
    service_factory = lambda client: ("service", client)

    panel.configure_backend(
        "codesys",
        client_factory=client_factory,
        service_factory=service_factory,
        endpoint="opc.tcp://127.0.0.1:4840",
    )
    assert panel.backend_mode == "codesys"
    assert panel.backend_endpoint == "opc.tcp://127.0.0.1:4840"
    assert panel._client_factory is client_factory
    assert panel._service_factory is service_factory
    assert "CODESYS OPC UA" in panel.connect_button.text()
    assert "1,000 ms" in panel._t("arm_confirmation")
    assert "Modbus" not in panel._t("arm_confirmation")
    assert "opc.tcp://127.0.0.1:4840" in panel.connection_label.text()
    home_prompt = panel._t("home_confirm_all").format(
        target1=-100, target2=200, target3=300,
        speed=10, acceleration=5,
    )
    assert all(value in home_prompt for value in ("-100", "200", "300"))
    assert "no installation-calibration fingerprint" in home_prompt

    panel._connection_starting = True
    try:
        try:
            panel.configure_backend("direct_psoc")
        except RuntimeError:
            pass
        else:
            raise AssertionError("backend switch was allowed while connecting")
    finally:
        panel._connection_starting = False


def test_worker_wait_is_preempted_by_queued_codesys_stop(qtbot):
    from scara_studio.opcua_control import OpcUaControlInterruptedError
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    waiting = threading.Event()
    stop_sent = threading.Event()

    class FakeClient:
        connected = False
        connection_generation = 7
        endpoint = "opc.tcp://127.0.0.1:4840"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

    class FakeService:
        enabled = False
        busy = False
        command_status = "idle"
        enabled_mask = 0
        enable_known_mask = 0
        referenced_axis_mask = 0
        teach_hold_required = False

        def set_interrupt_check(self, callback):
            self.interrupt_check = callback

        def set_damaged_do_channels(self, _channels):
            pass

        def arm(self):
            self.enabled = True

        def move_counts(self, *_args):
            self.busy = True
            waiting.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if self.interrupt_check():
                    raise OpcUaControlInterruptedError("interrupted for priority STOP")
                time.sleep(0.002)
            raise AssertionError("queued STOP did not interrupt the CODESYS service wait")

        def submit(self, command, *_args, **_kwargs):
            if command == "stop":
                self.busy = False
                self.enabled = False
                stop_sent.set()

        def poll(self):
            return SimpleNamespace(map_supported=False)

    client = FakeClient()
    service = FakeService()
    worker = _DirectPsocWorker(lambda: client, lambda _client: service)
    worker.start()
    assert qtbot.waitUntil(lambda: worker.isRunning(), timeout=1000) is None
    assert worker.queue_action("arm", token="arm-state")
    assert qtbot.waitUntil(lambda: service.enabled, timeout=1000) is None
    assert worker.queue_action("move_counts", 0x01, (100, 0, 0), 20, 10, 1000, token="move")
    assert qtbot.waitUntil(waiting.is_set, timeout=1000) is None
    assert worker.queue_action("stop", token="priority-stop")
    assert qtbot.waitUntil(stop_sent.is_set, timeout=1500) is None
    assert service.busy is False
    worker.request_disconnect()
    assert worker.wait(2000)
    assert not client.connected


def test_disconnect_interrupts_codesys_wait_and_cleans_up_without_replay(qtbot):
    from scara_studio.opcua_control import OpcUaControlInterruptedError
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    waiting = threading.Event()
    interrupted = threading.Event()

    class FakeClient:
        connected = False
        connection_generation = 8
        endpoint = "opc.tcp://127.0.0.1:4840"

        def connect(self):
            self.connected = True

        def close(self):
            self.connected = False

    class FakeService:
        enabled = False
        busy = False
        command_status = "idle"
        enabled_mask = 0
        enable_known_mask = 0
        referenced_axis_mask = 0
        teach_hold_required = False

        def __init__(self, client):
            self.client = client
            self.interrupt_check = None
            self.move_calls = 0
            self.do_writes = 0
            self.close_calls = 0

        def set_interrupt_check(self, callback):
            self.interrupt_check = callback

        def set_damaged_do_channels(self, _channels):
            pass

        def arm(self):
            self.enabled = True

        def move_counts(self, *_args):
            self.move_calls += 1
            self.busy = True
            waiting.set()
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if self.interrupt_check():
                    interrupted.set()
                    raise OpcUaControlInterruptedError("interrupted for disconnect")
                time.sleep(0.002)
            raise AssertionError("disconnect did not interrupt the CODESYS service wait")

        def write_do(self, *_args):
            self.do_writes += 1

        def poll(self):
            return SimpleNamespace(map_supported=False)

        def close(self):
            self.close_calls += 1
            self.client.close()

    client = FakeClient()
    service = FakeService(client)
    worker = _DirectPsocWorker(lambda: client, lambda _client: service)
    worker.start()
    assert qtbot.waitUntil(lambda: worker.isRunning(), timeout=1000) is None
    assert worker.queue_action("arm", token="arm-before-disconnect")
    assert qtbot.waitUntil(lambda: service.enabled, timeout=1000) is None
    assert worker.queue_action(
        "move_counts", 0x01, (100, 0, 0), 20, 10, 1000, token="disconnect-move"
    )
    assert qtbot.waitUntil(waiting.is_set, timeout=1000) is None
    assert worker.queue_action("write_do", 0, True, token="must-not-replay")

    worker.request_disconnect()

    assert worker.wait(1500)
    assert interrupted.is_set()
    assert service.move_calls == 1
    assert service.do_writes == 0
    assert service.close_calls == 1
    assert service.interrupt_check is None
    assert not client.connected


def test_codesys_connect_uses_control_panel_even_for_legacy_cartesian_draft(
    qtbot, tmp_path, monkeypatch
):
    window = MainWindow(settings_path=tmp_path / "opcua-control-preferences.json")
    qtbot.addWidget(window)
    codesys_index = window.editor.mode_combo.findData("codesys")
    assert codesys_index >= 0
    window.editor.mode_combo.setCurrentIndex(codesys_index)
    _set_legacy_cartesian_document(window)
    assert not uses_count_backend(window.document)
    assert window.direct_psoc_panel.backend_mode == "codesys"
    assert window.direct_psoc_panel.backend_endpoint == window.opcua_endpoint_edit.text()
    assert "CODESYS OPC UA control" in window.direct_psoc_panel.connection_label.text()
    assert window.direct_psoc_panel.connect_button.isEnabled()

    endpoint = "opc.tcp://127.0.0.1:4840"
    window.opcua_endpoint_edit.setText(endpoint)
    created = object()
    service_marker = object()
    calls = []
    monkeypatch.setattr(
        app_module, "_new_opcua_control_client",
        lambda selected: calls.append(("client", selected)) or created,
    )
    monkeypatch.setattr(
        app_module, "_new_opcua_control_service",
        lambda client: calls.append(("service", client)) or service_marker,
    )
    connected = []
    monkeypatch.setattr(window.direct_psoc_panel, "connect_direct", lambda: connected.append(True))
    monkeypatch.setattr(
        window, "connect_monitor",
        lambda: (_ for _ in ()).throw(AssertionError("read-only monitor fallback used")),
    )

    window._program_connect_control()

    assert window.direct_psoc_panel.backend_mode == "codesys"
    assert window.direct_psoc_panel.backend_endpoint == endpoint
    assert window.direct_psoc_panel._client_factory() is created
    assert window.direct_psoc_panel._service_factory(created) is service_marker
    assert calls == [("client", endpoint), ("service", created)]
    assert connected == [True]
    assert not window._monitor_requested
    assert not window._legacy_telemetry_requested
    window.close()


def test_codesys_disarmed_owned_stop_and_late_session_result(qtbot):
    from scara_studio.ui.psoc_direct_panel import DirectPsocPanel

    class Client:
        connected = True

    class Service:
        def __init__(self):
            self.client = Client()
            self.owns_control_session = True
            self.owned_control_session_id = 7

    class Worker:
        _client_session = 7
        _armed = False

        def __init__(self, service):
            self._service = service

        def isRunning(self):
            return True

    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.configure_backend(
        "codesys",
        client_factory=lambda: object(),
        service_factory=lambda _client: object(),
        endpoint="opc.tcp://127.0.0.1:4840",
    )
    service = Service()
    worker = Worker(service)
    panel._worker = worker
    panel._connected = True
    panel._armed = False
    panel._on_drive_state(False, False, "idle")

    assert "PLC owner lease active" in panel.arm_status_label.text()
    assert not panel.jog_plus_button.isEnabled()
    assert not panel.write_ao_button.isEnabled()

    assert panel._direct_sequence_session() == ((id(worker), 7), 7)
    assert panel._direct_sequence_stop_allowed()
    service.owns_control_session = False
    assert panel._direct_sequence_session() is None
    assert not panel._direct_sequence_stop_allowed()
    service.owns_control_session = True

    actions = []
    statuses = []
    armed = [True]
    runner = DirectPsocSequenceRunner(
        queue_action=lambda kind, *args, token="": actions.append((kind, args, token)) or True,
        snapshot_supplier=lambda: None,
        precondition=lambda **_kwargs: None,
        stop_allowed=panel._direct_sequence_stop_allowed,
        disarm_allowed=panel._direct_sequence_disarm_allowed,
        session_supplier=panel._direct_sequence_session,
        connection_session_supplier=panel._direct_sequence_transport_session,
        motion_identity_supplier=lambda: None,
        armed_supplier=lambda: armed[0],
        status_changed=statuses.append,
        backend_mode="codesys",
        monotonic=lambda: 10.0,
    )
    assert runner.start(
        _count_document(explicit_profile=True), confirmed_exclusive_control=True
    )
    old_action_token = actions[0][2]

    armed[0] = False
    assert runner.request_stop()
    stop_actions = [action for action in actions if action[0] == "stop"]
    assert len(stop_actions) == 1
    stop_token = stop_actions[0][2]
    assert not runner.on_action_finished(old_action_token, True, "late motion result")
    assert runner.state == "stopping"
    assert runner.on_action_finished(stop_token, True, "STOP accepted")
    disarm_actions = [action for action in actions if action[0] == "disarm"]
    assert len(disarm_actions) == 1
    disarm_token = disarm_actions[0][2]
    assert runner.state == "stopping"
    service.owns_control_session = False
    assert runner.on_action_finished(disarm_token, True, "OPC UA owner released")
    assert runner.state == "stopped"
    assert "CODESYS control owner was released" in statuses[-1].message
    assert "Direct" not in statuses[-1].message

    # A STOP response arriving after the PLC owner identity is gone stays unknown.
    armed[0] = True
    service.owns_control_session = True
    assert runner.start(
        _count_document(explicit_profile=True), confirmed_exclusive_control=True
    )
    assert runner.request_stop()
    late_stop_token = [action for action in actions if action[0] == "stop"][-1][2]
    service.owns_control_session = False
    assert runner.on_action_finished(late_stop_token, True, "old owner response")
    assert runner.state == "unresolved"
    assert "session changed" in statuses[-1].message

    panel._worker = None
    panel._connected = False
    panel.shutdown()


def test_direct_disarmed_sequence_still_cannot_queue_stop():
    actions = []
    statuses = []
    session = (object(), 3)
    runner = DirectPsocSequenceRunner(
        queue_action=lambda kind, *args, token="": actions.append((kind, args, token)) or True,
        snapshot_supplier=lambda: None,
        precondition=lambda **_kwargs: None,
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: session,
        motion_identity_supplier=lambda: None,
        armed_supplier=lambda: False,
        status_changed=statuses.append,
        backend_mode="direct_psoc",
        monotonic=lambda: 10.0,
    )
    runner._state = "running"
    runner._session = session

    assert runner.request_stop()
    assert actions == []
    assert runner.state == "unresolved"
    assert "not armed" in statuses[-1].message


def test_legacy_cartesian_codesys_run_explains_count_recipe_requirement(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "opcua-run-preferences.json")
    qtbot.addWidget(window)
    codesys_index = window.editor.mode_combo.findData("codesys")
    assert codesys_index >= 0
    window.editor.mode_combo.setCurrentIndex(codesys_index)
    _set_legacy_cartesian_document(window)
    assert not uses_count_backend(window.document)
    messages = []
    monkeypatch.setattr(
        window, "_show_sequence_start_blocker",
        lambda mode, message: messages.append((mode, message)),
    )

    window.execute_sequence()

    assert len(messages) == 1
    assert "count" in messages[0][1].lower()
    assert "cartesian" in messages[0][1].lower()
    assert "migrat" in messages[0][1].lower() or "create" in messages[0][1].lower()
    window.close()
