# 0.1.29 armed input refresh and Home gate fix

## Cause and changes

User reported INA updates in monitor mode but cached/stale after Arm, while Jog works and Home does not. The armed reader previously read only IR80..120 and retained the old overall frame timestamp and INA/I/O words. It now reads IR0..120 (121 words) in one FC04 request and updates every word receive timestamp and the overall timestamp from that response. Firmware source ages and quality are preserved; unavailable measurements are not replaced by zero.

AO command values retain their FC03 timestamp and remain labeled cached during armed FC04-only polls. Arm still requires a fresh valid AO mirror. The final Arm FC04 check validates cached AO age without falsely marking it freshly read. Armed Home no longer reuses the pre-Arm AO freshness prerequisite; motion/fault/map/axis/status/position freshness and correlated Home Config remain required. Watchdog remains 250 ms; protocol and damaged DO restrictions unchanged.

## Verification

- Service focused: 143 passed. UI focused: 51 passed, including fresh armed FC04 with aged cached AO allowing Home, and stale/unknown position blocking it.
- Stable integrated run: 991 passed, 1 skipped in 35.05 s. Log: tools/scara_studio/build_logs/packaging_tests_0_1_29_ship_20261012.log. Earlier integrated run overlapped the final rearm fixture edit and failed that old fixture; final stable rerun passed.
- Independent Luna/xhigh Auditor: PASS_WITH_NOTES, no blocking findings.
- Nuitka/MSVC standalone build passed: build_windows_20261012_153557.log. AMD64 PE 0x8664, GUI subsystem 2; 15,363,584 bytes; SHA256 3C14C7166A75785FE5BB3DD9D284C9CF8BE942CD03856B1F48EF5603753ECD5B.
- Inno installer build passed in 22.469 s: build_installer_0_1_29_20261012.log. Existing deprecated x64 identifier warning nonfatal.
- Installer: 30,430,894 bytes; SHA256 EE14EFCF6F1A5A636765B292BE7DEAF0C55722F85523B7DD254506370C1C9CBE.
- Isolated hidden offline packaged startup remained alive for 12 seconds: smoke_0_1_29_20261012.log. Previous deployment preserved at build_archives/deployment.previous_20261012_153557_39992_ea82bd5b.

Evidence: OFFLINE_TESTED and BUILD_VERIFIED. No target connection, live write, motion, firmware flash, PLC download, or installer installation performed. Physical INA refresh and Home remain TARGET_UNVERIFIED. The separately reported WinError 10054 remote close is not established as fixed by this change.
