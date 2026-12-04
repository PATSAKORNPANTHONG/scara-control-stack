import time

import pytest
from scara_studio.psoc_direct import DirectPsocSnapshot
from test_opcua_control_ui import _home_hold_panel


@pytest.mark.parametrize("backend,version,prefix,upstream_unavailable", [
    ("codesys", 0, "CODESYS OPC UA", True),
    ("codesys", 7, "CODESYS OPC UA", False),
    ("direct_psoc", 7, "Direct", False),
])
def test_snapshot_label_identifies_transport_and_missing_upstream(
    qtbot, monkeypatch, backend, version, prefix, upstream_unavailable,
):
    panel, _worker = _home_hold_panel(qtbot, monkeypatch, backend)
    messages = []
    panel.status_changed.connect(messages.append)
    words = [0] * 125
    words[80] = version
    snapshot = DirectPsocSnapshot(
        words=tuple(words), ao_commands=(0, 0, 0, 0), received_monotonic_s=time.monotonic(),
    )

    panel._on_snapshot(snapshot)

    message = next(text for text in messages if "telemetry snapshot reached UI" in text)
    assert message.startswith(prefix)
    assert f"map version={version}" in message
    assert ("upstream PSoC telemetry unavailable" in message) is upstream_unavailable


@pytest.mark.parametrize("health", ["telemetry_unavailable", "telemetry_stale"])
def test_codesys_health_status_identifies_upstream_not_idle(qtbot, monkeypatch, health):
    panel, _worker = _home_hold_panel(qtbot, monkeypatch, "codesys")

    panel._on_drive_state(True, False, health)

    assert "OPC UA connected" in panel.command_status_label.text()
    assert "PSoC telemetry" in panel.drive_state_label.text()
    assert "Idle" not in panel.drive_state_label.text()
