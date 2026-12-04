"""Offline protocol tests; never contacts the robot or CODESYS runtime."""
import struct
import unittest
from unittest.mock import patch

from codesys_scara_modbus_gui import (
    MAGIC,
    STATUS_REG_COUNT,
    App,
    PLCModbusTcp,
    pair,
    snapshot,
)


class RegisterMapTests(unittest.TestCase):
    def test_signed_counts_and_status(self):
        words = [0] * STATUS_REG_COUNT
        words[:3] = [MAGIC, 2, 42]
        words[6] = 7
        words[10:12] = list(pair(-54000))
        words[12:14] = list(pair(197000))
        words[14:16] = list(pair(700000))
        words[48] = 321
        words[52] = 5000
        words[57:59] = list(pair(12345))
        words[63] = 24500
        words[66:68] = list(pair(1234567))
        words[72:74] = list(pair(3300))
        words[80:82] = list(pair(4950))
        words[88] = 5
        words[109] = 5
        words[110] = 1
        state = snapshot(words)
        self.assertEqual(state["ack"], 42)
        self.assertEqual(state["mask"], 7)
        self.assertEqual(state["actual"], [-54000, 197000, 700000])
        self.assertEqual(state["ai_raw"][0], 321)
        self.assertAlmostEqual(state["ai_value"][0], 3300)
        self.assertAlmostEqual(state["ina_current_ma"][0], 12.345)
        self.assertAlmostEqual(state["ina_bus_v"][0], 24.5)
        self.assertAlmostEqual(state["ina_power_mw"][0], 1234.567)
        self.assertEqual(state["ao_command"][0], 5000)
        self.assertEqual(state["ao_applied"][0], 4950)
        self.assertEqual(state["ai_status"][0], 5)
        self.assertEqual(state["map_version"], 5)

    def test_version_mismatch_blocks_operation(self):
        words = [0] * STATUS_REG_COUNT
        words[0] = MAGIC
        words[1] = 1
        with self.assertRaises(ValueError):
            snapshot(words)

    def test_quality_does_not_mislabel_legacy_gateway_status(self):
        self.assertIn("gateway map v0", App._quality(0, 0))
        self.assertEqual(App._quality(5, 5), "VALID / CALIBRATED")

    def test_single_axis_home_offset_keeps_only_selected_axis(self):
        self.assertEqual(App._home_request(1, True), (8, 1))
        self.assertEqual(App._home_request(2, True), (8, 2))
        self.assertEqual(App._home_request(4, True), (8, 4))
        self.assertEqual(App._home_request(7, True), (8, 7))
        self.assertEqual(App._home_request(2, False), (7, 2))

    def test_modbus_read_and_write_use_fake_transport_without_binding_a_port(self):
        class FakeSocket:
            def __init__(self):
                self.responses = bytearray()
                self.requests = []
                self.closed = False

            def settimeout(self, _timeout):
                pass

            def sendall(self, packet):
                transaction, protocol, length, unit = struct.unpack(">HHHB", packet[:7])
                self.assert_request_header(protocol, length, packet)
                pdu = packet[7:]
                self.requests.append((unit, pdu[0], bytes(pdu)))
                if pdu[0] == 4:
                    address, count = struct.unpack(">HH", pdu[1:5])
                    if address != 0 or count != STATUS_REG_COUNT:
                        raise AssertionError("unexpected legacy status read range")
                    words = [0] * STATUS_REG_COUNT
                    words[:2] = [MAGIC, 2]
                    data = struct.pack(f">{count}H", *words)
                    response = bytes((4, len(data))) + data
                elif pdu[0] == 16:
                    address, count = struct.unpack(">HH", pdu[1:5])
                    if len(pdu) != 6 + count * 2 or pdu[5] != count * 2:
                        raise AssertionError("malformed legacy FC16 request")
                    response = struct.pack(">BHH", 16, address, count)
                else:
                    raise AssertionError(f"unexpected Modbus function {pdu[0]}")
                self.responses.extend(
                    struct.pack(">HHHB", transaction, 0, len(response) + 1, unit) + response
                )

            @staticmethod
            def assert_request_header(protocol, length, packet):
                if protocol != 0 or length != len(packet) - 6:
                    raise AssertionError("malformed Modbus/TCP request header")

            def recv(self, count):
                fragment_size = min(count, 3)
                result = bytes(self.responses[:fragment_size])
                del self.responses[:fragment_size]
                return result

            def close(self):
                self.closed = True

        fake_socket = FakeSocket()
        with patch("codesys_scara_modbus_gui.socket.create_connection", return_value=fake_socket) as create:
            client = PLCModbusTcp()
            try:
                client.connect("127.0.0.1", 1502, 1)
                self.assertEqual(snapshot(client.read_registers(4, 0, STATUS_REG_COUNT))["state"], 0)
                client.write_registers(0, [1, 6, 7] + [0] * 29)
            finally:
                client.close()

        create.assert_called_once_with(("127.0.0.1", 1502), timeout=1.0)
        self.assertEqual([(unit, function) for unit, function, _ in fake_socket.requests], [(1, 4), (1, 16)])
        self.assertEqual(fake_socket.requests[1][2][1:6], struct.pack(">HHB", 0, 32, 64))
        self.assertEqual(fake_socket.requests[1][2][6:10], struct.pack(">HH", 1, 6))
        self.assertTrue(fake_socket.closed)


if __name__ == "__main__":
    unittest.main()
