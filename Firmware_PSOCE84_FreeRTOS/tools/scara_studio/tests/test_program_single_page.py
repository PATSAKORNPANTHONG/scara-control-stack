from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtWidgets import QMessageBox

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.hardware_status import DEFAULT_DAMAGED_DO_CHANNELS
from scara_studio.simulation import ProgramState


def _direct_document():
    return {
        "schema_version": 1,
        "document_id": "single_page_direct_test",
        "name": "Direct test",
        "revision": 1,
        "simulation_only": True,
        "machine_binding": None,
        "execution_mode": "direct_psoc",
        "points": [],
        "tools": [],
        "blocks": [
            {"id": "set-output", "type": "set_do", "channel": 1, "value": True, "timeout_ms": 1000}
        ],
    }


def _run_window(document, direct_panel):
    return SimpleNamespace(
        _sequence_document_locked=False,
        _damaged_do_channels=DEFAULT_DAMAGED_DO_CHANNELS,
        editor=SimpleNamespace(
            execution_mode="direct_psoc", set_direct_active_node=Mock()
        ),
        document=document,
        _monitor_requested=False,
        _legacy_telemetry_requested=False,
        monitor_worker=None,
        direct_psoc_panel=direct_panel,
        _show_sequence_start_blocker=Mock(),
    )


def test_startup_uses_empty_disconnected_direct_program_without_simulation_navigation(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(50)

    assert window.document["execution_mode"] == "direct_psoc"
    assert window.document["simulation_only"] is True
    assert window.document["name"] == "Minimal Direct PSoC Program"
    assert "100 ms delay only" in window.document["description"]
    assert "no physical actions" in window.document["description"]
    assert window.document["blocks"] == [
        {"id": "wait_initial", "type": "wait_time", "duration_ms": 100}
    ]
    assert window.snapshot.state == ProgramState.EMPTY
    assert window.direct_psoc_panel.is_connected is False
    assert "Simulation" not in [
        window.workspace_tabs.tabText(index)
        for index in range(window.workspace_tabs.count())
    ]
    assert "simulation" not in window._menus
    assert window.simulation_workspace is not None
    assert not window.simulation_workspace.isVisible()
    assert window.workspace_tabs.currentWidget() is window.program_workspace
    assert window.program_connect_button.isVisible()
    assert window.sequence_execute_button.isVisible()
    assert window.program_connect_button.width() > 0
    assert window.sequence_execute_button.width() > 0
    assert "Direct PSoC" in window.program_status.text()
    assert "SIMULATED" not in window.robot_status.text()
    assert window.program_connect_button.isEnabled()
    assert not window.program_arm_button.isEnabled()
    assert not window.execution_status_panel.stop_button.isEnabled()
    window.close()


def test_direct_relay_recovery_controls_are_visible_on_sequence_page_only(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._set_program_kind("sequence")
    window.show()
    qtbot.wait(30)

    assert window.program_relay_recovery_row.isHidden()
    window.direct_psoc_panel.relay_recovery_state_changed.emit(
        True,
        False,
        "LAN RELAY RECOVERY: waiting for fresh LAN relay synchronization.\n"
        "Requested outputs were cleared; physical relay contacts and part presence are unverified.",
    )
    assert window.program_relay_recovery_row.isVisible()
    assert not window.program_relay_recovery_button.isEnabled()
    assert "LAN RELAY RECOVERY:" in window.program_relay_recovery_status.text()
    assert "part presence are unverified" in window.program_relay_recovery_status.text()

    window.direct_psoc_panel.relay_recovery_state_changed.emit(
        True, True, "LAN RELAY RECOVERY: relay and sequence readiness are fresh."
    )
    assert window.program_relay_recovery_button.isEnabled()

    window.program_kind = "sfc"
    window._refresh_direct_sequence_relay_recovery_ui()
    assert window.program_relay_recovery_row.isHidden()
    window.close()


def test_active_sequence_disables_and_guards_profile_binding(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._profile_binding_block_reason = lambda report=None: None
    window._refresh_profile_binding_controls()
    assert window.bind_profile_button.isEnabled()

    window._set_sequence_document_locked(True)
    assert not window.bind_profile_button.isEnabled()
    before = deepcopy(window.document)

    # Calling the slot directly must remain safe even when the disabled button
    # would normally prevent a click.
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.document == before
    assert window.document["machine_binding"] is None
    window._set_sequence_document_locked(False)
    window.timer.stop()
    window.close()


def test_profile_binding_rechecks_sequence_lock_after_confirmation(qtbot, monkeypatch):
    window = MainWindow()
    qtbot.addWidget(window)
    window._profile_binding_block_reason = lambda report=None: None
    window._installation_profile = {
        "machine_id": "test-cell",
        "calibration": {"fingerprint": "cal-1234"},
    }
    window._latest_live_status = SimpleNamespace(
        control=SimpleNamespace(tool_fingerprint=0x1234)
    )
    before = deepcopy(window.document)

    def confirm_then_lock(*_args, **_kwargs):
        window._set_sequence_document_locked(True)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(app_module.QMessageBox, "question", confirm_then_lock)
    window.bind_profile_to_document()

    assert window.document == before
    assert window.editor.document == before
    assert window.document["machine_binding"] is None
    assert not window.bind_profile_button.isEnabled()
    window._set_sequence_document_locked(False)
    # This test status stub exists only to exercise confirmation revalidation;
    # live-freshness polling requires a full typed LiveStatus object.
    window._latest_live_status = None
    window.timer.stop()
    window.close()


def test_teach_capture_and_insert_are_blocked_during_active_sequence(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window._set_sequence_document_locked(True)
    before = deepcopy(window.document)
    startup_log = window.log.toPlainText()
    point_drops = []
    window.editor.tree.pointDropped.connect(lambda *args: point_drops.append(args))

    assert not window.capture_teach_button.isEnabled()
    assert not window.insert_teach_move_button.isEnabled()
    window._capture_live_pose()
    assert window._last_captured_teach_point_id is None
    assert window.document == before
    assert window.editor.document == before
    assert window.log.toPlainText() == startup_log

    window._last_captured_teach_point_id = "captured-before-lock"
    window._insert_captured_teach_point_as_move()

    assert point_drops == []
    assert window._last_captured_teach_point_id == "captured-before-lock"
    assert window.document == before
    assert window.editor.document == before
    assert window.log.toPlainText() == startup_log

    # The close gate correctly refuses while a sequence owns the document.
    # This test only models the UI lock, so release that model before teardown
    # to let MainWindow shut down its Qt timers and workers normally.
    window._set_sequence_document_locked(False)
    window.timer.stop()
    window.close()


def test_cancelled_direct_run_sends_no_action_and_keeps_saved_flag(monkeypatch):
    document = _direct_document()
    panel = SimpleNamespace(
        is_connected=True,
        start_sequence=Mock(return_value=True),
        connect_direct=Mock(),
        arm_button=SimpleNamespace(click=Mock()),
    )
    window = _run_window(document, panel)
    monkeypatch.setattr(
        app_module.QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
    )

    MainWindow.execute_sequence(window)

    panel.start_sequence.assert_not_called()
    panel.connect_direct.assert_not_called()
    panel.arm_button.click.assert_not_called()
    assert document["simulation_only"] is True
    window._show_sequence_start_blocker.assert_not_called()


def test_confirmed_direct_run_clears_flag_only_in_validated_run_copy(monkeypatch):
    document = _direct_document()
    panel = SimpleNamespace(
        is_connected=True,
        start_sequence=Mock(return_value=True),
        connect_direct=Mock(),
        arm_button=SimpleNamespace(click=Mock()),
    )
    window = _run_window(document, panel)
    monkeypatch.setattr(
        app_module.QMessageBox,
        "warning",
        lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
    )

    MainWindow.execute_sequence(window)

    panel.start_sequence.assert_called_once()
    queued_document = panel.start_sequence.call_args.args[0]
    assert queued_document["simulation_only"] is False
    assert queued_document["execution_mode"] == "direct_psoc"
    assert document["simulation_only"] is True
    assert panel.start_sequence.call_args.kwargs == {"confirmed_exclusive_control": True}
    panel.connect_direct.assert_not_called()
    panel.arm_button.click.assert_not_called()


def test_program_controls_route_connect_and_physical_actions_by_selected_mode():
    direct_panel = SimpleNamespace(
        backend_mode="direct_psoc",
        is_connected=False,
        connect_direct=Mock(),
        disconnect=Mock(),
        arm_button=SimpleNamespace(click=Mock()),
        disarm_button=SimpleNamespace(click=Mock()),
        reset_fault_button=SimpleNamespace(click=Mock()),
    )
    editor = SimpleNamespace(execution_mode="direct_psoc")
    backend_calls = []

    def configure_backend(mode, **kwargs):
        direct_panel.backend_mode = mode
        backend_calls.append((mode, kwargs))

    direct_panel.configure_backend = configure_backend
    window = SimpleNamespace(
        _sequence_document_locked=False,
        editor=editor,
        direct_psoc_panel=direct_panel,
        language="en",
        opcua_endpoint_edit=SimpleNamespace(text=lambda: "opc.tcp://127.0.0.1:4840"),
        workspace_tabs=SimpleNamespace(indexOf=lambda _widget: 2, setTabText=Mock()),
        _selected_control_backend=lambda: editor.execution_mode,
        _control_panel_matches_document=lambda: direct_panel.backend_mode == editor.execution_mode,
        _monitor_requested=False,
        _legacy_telemetry_requested=False,
        connect_monitor=Mock(),
        disconnect_monitor=Mock(),
        disconnect_legacy_telemetry=Mock(),
        _refresh_program_controls=Mock(),
        _refresh_endpoint_controls=Mock(),
        _program_control_text=lambda _key: "Connect",
    )

    MainWindow._program_connect_control(window)
    MainWindow._program_arm_controls(window)
    MainWindow._program_disarm_controls(window)
    MainWindow._program_reset_fault(window)
    direct_panel.connect_direct.assert_called_once()
    direct_panel.arm_button.click.assert_called_once()
    direct_panel.disarm_button.click.assert_called_once()
    direct_panel.reset_fault_button.click.assert_called_once()
    window.connect_monitor.assert_not_called()
    assert backend_calls == [("direct_psoc", {})]

    editor.execution_mode = "codesys"
    MainWindow._program_connect_control(window)
    MainWindow._program_arm_controls(window)
    MainWindow._program_disarm_controls(window)
    MainWindow._program_reset_fault(window)
    window.connect_monitor.assert_not_called()
    assert direct_panel.arm_button.click.call_count == 2
    assert direct_panel.disarm_button.click.call_count == 2
    assert direct_panel.reset_fault_button.click.call_count == 2
    assert backend_calls[1][0] == "codesys"
    assert backend_calls[1][1]["endpoint"] == "opc.tcp://127.0.0.1:4840"
    assert direct_panel.connect_direct.call_count == 2


def test_program_disconnect_and_stop_reuse_current_transport_controls():
    stop_button = SimpleNamespace(click=Mock())
    direct_panel = SimpleNamespace(
        is_connected=True,
        sequence_active=False,
        disconnect=Mock(),
        stop_button=stop_button,
    )
    window = SimpleNamespace(
        editor=SimpleNamespace(execution_mode="direct_psoc"),
        direct_psoc_panel=direct_panel,
        _monitor_requested=False,
        _legacy_telemetry_requested=False,
        disconnect_monitor=Mock(),
        disconnect_legacy_telemetry=Mock(),
        _refresh_program_controls=Mock(),
        stop_simulation=Mock(),
    )

    MainWindow._program_disconnect_control(window)
    MainWindow.stop_sequence(window)

    direct_panel.disconnect.assert_called_once()
    stop_button.click.assert_called_once()
    window.disconnect_monitor.assert_not_called()
    window.stop_simulation.assert_not_called()


def test_idle_codesys_stop_does_not_fall_back_to_hidden_simulator():
    stop_simulation = Mock()
    show_message = Mock()
    window = SimpleNamespace(
        direct_psoc_panel=SimpleNamespace(sequence_active=False),
        editor=SimpleNamespace(execution_mode="codesys"),
        _codesys_sequence_mode=None,
        stop_simulation=stop_simulation,
        statusBar=Mock(return_value=SimpleNamespace(showMessage=show_message)),
    )

    MainWindow.stop_sequence(window)

    stop_simulation.assert_not_called()
    show_message.assert_called_once()


def test_direct_sequence_status_updates_active_and_completed_editor_marker():
    editor = SimpleNamespace(set_direct_active_node=Mock())
    window = SimpleNamespace(
        editor=editor,
        execution_status_panel=SimpleNamespace(set_status=Mock()),
        _set_sequence_document_locked=Mock(),
        _log_message=Mock(),
        _refresh_program_controls=Mock(),
    )

    MainWindow._direct_sequence_status_received(
        window,
        SimpleNamespace(
            mode="Direct PSoC", state="running", current_block_id="move-xy",
            completed_blocks=0, total_blocks=1, message="Waiting for motion completion",
        ),
    )
    editor.set_direct_active_node.assert_called_once_with("move-xy")

    MainWindow._direct_sequence_status_received(
        window,
        SimpleNamespace(
            mode="Direct PSoC", state="completed", current_block_id=None,
            completed_blocks=1, total_blocks=1, message="Sequence completed",
        ),
    )
    editor.set_direct_active_node.assert_called_with("move-xy", completed=True)
