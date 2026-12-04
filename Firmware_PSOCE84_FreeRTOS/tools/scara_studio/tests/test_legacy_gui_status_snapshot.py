from __future__ import annotations

import sys
from pathlib import Path

# The legacy GUI lives next to the PSoC reference GUI it imports.
TOOLS_DIR = Path(__file__).resolve().parents[2]
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def test_legacy_gui_snapshot_preserves_ao_channel_four_and_server_port():
    from codesys_scara_modbus_gui import (
        MAGIC,
        STATUS_REG_COUNT,
        STATUS_VERSION,
        snapshot,
    )

    words = [0] * STATUS_REG_COUNT
    words[0] = MAGIC
    words[1] = STATUS_VERSION
    words[52:56] = [1000, 2000, 3000, 4000]
    words[56] = 1502

    status = snapshot(words)

    assert status["ao_command"] == [1000, 2000, 3000, 4000]
    assert status["ao_command"][3] == 4000
    assert status["server_port"] == 1502
    assert "clients" not in status
    assert "server_error" not in status
