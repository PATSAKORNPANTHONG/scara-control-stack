import json

import pytest
from asyncua import ua

from scara_studio.payload_opcua import UNAVAILABLE, PayloadPublisher
from scara_studio.payload_range import classify_payload


def test_emergency_is_published_without_a_weighing_result(monkeypatch):
    monkeypatch.setattr("scara_studio.payload_opcua.time.monotonic", lambda: 10.0)
    publisher = PayloadPublisher("opc.tcp://127.0.0.1:4840")
    publisher.update_emergency(True)
    assert publisher._ready.is_set()
    assert json.loads(publisher._body(10.1, 1)) == {
        **UNAVAILABLE, "emergency_active": True, "seq": "1"
    }
    publisher.update_emergency(False)
    assert json.loads(publisher._body(10.1, 2))["emergency_active"] is False
    assert "emergency_active" not in json.loads(publisher._body(12.1, 3))


@pytest.mark.parametrize(
    ("mass", "status"),
    [(66.999, 1), (67, 2), (197, 2), (197.001, 3), (400, 4)],
)
def test_studio_decision_carries_original_status_and_expires(mass, status):
    publisher = PayloadPublisher("opc.tcp://127.0.0.1:4840")
    decision = {
        "mass_g": mass,
        "status_code": int(classify_payload(mass, 132, 65)),
        "lift_id": [1, 2, 3, 4, 5],
    }
    publisher.update(decision)
    stamp, _ = publisher._latest
    assert json.loads(publisher._body(stamp, 10)) == {**decision, "is_current": True, "seq": "10"}
    assert decision["status_code"] == status
    assert json.loads(publisher._body(stamp + 3, 11)) == {**UNAVAILABLE, "seq": "11"}


def test_publisher_uses_only_the_codesys_decision_input(monkeypatch):
    import scara_studio.payload_opcua as module

    publisher = PayloadPublisher("opc.tcp://127.0.0.1:4840")
    sent = []

    class Client:
        def __init__(self, endpoint, **kwargs):
            assert endpoint == publisher.endpoint

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class Input:
        def write_value(self, body, value_type):
            sent.append((json.loads(body), value_type))
            publisher._stop.set()

    gvl = object()
    nodes = {module.INPUT: Input(), module.OUTPUT: object()}

    def resolve_gvl(client, types, *, gvl_name):
        assert (types, gvl_name) == (ua, "GVL_SCARA_STUDIO_PAYLOAD")
        return gvl

    def resolve_symbols(client, node, types, *, gvl_name, expected_symbols):
        assert node is gvl
        assert expected_symbols == ("StudioPayloadDecisionIn", "StudioPayloadDecision")
        return nodes

    def validate_schema(client, selected, types, *, symbol_schema, read_write):
        assert selected is nodes
        assert symbol_schema == {name: (12, -1, None) for name in nodes}
        assert read_write == {"StudioPayloadDecisionIn"}

    monkeypatch.setattr("asyncua.sync.Client", Client)
    monkeypatch.setattr(module, "_resolve_control_gvl", resolve_gvl)
    monkeypatch.setattr(module, "_resolve_control_symbols", resolve_symbols)
    monkeypatch.setattr(module, "_validate_symbol_schema", validate_schema)
    decision = {
        "mass_g": 140.0, "raw_mass_g": 200.0, "offset_g": -60.0,
        "status_code": 2, "lift_id": [1, 2, 3, 4, 5],
    }
    publisher.update(decision)
    publisher.start()
    try:
        assert publisher._stop.wait(2)
    finally:
        publisher.close()
    assert len(sent) == 1
    data, value_type = sent[0]
    assert data.pop("seq").isdigit()
    assert data == {**decision, "is_current": True}
    assert value_type == ua.VariantType.String


def test_compensated_payload_fits_plc_relay_string_with_full_size_values():
    publisher = PayloadPublisher("opc.tcp://127.0.0.1:4840")
    publisher.update({
        "mass_g": -4_294_967.296, "raw_mass_g": -2_147_483.648, "offset_g": -2_147_483.648,
        "status_code": 1, "lift_id": [0xFFFF_FFFF] * 4 + [0xFFFF],
    })
    publisher.update_emergency(False)
    stamp, _ = publisher._latest
    body = publisher._body(stamp + 0.1, 1_794_800_000_000_000_000)
    assert len(body.encode("ascii")) <= 255
    assert json.loads(body)["offset_g"] == -2_147_483.648


def test_pending_lift_retains_last_decision_until_disconnect(monkeypatch):
    now = 10.0
    monkeypatch.setattr("scara_studio.payload_opcua.time.monotonic", lambda: now)
    publisher = PayloadPublisher("opc.tcp://127.0.0.1:4840")
    decision = {"mass_g": 132.0, "status_code": 2, "lift_id": [1, 2, 3, 4, 5]}
    publisher.update(decision)
    for second in range(11, 17):
        now = float(second)
        publisher.update({}, True)
        assert json.loads(publisher._body(now, second)) == {
            **decision, "is_current": False, "seq": str(second)
        }
    next_decision = {"mass_g": 199.0, "status_code": 3, "lift_id": [1, 2, 4, 6, 7]}
    publisher.update(next_decision, True)
    assert json.loads(publisher._body(now, 17)) == {
        **next_decision, "is_current": True, "seq": "17"
    }
    publisher.update({}, False)
    assert json.loads(publisher._body(now, 18)) == {**UNAVAILABLE, "seq": "18"}
