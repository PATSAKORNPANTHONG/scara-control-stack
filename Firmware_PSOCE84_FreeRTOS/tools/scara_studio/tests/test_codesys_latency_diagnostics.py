import logging

from scara_studio.opcua_control import OpcUaControlClient, INTERFACE_SIGNATURE
from test_opcua_control import _frame, _fresh_raw


def test_slow_read_logs_timing_without_restamping_frame(monkeypatch, caplog):
    now = [10.0]
    client = OpcUaControlClient("opc.tcp://127.0.0.1:4840", clock=lambda: now[0])
    client._connected = True
    client._nodes = {}
    client._ua = object()
    original = _frame(generation=2, raw_words=_fresh_raw(), observed_s=10.0)

    def read(name, _type):
        if name == "InterfaceSignature":
            now[0] += 0.02
            return INTERFACE_SIGNATURE
        now[0] += 0.12
        return list(original.words)

    monkeypatch.setattr(client, "read_value", read)
    logger = logging.getLogger("scara_studio.opcua_control")
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level(logging.WARNING):
        result = client.read_frame()
    assert result.generation == 2
    assert result.outer_changed_monotonic_s == 10.02
    assert "OPC UA slow control read generation=2" in caplog.text
    assert "total_ms=140.0" in caplog.text
