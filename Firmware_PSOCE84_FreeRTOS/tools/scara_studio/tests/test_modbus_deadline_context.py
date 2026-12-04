import struct

import pytest

from scara_studio.modbus import ModbusTcpClient, ModbusTcpError, ModbusTcpExchangeUncertain
from test_modbus import IncrementalFakeSocket


@pytest.mark.parametrize("function,address,count", [(3, 112, 4), (16, 48, 2)])
def test_async_deadline_identifies_request_without_replaying(function, address, count):
    now = [4.0]
    sock = IncrementalFakeSocket(no_response=True)
    client = ModbusTcpClient(connection_factory=lambda *_: sock, clock=lambda: now[0])
    client.connect()
    pdu = struct.pack(">BHH", function, address, count)
    if function == 16:
        pdu += bytes([4]) + struct.pack(">HH", 1, 2)
    client.begin_exchange(pdu, function, timeout_s=0.047)
    for _ in range(100):
        if client.pending_io_interest == frozenset({"read"}):
            break
        assert client.pump_exchange() is None
    now[0] = client.pending_deadline_s + 0.001
    error = ModbusTcpExchangeUncertain if function == 16 else ModbusTcpError
    with pytest.raises(error) as caught:
        client.pump_exchange()
    message = str(caught.value)
    assert f"FC{function:02d} address={address} count={count}" in message
    assert "timeout_ms=47.0" in message
    assert "elapsed_ms=48.0" in message
    assert "header_bytes=0/7" in message
    assert sock.sent_adus == 1
    assert not client.connected
