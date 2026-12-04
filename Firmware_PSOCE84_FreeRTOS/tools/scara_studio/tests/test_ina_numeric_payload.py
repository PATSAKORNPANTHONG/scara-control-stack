"""INA numeric payload bits must not be confused with availability metadata."""
import pytest

from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from test_psoc_direct_panel import _direct_words, _snapshot


@pytest.mark.parametrize("current", [-1, -100, -65536, 65535])
def test_ina3_valid_ffff_numeric_words_remain_visible(qtbot, current):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    words = _direct_words()
    raw = current & 0xFFFFFFFF
    words[36:38] = [raw >> 16, raw & 0xFFFF]
    words[40] = 24000
    words[45:47] = [0, 65535]
    words[70] = 0x0005
    words[89] = 26
    panel._render_snapshot(_snapshot(words))
    assert [panel.ina_table.item(2, col).text() for col in (1, 2, 3)] == [
        str(current), "24000", "65535",
    ]


def test_ina3_invalid_metadata_does_not_make_negative_current_fresh(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    words = _direct_words()
    words[36:38] = [0xFFFF, 0xFF9C]
    words[40] = 24000
    words[45:47] = [0, 100]
    words[70] = 0x0005
    words[89] = 26
    panel._render_snapshot(_snapshot(words))
    words[70] = 0
    panel._render_snapshot(_snapshot(words))
    assert panel.ina_table.item(2, 1).text() == "-100 (cached · stale)"
