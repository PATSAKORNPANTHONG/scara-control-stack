"""Focused offline checks for the v95 signed mass/offset contract."""

from pathlib import Path
import importlib.util
import sys
import unittest


HERE = Path(__file__).resolve().parent
GVL_SOURCE = (HERE / "GVL_SCARA_PAYLOAD_WEIGHT.st").read_text(encoding="utf-8")
DECODE_SOURCE = (HERE / "PLC_PRG_payload_weight_decode.st").read_text(encoding="utf-8")
APP_ROOT = HERE.parents[1]
STUDIO_DECODER_PATH = (
    APP_ROOT / "tools" / "scara_studio" / "src" / "scara_studio" /
    "payload_inference.py"
)
spec = importlib.util.spec_from_file_location("v95_studio_payload_inference", STUDIO_DECODER_PATH)
studio_decoder = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = studio_decoder
spec.loader.exec_module(studio_decoder)


def signed_i32(high_word: int, low_word: int) -> int:
    bits = ((high_word & 0xFFFF) << 16) | (low_word & 0xFFFF)
    return bits - 0x100000000 if bits & 0x80000000 else bits


def valid_frame() -> list[int]:
    words = [0] * 32
    words[0:8] = [0x504C, 1, 3, 0, 3, 55, 1, 1]
    words[8:14] = [0, 1, 0, 1, 0, 1]
    words[14:16] = [0x0003, 0xD2AA]
    words[16:26] = [0, 1, 0, 2, 0, 3, 0, 4, 0, 2]
    return words


class PayloadWeightContractTests(unittest.TestCase):
    def test_signed_big_endian_mass_vectors(self) -> None:
        self.assertEqual(signed_i32(0x0003, 0xD2AA), 250538)
        self.assertEqual(signed_i32(0xFFFF, 0xFB2D), -1235)
        self.assertEqual(signed_i32(0x7FFF, 0xFFFF), 2147483647)
        self.assertEqual(signed_i32(0x8000, 0x0000), -2147483648)

    def test_offset_is_signed_and_used_without_dint_add_overflow(self) -> None:
        raw_mg = signed_i32(0x0003, 0xD2AA)
        self.assertAlmostEqual(raw_mg / 1000.0, 250.538)
        self.assertAlmostEqual((raw_mg - 60000) / 1000.0, 190.538)
        self.assertAlmostEqual((raw_mg + 12000) / 1000.0, 262.538)
        self.assertAlmostEqual((2147483647 + 2147483647) / 1000.0, 4294967.294)

    def test_frame_validity_checks_abi_and_valid_model_result(self) -> None:
        words = valid_frame()
        decoded = studio_decoder.decode_payload_inference_words(words)
        self.assertIsNotNone(decoded)
        self.assertTrue(decoded.valid)
        self.assertEqual(decoded.mass_mg, 250538)
        self.assertEqual(decoded.mass_g, 250.538)
        mutations = (
            {0: 0}, {1: 2}, {2: 2}, {3: 1}, {4: 9}, {5: 54},
            {6: 0}, {7: 0}, {8: 0, 9: 0}, {10: 0, 11: 0},
            {12: 0, 13: 0}, {25: 3}, {26: 1},
        )
        for updates in mutations:
            bad = list(words)
            for index, value in updates.items():
                bad[index] = value
            result = studio_decoder.decode_payload_inference_words(bad)
            self.assertTrue(result is None or not result.valid,
                            "fields %r should invalidate measurement" % sorted(updates))
        self.assertIsNone(studio_decoder.decode_payload_inference_words(words[:31]))

    def test_supported_model_sample_pairs_match_studio(self) -> None:
        for model, sample_count in ((1, 150), (2, 75), (3, 55)):
            words = valid_frame()
            words[4] = model
            words[5] = sample_count
            decoded = studio_decoder.decode_payload_inference_words(words)
            self.assertIsNotNone(decoded)
            self.assertTrue(decoded.valid)

    def test_st_source_keeps_raw_frame_separate_and_preserves_signed_math(self) -> None:
        self.assertIn("PayloadOffsetMg : DINT := DINT#-60000;", GVL_SOURCE)
        self.assertIn("PayloadRawWeightG : LREAL", GVL_SOURCE)
        self.assertIn("PayloadAdjustedWeightG : LREAL", GVL_SOURCE)
        self.assertIn("PayloadWeightValid : BOOL", GVL_SOURCE)
        self.assertIn("PayloadFrame[4] = WORD#1", DECODE_SOURCE)
        self.assertIn("PayloadFrame[5] = WORD#150", DECODE_SOURCE)
        self.assertIn("PayloadFrame[5] = WORD#75", DECODE_SOURCE)
        self.assertIn("PayloadFrame[5] = WORD#55", DECODE_SOURCE)
        self.assertIn("PayloadFrame[14]", DECODE_SOURCE)
        self.assertIn("PayloadFrame[15]", DECODE_SOURCE)
        self.assertIn("PayloadFrame[25] AND WORD#1", DECODE_SOURCE)
        for reserved_index in range(26, 32):
            self.assertIn("PayloadFrame[%d] = WORD#0" % reserved_index, DECODE_SOURCE)
        self.assertIn("DWORD_TO_DINT", DECODE_SOURCE)
        self.assertIn("DINT_TO_LREAL(PayloadWeightMassMg) +", DECODE_SOURCE)
        self.assertNotIn("MAX(", DECODE_SOURCE.upper())
        self.assertNotIn("MIN(", DECODE_SOURCE.upper())
        self.assertNotIn("PayloadFrame[14] :=", DECODE_SOURCE)
        self.assertIn("PAYLOAD_OFFSET_DEFAULT_MG = -60_000", (
            APP_ROOT / "tools" / "scara_studio" / "src" / "scara_studio" /
            "payload_inference.py"
        ).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
