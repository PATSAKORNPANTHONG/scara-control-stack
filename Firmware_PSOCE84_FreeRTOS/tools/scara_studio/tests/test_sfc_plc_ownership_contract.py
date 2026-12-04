"""Pure scan reference for the internal PLC command ownership evidence slice."""

from __future__ import annotations

import re
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from scara_studio.sfc.plc_ownership_contract import (
    ArbiterInputs,
    ArbiterState,
    scan_arbiter,
)


def scan(state: ArbiterState | None = None, **changes):
    return scan_arbiter(state or ArbiterState(), ArbiterInputs(**changes))


def test_initial_state_and_held_acquire_are_one_rising_edge():
    state, output = scan()
    assert (state.owner, state.owner_epoch) == (0, 0)
    assert (output.owner, output.owner_epoch) == (0, 0)

    state, output = scan(state, manual_acquire=True)
    assert (state.owner, state.owner_epoch) == (1, 1)
    assert output.manual_permitted is True

    state, output = scan(state, manual_acquire=True)
    assert (state.owner, state.owner_epoch) == (1, 1)
    assert output.reject_reason == 0


def test_released_request_can_rearm_and_same_owner_noop_keeps_epoch():
    state, _ = scan(manual_acquire=True)
    state, _ = scan(state)  # R_TRIG observes the low level.
    state, output = scan(state, manual_acquire=True)
    assert (state.owner, state.owner_epoch) == (1, 1)
    assert output.reject_reason == 0

    state, _ = scan(state)  # Release input has its own independent R_TRIG.
    state, output = scan(state, manual_release=True)
    assert (state.owner, state.owner_epoch) == (0, 2)
    assert output.manual_permitted is False


@pytest.mark.parametrize("initial_owner", [0, 1])
def test_simultaneous_rising_acquires_reject_both_and_retain_owner(initial_owner):
    state = ArbiterState(owner=initial_owner, owner_epoch=9)
    state, output = scan(state, manual_acquire=True, auto_acquire=True)
    assert (state.owner, state.owner_epoch) == (initial_owner, 9)
    assert output.reject_reason == 5
    assert output.manual_permitted is (initial_owner == 1)
    assert output.auto_permitted is False


def test_simultaneous_rising_acquires_retain_existing_auto_owner():
    state = ArbiterState(owner=2, owner_epoch=12)
    state, output = scan(state, manual_acquire=True, auto_acquire=True)
    assert (state.owner, state.owner_epoch) == (2, 12)
    assert output.reject_reason == 5
    assert output.auto_permitted is True
    assert output.manual_permitted is False


def test_stop_edge_wins_over_release_and_stale_high_confirmation_cannot_clear():
    state = ArbiterState(owner=1, owner_epoch=4)
    state, output = scan(
        state,
        manual_release=True,
        stop_request=True,
        stop_confirmed=True,
    )
    assert (state.owner, state.owner_epoch) == (1, 4)
    assert output.stop_latched is True
    assert output.manual_permitted is False

    state, output = scan(state, stop_request=True, stop_confirmed=True)
    assert state.stop_latched is True
    assert (state.owner, state.owner_epoch) == (1, 4)


def test_fresh_stop_confirmation_clears_only_with_clear_edge_while_stop_held():
    state, _ = scan(stop_request=True)
    state, output = scan(state, stop_request=True, stop_confirmed=False)
    assert state.stop_latched is True
    assert state.stop_confirmation_armed is True

    state, output = scan(state, stop_request=True, stop_confirmed=True)
    assert state.stop_latched is True  # Fresh confirmation alone is insufficient while STOP is held.
    assert (state.owner, state.owner_epoch) == (0, 0)

    state, _ = scan(state, stop_request=True, stop_confirmed=True)
    state, output = scan(
        state,
        stop_request=True,
        stop_confirmed=True,
        clear_stop=True,
    )
    assert state.stop_latched is False
    assert state.stop_confirmation_armed is False
    assert (state.owner, state.owner_epoch) == (0, 0)
    assert output.stop_routed is False


def test_fresh_low_high_stop_confirmation_clears_after_stop_deasserts():
    state = ArbiterState(owner=1, owner_epoch=7)
    state, _ = scan(state, stop_request=True, stop_confirmed=False)
    assert (state.owner, state.owner_epoch) == (1, 7)
    assert state.stop_latched is True

    state, _ = scan(state, stop_request=False, stop_confirmed=False)
    assert state.stop_confirmation_armed is True

    state, output = scan(state, stop_request=False, stop_confirmed=True)
    assert state.stop_latched is False
    assert (state.owner, state.owner_epoch) == (0, 8)
    assert output.stop_routed is False
    assert output.manual_permitted is False


def test_epoch_wraps_to_one_and_only_owner_changes_advance_it():
    state = ArbiterState(owner=0, owner_epoch=0xFFFFFFFF)
    state, output = scan(state, auto_acquire=True)
    assert (state.owner, state.owner_epoch) == (2, 1)
    assert output.auto_permitted is True

    state, _ = scan(state)
    state, output = scan(state, manual_acquire=True)
    assert (state.owner, state.owner_epoch) == (2, 1)
    assert output.reject_reason == 5


def test_contract_values_are_immutable_and_boolean_inputs_are_strict():
    state = ArbiterState()
    with pytest.raises(FrozenInstanceError):
        state.owner = 1

    with pytest.raises((TypeError, ValueError)):
        ArbiterInputs(manual_acquire=1)


def test_st_source_exports_actual_arbiter_values_after_its_single_call():
    app_root = Path(__file__).resolve().parents[3]
    bridge = (app_root / "Codesys_File/visual_programming/FB_RobotVisualRuntimeBridge.st").read_text()
    arbiter = (app_root / "Codesys_File/visual_programming/FB_RobotCommandArbiter.st").read_text()
    expected_exports = (
        "ArbiterOwner := CommandArbiter.Owner",
        "ArbiterOwnerEpoch := CommandArbiter.OwnerEpoch",
        "ArbiterStopLatched := CommandArbiter.StopLatched",
        "ArbiterStopActive := CommandArbiter.StopRouted",
        "ArbiterStopConfirmed := StopMonitor.StopConfirmed",
        "StopMonitorActive := StopMonitor.Active",
        "ArbiterRejectReason := CommandArbiter.RejectReason",
    )
    call_at = bridge.index("CommandArbiter(")
    call_end = bridge.index(");", call_at)
    arbiter_call = re.sub(r"\s+", " ", bridge[call_at:call_end])
    assert bridge.count("CommandArbiter(") == 1
    assert "AutoAcquire := SfcCapabilityCommissioned AND SessionAdmissionMode AND SfcAcquireRequest" in arbiter_call
    assert "AutoRelease := SfcCapabilityCommissioned AND SessionAdmissionMode AND SfcReleaseRequest" in arbiter_call
    for export in expected_exports:
        assert export in bridge[call_end + 2:]
    assert "OwnerEpoch : UDINT" in arbiter
