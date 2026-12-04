"""Forward Studio's payload decision to the CODESYS dashboard relay."""

import json
import logging
import threading
import time

from .opcua_control import (
    _resolve_control_gvl,
    _resolve_control_symbols,
    _validate_symbol_schema,
)
from .opcua_monitor import validate_anonymous_loopback_endpoint

GVL = "GVL_SCARA_STUDIO_PAYLOAD"
INPUT = "StudioPayloadDecisionIn"
OUTPUT = "StudioPayloadDecision"
UNAVAILABLE = {
    "mass_g": None, "raw_mass_g": None, "offset_g": None,
    "status_code": 0, "lift_id": None, "is_current": False,
}
LOGGER = logging.getLogger(__name__)


def _resolve_input(client, ua):
    gvl = _resolve_control_gvl(client, ua, gvl_name=GVL)
    nodes = _resolve_control_symbols(
        client, gvl, ua, gvl_name=GVL, expected_symbols=(INPUT, OUTPUT)
    )
    _validate_symbol_schema(
        client, nodes, ua,
        symbol_schema={INPUT: (12, -1, None), OUTPUT: (12, -1, None)},
        read_write={INPUT},
    )
    return nodes[INPUT]


class PayloadPublisher:
    def __init__(self, endpoint: str):
        self.endpoint = validate_anonymous_loopback_endpoint(endpoint)
        self._latest = (time.monotonic(), UNAVAILABLE)
        self._emergency = (time.monotonic(), None)
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="payload-opcua")

    def update(self, decision: dict, connected: bool = True) -> None:
        now = time.monotonic()
        updated, previous = self._latest
        has_result = connected and decision.get("lift_id") is not None
        if has_result:
            self._latest = (now, {**decision, "is_current": True})
            self._ready.set()
        elif connected and now - updated <= 2.0 and previous["lift_id"] is not None:
            self._latest = (now, {**previous, "is_current": False})
        else:
            self._latest = (now, UNAVAILABLE)

    def start(self) -> None:
        self._thread.start()

    def update_emergency(self, active: bool | None) -> None:
        self._emergency = (time.monotonic(), active)
        if active is not None:
            self._ready.set()

    def close(self) -> None:
        self._stop.set()
        self._ready.set()
        self._thread.join(timeout=2.0)

    def _body(self, now: float, sequence: int) -> str:
        updated, decision = self._latest
        if now - updated > 2.0:
            decision = UNAVAILABLE
        emergency_updated, emergency = self._emergency
        body = {**decision, "seq": str(sequence)}
        if emergency is not None and now - emergency_updated <= 2.0:
            body["emergency_active"] = emergency
        return json.dumps(body, separators=(",", ":"), allow_nan=False)

    def _run(self) -> None:
        from asyncua import ua
        from asyncua.sync import Client

        self._ready.wait()
        reported_failure = False
        while not self._stop.is_set():
            try:
                with Client(self.endpoint, timeout=0.75, sync_wrapper_timeout=2.0) as client:
                    node = _resolve_input(client, ua)
                    LOGGER.info("Publishing payload decisions to CODESYS at %s", self.endpoint)
                    reported_failure = False
                    while not self._stop.is_set():
                        node.write_value(self._body(time.monotonic(), time.time_ns()), ua.VariantType.String)
                        self._stop.wait(0.25)
            except Exception as exc:
                if not self._stop.is_set() and not reported_failure:
                    LOGGER.warning("CODESYS payload publication unavailable: %s", exc)
                    reported_failure = True
                self._stop.wait(2.0)
