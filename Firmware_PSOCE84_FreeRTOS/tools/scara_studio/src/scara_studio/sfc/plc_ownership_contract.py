"""Pure scan reference for the PLC command ownership arbiter.

This models only the arbiter's edge, ownership, and STOP-latch contract. It
does not model I/O, runtime admission, grants, or controller command dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass


_UDINT_MAX = 0xFFFFFFFF
_OWNERS = frozenset((0, 1, 2))


def _require_bool(value: object, field_name: str) -> None:
    if type(value) is not bool:
        raise TypeError(f"{field_name} must be bool")


def _require_uint32(value: object, field_name: str) -> None:
    if type(value) is not int or not 0 <= value <= _UDINT_MAX:
        raise ValueError(f"{field_name} must be a UDINT")


@dataclass(frozen=True, slots=True)
class ArbiterInputs:
    """Strict-BOOL inputs sampled once during one PLC scan."""

    manual_acquire: bool = False
    manual_release: bool = False
    auto_acquire: bool = False
    auto_release: bool = False
    stop_request: bool = False
    stop_confirmed: bool = False
    clear_stop: bool = False

    def __post_init__(self) -> None:
        for field_name in (
            "manual_acquire",
            "manual_release",
            "auto_acquire",
            "auto_release",
            "stop_request",
            "stop_confirmed",
            "clear_stop",
        ):
            _require_bool(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class ArbiterState:
    """Immutable scan memory, including every IEC R_TRIG previous level."""

    owner: int = 0
    owner_epoch: int = 0
    stop_latched: bool = False
    stop_confirmation_armed: bool = False
    previous_manual_acquire: bool = False
    previous_manual_release: bool = False
    previous_auto_acquire: bool = False
    previous_auto_release: bool = False
    previous_stop_request: bool = False
    previous_clear_stop: bool = False

    def __post_init__(self) -> None:
        if type(self.owner) is not int or self.owner not in _OWNERS:
            raise ValueError("owner must be 0 (NONE), 1 (MANUAL), or 2 (AUTO)")
        _require_uint32(self.owner_epoch, "owner_epoch")
        for field_name in (
            "stop_latched",
            "stop_confirmation_armed",
            "previous_manual_acquire",
            "previous_manual_release",
            "previous_auto_acquire",
            "previous_auto_release",
            "previous_stop_request",
            "previous_clear_stop",
        ):
            _require_bool(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class ArbiterOutputs:
    """Read-only values produced by one scan of the modeled arbiter."""

    owner: int
    owner_epoch: int
    manual_permitted: bool
    auto_permitted: bool
    stop_routed: bool
    stop_latched: bool
    stop_confirmed: bool
    reject_reason: int


def _rising_edge(current: bool, previous: bool) -> bool:
    return current and not previous


def scan_arbiter(
    state: ArbiterState, inputs: ArbiterInputs
) -> tuple[ArbiterState, ArbiterOutputs]:
    """Return the next immutable state and outputs for one PLC scan.

    The function reproduces the arbiter's existing STOP and single-request
    priority. Simultaneous rising MANUAL/AUTO acquisitions are an explicit
    conflict. OwnerEpoch increments once only when the stored owner changes.
    """

    if not isinstance(state, ArbiterState):
        raise TypeError("state must be ArbiterState")
    if not isinstance(inputs, ArbiterInputs):
        raise TypeError("inputs must be ArbiterInputs")

    manual_acquire_edge = _rising_edge(
        inputs.manual_acquire, state.previous_manual_acquire
    )
    manual_release_edge = _rising_edge(
        inputs.manual_release, state.previous_manual_release
    )
    auto_acquire_edge = _rising_edge(inputs.auto_acquire, state.previous_auto_acquire)
    auto_release_edge = _rising_edge(inputs.auto_release, state.previous_auto_release)
    stop_edge = _rising_edge(inputs.stop_request, state.previous_stop_request)
    clear_stop_edge = _rising_edge(inputs.clear_stop, state.previous_clear_stop)

    owner = state.owner
    stop_latched = state.stop_latched
    stop_confirmation_armed = state.stop_confirmation_armed
    reject_reason = 0

    if stop_edge:
        # STOP remains independent of command ownership and disarms any old
        # confirmation before the latched STOP branch runs this scan.
        stop_latched = True
        stop_confirmation_armed = False

    if stop_latched:
        # Require a low observation after STOP, then a later high observation.
        if not inputs.stop_confirmed:
            stop_confirmation_armed = True
        if (
            stop_confirmation_armed
            and inputs.stop_confirmed
            and (clear_stop_edge or not inputs.stop_request)
        ):
            stop_latched = False
            owner = 0
            stop_confirmation_armed = False
    elif manual_acquire_edge and auto_acquire_edge:
        # Neither side wins when both acquisition edges arrive in one scan.
        reject_reason = 5
    elif manual_acquire_edge:
        if owner == 0:
            owner = 1
        elif owner != 1:
            reject_reason = 5
    elif auto_acquire_edge:
        if owner == 0:
            owner = 2
        elif owner != 2:
            reject_reason = 5
    elif manual_release_edge:
        if owner == 1:
            owner = 0
        else:
            reject_reason = 5
    elif auto_release_edge:
        if owner == 2:
            owner = 0
        else:
            reject_reason = 5

    if not stop_latched:
        stop_confirmation_armed = False

    owner_epoch = state.owner_epoch
    if owner != state.owner:
        owner_epoch = 1 if owner_epoch == _UDINT_MAX else owner_epoch + 1

    next_state = ArbiterState(
        owner=owner,
        owner_epoch=owner_epoch,
        stop_latched=stop_latched,
        stop_confirmation_armed=stop_confirmation_armed,
        previous_manual_acquire=inputs.manual_acquire,
        previous_manual_release=inputs.manual_release,
        previous_auto_acquire=inputs.auto_acquire,
        previous_auto_release=inputs.auto_release,
        previous_stop_request=inputs.stop_request,
        previous_clear_stop=inputs.clear_stop,
    )
    outputs = ArbiterOutputs(
        owner=owner,
        owner_epoch=owner_epoch,
        manual_permitted=(owner == 1) and not stop_latched,
        auto_permitted=(owner == 2) and not stop_latched,
        stop_routed=stop_latched,
        stop_latched=stop_latched,
        stop_confirmed=inputs.stop_confirmed,
        reject_reason=reject_reason,
    )
    return next_state, outputs
