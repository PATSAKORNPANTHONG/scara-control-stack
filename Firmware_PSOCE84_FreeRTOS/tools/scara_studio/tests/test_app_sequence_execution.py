from __future__ import annotations

import time
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QMessageBox

import scara_studio.app as app_module
from scara_studio.app import MainWindow
from scara_studio.hardware_status import DEFAULT_DAMAGED_DO_CHANNELS
from scara_studio.live_eligibility import MAX_LIVE_STATUS_AGE_MS
from scara_studio.protocol import ControlRequest, Operation, ProgramState


BOOT_ID = 55
SESSION_ID = 77
REQUIRED_CAPABILITIES = 0x0004


def _status(*, boot_id=BOOT_ID, session_id=SESSION_ID, capabilities=REQUIRED_CAPABILITIES,
            lease_remaining_ms=500, error=0, fault=0, prototype=False,
            received_monotonic_s=None, snapshot_age_ms=10):
    control = SimpleNamespace(
        boot_id=boot_id,
        session_id=session_id,
        capabilities=capabilities,
        lease_remaining_ms=lease_remaining_ms,
        command_owner=0,
    )
    runtime = SimpleNamespace(
        boot_id=boot_id,
        session_id=session_id,
        command_owner=0,
        error=error,
        controller_fault_word=fault,
        program_state=int(ProgramState.READY),
    )
    return SimpleNamespace(
        control=control,
        runtime=runtime,
        prototype_read_only=prototype,
        received_monotonic_s=(
            time.monotonic() if received_monotonic_s is None else received_monotonic_s
        ),
        snapshot_age_ms=lambda _now: snapshot_age_ms,
    )


def _request(operation=Operation.RUN, *, boot_id=BOOT_ID, session_id=SESSION_ID, request_id=1):
    return ControlRequest(
        operation=operation,
        request_id=request_id,
        boot_id=boot_id,
        session_id=session_id,
    )


def _gate_owner(request, *, gate_open=True, required=REQUIRED_CAPABILITIES, authorized=True):
    return SimpleNamespace(
        _codesys_authorized_requests={request} if authorized else set(),
        _codesys_authorized_requests_lock=Lock(),
        _codesys_sequence_gate_open=gate_open,
        _codesys_required_capabilities=required,
        _using_opcua_transport=lambda: False,
        _status_is_prototype=lambda status: MainWindow._status_is_prototype(status),
    )


def test_codesys_gate_allows_only_one_exact_fresh_identity_matched_request():
    request = _request()
    owner = _gate_owner(request)

    assert MainWindow._codesys_sequence_write_gate(owner, request, _status())
    assert not MainWindow._codesys_sequence_write_gate(owner, request, _status())


def test_codesys_gate_rejects_opcua_even_with_fresh_authorized_request():
    request = _request()
    owner = _gate_owner(request)
    owner._using_opcua_transport = lambda: True
    assert not MainWindow._codesys_sequence_write_gate(owner, request, _status())
    assert request not in owner._codesys_authorized_requests
    assert owner._codesys_authorized_requests == set()


@pytest.mark.parametrize(
    "status_kwargs,request_kwargs,required,gate_open,authorized",
    [
        ({"received_monotonic_s": time.monotonic() - (MAX_LIVE_STATUS_AGE_MS + 10) / 1000}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"snapshot_age_ms": MAX_LIVE_STATUS_AGE_MS + 1}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"boot_id": BOOT_ID + 1}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"session_id": SESSION_ID + 1}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"capabilities": 0}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"lease_remaining_ms": 0}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"error": 1}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"fault": 1}, {}, REQUIRED_CAPABILITIES, True, True),
        ({"prototype": True}, {}, REQUIRED_CAPABILITIES, True, True),
        ({}, {"boot_id": BOOT_ID + 1}, REQUIRED_CAPABILITIES, True, True),
        ({}, {"session_id": SESSION_ID + 1}, REQUIRED_CAPABILITIES, True, True),
        ({}, {}, REQUIRED_CAPABILITIES, False, True),
        ({}, {}, REQUIRED_CAPABILITIES, True, False),
    ],
)
def test_codesys_gate_fails_closed_and_consumes_authorization(
    status_kwargs, request_kwargs, required, gate_open, authorized
):
    request = _request(**request_kwargs)
    owner = _gate_owner(
        request,
        gate_open=gate_open,
        required=required,
        authorized=authorized,
    )

    assert not MainWindow._codesys_sequence_write_gate(owner, request, _status(**status_kwargs))
    assert not MainWindow._codesys_sequence_write_gate(owner, request, _status())


def test_codesys_gate_allows_hello_only_for_quiescent_unowned_plc():
    request = _request(Operation.HELLO, session_id=99)
    status = _status(session_id=0, lease_remaining_ms=0)
    owner = _gate_owner(request)

    assert MainWindow._codesys_sequence_write_gate(owner, request, status)

    busy = _status(session_id=0, lease_remaining_ms=0)
    busy.runtime.program_state = int(ProgramState.RUNNING)
    request = _request(Operation.HELLO, session_id=100, request_id=2)
    owner = _gate_owner(request)
    assert not MainWindow._codesys_sequence_write_gate(owner, request, busy)


def test_codesys_gate_allows_stop_for_matching_session_after_fault_or_lease_expiry():
    request = _request(Operation.STOP)
    status = _status(lease_remaining_ms=0, error=1, fault=1)
    owner = _gate_owner(request)

    assert MainWindow._codesys_sequence_write_gate(owner, request, status)


def test_codesys_gate_rejects_step_and_settings_requests():
    for operation in (Operation.STEP, Operation.PREPARE_SETTINGS):
        request = _request(operation)
        owner = _gate_owner(request)
        assert not MainWindow._codesys_sequence_write_gate(owner, request, _status())


def test_uncertain_codesys_stop_never_falls_through_to_simulation():
    status_bar = SimpleNamespace(showMessage=Mock())
    mode = SimpleNamespace(
        lifecycle=SimpleNamespace(state=SimpleNamespace(name="FAILED")),
        status=SimpleNamespace(phase=SimpleNamespace(name="FAILED")),
    )
    window = SimpleNamespace(
        direct_psoc_panel=SimpleNamespace(sequence_active=False),
        _codesys_sequence_mode=mode,
        _codesys_sequence_outcome_unknown="PLC write outcome is uncertain",
        _codesys_sequence_request_may_have_reached_plc=True,
        _codesys_sequence_stop_available=Mock(return_value=False),
        _monitor_connected=False,
        _last_monitor_error=None,
        _latest_live_status=None,
        statusBar=lambda: status_bar,
        stop_simulation=Mock(),
    )

    MainWindow.stop_sequence(window)

    window._codesys_sequence_stop_available.assert_called_once_with(mode)
    window.stop_simulation.assert_not_called()
    assert "no PLC or simulation request was sent" in status_bar.showMessage.call_args.args[0]


@pytest.mark.parametrize("mode, label", [("direct_psoc", "Direct PSoC"), ("codesys", "CODESYS OPC UA")])
def test_unresolved_direct_sequence_keeps_document_locked_and_stop_disabled(mode, label):
    status_panel = SimpleNamespace(set_status=Mock())
    window = SimpleNamespace(
        execution_status_panel=status_panel,
        _set_sequence_document_locked=Mock(),
        _log_message=Mock(),
    )
    status = SimpleNamespace(
        mode=mode,
        state="unresolved",
        current_block_id="set-do",
        completed_blocks=0,
        total_blocks=1,
        message="STOP/disarm outcome is unknown",
    )

    MainWindow._direct_sequence_status_received(window, status)

    status_panel.set_status.assert_called_once()
    rendered = status_panel.set_status.call_args.args[0]
    assert rendered["state"] == "unresolved"
    assert rendered["stop_enabled"] is False
    window._set_sequence_document_locked.assert_called_once_with(True)
    window._log_message.assert_called_once()
    assert window._log_message.call_args.args[0].startswith(f"{label} sequence")


@pytest.mark.parametrize("channel, damaged, dispatches", [
    (1, DEFAULT_DAMAGED_DO_CHANNELS - {1}, True),
    (5, frozenset(), False),
    (9, frozenset(), False),
])
def test_direct_sequence_ui_enforces_physical_do_scope_before_dispatch(
    monkeypatch, channel, damaged, dispatches
):
    document = {
        "schema_version": 1,
        "document_id": "direct_ui_test",
        "name": "Direct I/O test",
        "revision": 1,
        "simulation_only": False,
        "machine_binding": None,
        "execution_mode": "direct_psoc",
        "points": [],
        "tools": [],
        "blocks": [
            {"id": f"do_{channel}", "type": "set_do", "channel": channel, "value": True, "timeout_ms": 1000}
        ],
    }
    direct_panel = SimpleNamespace(
        is_connected=True,
        backend_mode="direct_psoc",
        start_sequence=Mock(return_value=True),
    )
    editor = SimpleNamespace(
        execution_mode="direct_psoc",
        set_direct_active_node=Mock(),
    )
    window = SimpleNamespace(
        _sequence_document_locked=False,
        _damaged_do_channels=damaged,
        editor=editor,
        document=document,
        _monitor_requested=False,
        _legacy_telemetry_requested=False,
        monitor_worker=None,
        direct_psoc_panel=direct_panel,
        _show_sequence_start_blocker=Mock(),
    )
    warning = Mock(return_value=QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        app_module.QMessageBox,
        "warning",
        warning,
    )

    MainWindow.execute_sequence(window)

    if dispatches:
        direct_panel.start_sequence.assert_called_once()
        queued_document = direct_panel.start_sequence.call_args.args[0]
        assert queued_document["execution_mode"] == "direct_psoc"
        assert queued_document["simulation_only"] is False
        assert queued_document["blocks"][0]["channel"] == channel
        assert direct_panel.start_sequence.call_args.kwargs == {
            "confirmed_exclusive_control": True
        }
        editor.set_direct_active_node.assert_called_once_with(None)
        window._show_sequence_start_blocker.assert_not_called()
        warning.assert_called_once()
    else:
        direct_panel.start_sequence.assert_not_called()
        editor.set_direct_active_node.assert_not_called()
        window._show_sequence_start_blocker.assert_called_once()
        assert f"DO{channel} is unavailable; only physical DO1..DO4 are installed." in (
            window._show_sequence_start_blocker.call_args.args[1]
        )
        warning.assert_not_called()

