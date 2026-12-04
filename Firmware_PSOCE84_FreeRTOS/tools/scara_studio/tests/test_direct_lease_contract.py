from __future__ import annotations

import re
from pathlib import Path

from scara_studio.psoc_direct import (
    PLC_WATCHDOG_TIMEOUT_MS,
    PRE_POLL_HEARTBEAT_MAX_SNAPSHOT_AGE_MS,
)
from test_psoc_direct import make_service


def test_studio_watchdog_lease_matches_firmware_configuration():
    app_root = Path(__file__).resolve().parents[3]
    firmware_header = app_root / "proj_cm33_ns" / "config" / "gateway_config.h"
    header_text = firmware_header.read_text(encoding="utf-8")
    match = re.search(
        r"^\s*#define\s+GATEWAY_PLC_TIMEOUT_MS\s+\(?\s*(\d+)U?\s*\)?",
        header_text,
        re.MULTILINE,
    )

    assert match is not None, "Firmware PLC watchdog timeout macro was not found"
    firmware_timeout_ms = int(match.group(1))
    assert PLC_WATCHDOG_TIMEOUT_MS == firmware_timeout_ms


def test_cached_heartbeat_freshness_limit_stays_250ms_during_500ms_lease():
    service, _client, now = make_service()
    service.poll()
    service.arm()

    assert PLC_WATCHDOG_TIMEOUT_MS == 500
    assert PRE_POLL_HEARTBEAT_MAX_SNAPSHOT_AGE_MS == 250
    now[0] = 20.249
    assert service._cached_snapshot_allows_heartbeat(now[0])
    now[0] = 20.250
    assert not service._cached_snapshot_allows_heartbeat(now[0])
