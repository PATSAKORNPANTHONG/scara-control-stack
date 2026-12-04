# Direct Home + Offset All / signed feedback — 0.1.39 candidate

User clarifies one button should Home + Offset J1/J2/J3 in one operation, not three independent buttons. Screenshot shows J1 cached0 after negative Home offset while J2/J3 values display. Source panel rejects any position WORD0xFFFF; this rejects legitimate signed32 values such as-54000 (0xFFFF2D10). Fix must retain online/status/input/source-age validation; true RTU staleness remains unavailable, not fabricated.

Firmware source supports CMD10 mask0x07 and per-axis targets, but sends RTU requests per axis and does not guarantee synchronized starts/arrivals. CMD8 is single-axis only. CMD10 has no automatic configuration refresh and requires every axis config valid, younger10s, noLimit/remap disabled. Reading config cannot simply be bypassed without changing that logic. Studio can reuse current-session proven per-axis config with conservative9s age limit and automatically read missing entries before one groupCMD10.

Frozen service API: home_config_for_axis(axis) returns (masks4,axis,sequence,session) orNone; home_offset_all(targets3,rpm,accel,timeout_ms=60000) publishes one CMD10mask7 after allfreshconfigs and motion gates. UI worker owns cache signals and sequential config orchestration, confirmation includes all targets/sharedRPM. No double compensation of absoluteHome targets. Service referencesall onlymatchingterminalDONE; ACKnotDONE. Existing manualsingle-axis flow remains.

Owners: service executor psoc_direct.py/group tests; UI executor panel/signedfeedback/group paneltests; Senior contracts/version/evidence/build. No target, flash or firmware change performed.

## Final verification and delivery

- OFFLINE_TESTED: full regression `tools/scara_studio/build_logs/direct_home_all_0_1_39_full_20261013.log`: 1322 passed, 1 skipped in 41.25s. Existing synthetic loopback test skipped because host policy denies bind (WinError10013). Focused service tests177 passed; UI/event-order/signed/HomeALL90 passed.
- Independent Luna/xhigh read-only Auditor: PASS_WITH_NOTES, no blocking findings. Timeout STOP regression repeats advance while STOP is pending and proves one STOP; ACK cannot grant Home reference. Shared callbacks route ALL separately, and changes to targets/RPM/acceleration cancel a pending confirmation.
- Signed encoder values containing0xFFFF data words are decoded normally only with valid freshness/online/status gates. Unknown age0xFFFF remains unavailable. This fixes displayed negative J1 counts; true RTU staleness remains unresolved and target-unverified.
- Offline visual captures inspected: `home_all_039_1280x800.png`, `home_all_039_1920x1080.png`. ALL button visible at both sizes;1280 retains one outer scroll for lower details. Native DPI/clean-host installation not tested.
- BUILD_VERIFIED: standalone `build_windows_20261013_183538.log`, installer `installer_home_all_0_1_39_20261013.log` successful. Packaged offscreen startup in isolated settings/unrelated working directory alive12s, stdout/stderr empty. AMD64 GUI PE (8664/subsystem2), bundled calibration present, six frozen source hashes unchanged.
- Installer `SCARAStudio-Setup-0.1.39.exe`: 30,845,797 bytes; SHA256 `F57FF69C27741312A2E3354C1E6719AF93C6020BBD1E2583B2D4CE9FA451B38D`.
- Standalone `SCARAStudio.exe`: 17,412,096 bytes; SHA256 `2754E219BD72369841674634F4B0A4223171D6A2B726C9B69B11F3707ED56F60`.
- No installer execution, firmware build/flash, live Modbus write, motion or hardware test. One CMD10mask7 operation does not guarantee synchronized RTU drive starts/arrivals. Required config reads are automatic/reused, not bypassed.
