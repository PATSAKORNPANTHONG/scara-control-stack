"""Offline checks for motion planning, taught points and gateway I/O (no hardware)."""

import unittest
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psoc_mks_modbus_tcp_gui as gui
from psoc_mks_modbus_tcp_gui import App, CMD_MOVE, ModbusTcp, decode_gateway_io, plan_coordinated_speeds


class CoordinatedSpeedTests(unittest.TestCase):
    def test_half_distance_uses_half_rpm_and_matches_nominal_time(self) -> None:
        speeds, mask, seconds = plan_coordinated_speeds(
            (0, 0, 0), (20_000, 10_000, 0), 0x03, 60, 16_384
        )
        self.assertEqual(mask, 0x03)
        self.assertEqual(speeds[:2], (60, 30))
        self.assertAlmostEqual(seconds[0], seconds[1])

    def test_stationary_axis_is_not_commanded(self) -> None:
        speeds, mask, seconds = plan_coordinated_speeds(
            (100, 200, 300), (100, 1_200, 300), 0x07, 80, 16_384
        )
        self.assertEqual(mask, 0x02)
        self.assertEqual(speeds, (80, 80, 80))
        self.assertEqual(seconds[0], 0.0)
        self.assertEqual(seconds[2], 0.0)

    def test_minimum_rpm_is_clamped_without_exceeding_master(self) -> None:
        speeds, mask, seconds = plan_coordinated_speeds(
            (0, 0, 0), (100_000, 65, 0), 0x03, 60, 16_384
        )
        self.assertEqual(mask, 0x03)
        self.assertEqual(speeds[:2], (60, 1))
        self.assertLess(seconds[1], seconds[0])

    def test_axis_already_within_firmware_tolerance_is_not_recommanded(self) -> None:
        speeds, mask, seconds = plan_coordinated_speeds(
            (0, 0, 0), (100_000, 64, 0), 0x03, 60, 16_384
        )
        self.assertEqual(mask, 0x01)
        self.assertEqual(speeds, (60, 60, 60))
        self.assertEqual(seconds[1], 0.0)

    def test_no_travel_sends_no_axis(self) -> None:
        speeds, mask, seconds = plan_coordinated_speeds(
            (10, 20, 30), (10, 20, 30), 0x07, 60, 16_384
        )
        self.assertEqual(speeds, (60, 60, 60))
        self.assertEqual(mask, 0)
        self.assertEqual(seconds, (0.0, 0.0, 0.0))

    def test_move_mailbox_uses_per_axis_speed_registers(self) -> None:
        writes = []
        fake = SimpleNamespace(
            mb=SimpleNamespace(sock=object(), write_registers=lambda addr, words: writes.append((addr, words))),
            busy_command=False,
            motion_state=0,
            released_mask=0,
            teach_hold_required=False,
            online_mask=0x07,
            _next_sequence=lambda: 17,
            _bounded_int=lambda var, _label, _minimum, _maximum: int(var),
            accel_var="100",
            speed_var="60",
            timeout_var="60000",
            _log=lambda _message: None,
            summary_var=SimpleNamespace(set=lambda _message: None),
            after=lambda _delay, _callback: "test-timer",
        )
        App._send_command(fake, CMD_MOVE, 0x03, (123, -456, 789), (60, 30, 60))
        self.assertEqual(len(writes), 1)
        address, words = writes[0]
        self.assertEqual(address, 96)
        self.assertEqual(words[12], 0x03)
        self.assertEqual(words[13:16], [60, 30, 60])


class J2CouplingCompensationTests(unittest.TestCase):
    def test_empirical_reference_pair_scales_both_directions(self) -> None:
        params = {
            "j2_comp_enable": 1,
            "j2_comp_j1_ref_counts": -123_060,
            "j2_comp_counts": -21_000,
        }
        self.assertEqual(App._j2_compensation_counts(-123_060, params), -21_000)
        self.assertEqual(App._j2_compensation_counts(123_060, params), 21_000)

    def test_compensation_can_be_disabled(self) -> None:
        params = {
            "j2_comp_enable": 0,
            "j2_comp_j1_ref_counts": -123_060,
            "j2_comp_counts": -21_000,
        }
        self.assertEqual(App._j2_compensation_counts(-123_060, params), 0)


class TeachPointStorageTests(unittest.TestCase):
    def test_save_and_load_absolute_counts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "points.json"
            point = {
                "name": "P1", "counts": [-74_334, 83_481, 700_000],
                "calibration": {"zero_j1": -54_000}, "captured_at": "test",
            }
            fake = SimpleNamespace(teach_storage_error=None, teach_points={"P1": point})
            with patch.object(gui, "TEACH_POINTS_FILE", path):
                App._save_teach_points(fake)
                loaded, error = App._load_teach_points()
            self.assertIsNone(error)
            self.assertEqual(loaded["P1"]["counts"], point["counts"])

    def test_invalid_file_is_not_silently_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "points.json"
            path.write_text(json.dumps({"schema": 1, "points": [{"name": "P1", "counts": [1, 2, "bad"]}]}))
            with patch.object(gui, "TEACH_POINTS_FILE", path):
                loaded, error = App._load_teach_points()
            self.assertEqual(loaded, {})
            self.assertIn("will not be overwritten", error)

    def test_unreferenced_stable_encoder_point_saves_as_draft(self) -> None:
        table = SimpleNamespace(selection_set=lambda _name: None, see=lambda _name: None)
        status = SimpleNamespace(set=lambda message: None)
        fake = SimpleNamespace(
            teach_capture_job="timer", referenced_mask=0, kin_vars={}, _applied_values={},
            teach_points={}, teach_table=table, teach_status_var=status,
            _teach_fresh_stopped_snapshot=lambda **_kwargs: (100, 200, 300),
            _kinematics=lambda: {}, _teach_calibration=lambda _p: {},
            _check_point_limits=lambda _counts, _p: None,
            _save_teach_points=lambda: None, _refresh_teach_table=lambda: None,
            _log=lambda _message: None,
        )
        App._finish_teach_capture(fake, "P1", (100, 200, 300), {})
        self.assertFalse(fake.teach_points["P1"]["replay_ready"])
        self.assertIn("HOME + OFFSET", fake.teach_points["P1"]["draft_reason"])

    def test_referenced_stable_encoder_point_is_replay_ready(self) -> None:
        table = SimpleNamespace(selection_set=lambda _name: None, see=lambda _name: None)
        fake = SimpleNamespace(
            teach_capture_job="timer", referenced_mask=0x07, kin_vars={}, _applied_values={},
            teach_points={}, teach_table=table, teach_status_var=SimpleNamespace(set=lambda _message: None),
            _teach_fresh_stopped_snapshot=lambda **_kwargs: (100, 200, 300),
            _kinematics=lambda: {}, _teach_calibration=lambda _p: {},
            _check_point_limits=lambda _counts, _p: None,
            _save_teach_points=lambda: None, _refresh_teach_table=lambda: None,
            _log=lambda _message: None,
        )
        App._finish_teach_capture(fake, "P1", (100, 200, 300), {})
        self.assertTrue(fake.teach_points["P1"]["replay_ready"])


class GatewayIoTests(unittest.TestCase):
    def test_decode_unit_100_register_offsets_and_signed_ina(self) -> None:
        first, middle, status, holding = [0] * 24, [0] * 24, [0] * 26, [0] * 4
        first[4], first[5] = 0x0005, 0x0002
        first[16], first[17] = 0, 5020
        middle[0], middle[1] = 0xFFFF, 0xFC18  # -1000 µA
        middle[6] = 24000  # INA1 bus mV
        middle[16], middle[17] = 0, 5000  # AO1 DAC-applied mV
        status[15], status[16], status[17] = 0x3F, 5, 0
        holding[0] = 5000
        # Each Modbus word is 16 bits; 250000 µW = 0x0003D090.
        middle[9], middle[10] = 0x0003, 0xD090
        values = decode_gateway_io(first, middle, status, holding)
        self.assertEqual(values["di"], 0x0005)
        self.assertEqual(values["do"], 0x0002)
        self.assertEqual(values["ai_value"][0], 5020)
        self.assertEqual(values["ina_current"][0], -1000)
        self.assertEqual(values["ina_bus_mv"][0], 24000)
        self.assertEqual(values["ina_power_uw"][0], 250000)
        self.assertEqual(values["ao_applied"][0], 5000)
        self.assertEqual(values["ao_command"][0], 5000)

    def test_do_and_ao_writes_use_single_point_modbus_functions(self) -> None:
        sent = []
        fake = SimpleNamespace(request=lambda pdu: sent.append(pdu) or pdu)
        ModbusTcp.write_coil(fake, 1, True)
        ModbusTcp.write_coil(fake, 1, False)
        ModbusTcp.write_register(fake, 2, 4000)
        self.assertEqual(sent, [
            bytes.fromhex("05 00 01 ff 00"),
            bytes.fromhex("05 00 01 00 00"),
            bytes.fromhex("06 00 02 0f a0"),
        ])


if __name__ == "__main__":
    unittest.main()
