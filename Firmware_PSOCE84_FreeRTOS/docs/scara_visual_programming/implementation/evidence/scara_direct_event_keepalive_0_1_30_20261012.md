# Direct PSoC event-driven candidate 0.1.30 — 2026-10-12

## Behavior

Studio uses a worker-thread Qt event loop, socket readiness and precise deadline timers. Partial sends/receives retain one pending request with strict TID/Unit/function/framing/session validation. Command/poll paths do not block awaiting responses; uncertain writes are not replayed.

Firmware IR81 bit5 advertises explicit Unit100 FC06 HR95 KA=0x4B41/KD=0x4B44 ownership. Full owner FC04 IR0/count121 renews only a live250ms lease. Expired reads never revive SAFE; KD never renews/clears SAFE. Unexpected close/SAFE requires explicit recovery/release. Old firmware retains HR48. Owner FC04 repeats at completion, actions first; unarmed/legacy cadence100ms. GUI redraw100ms preserves source timestamps. TCP_NODELAY/W5500 ND enabled for Modbus with SEND_OK order retained; no RTOS priority changes.

STOP preempts unsent continuations at ADU boundaries. Home CMD8/DONE/FC03/CMD10 correlation, stale feedback, fault precedence and legacy renewal reserves remain checked. Public Arm waits for handshake; reset echo says accepted/waiting DONE. Damaged DO1–8,11,14 stay blocked.

## Verification and artifacts

- Studio run_tests.ps1: **1020passed,1skipped in55.11s**, `tools/scara_studio/build_logs/packaging_tests_0_1_30_ship_20261012.log`. Synthetic loopback skip is Windows socket policy.
- Native runner: **8 C suites PASS**, including production app lease gate: `evidence/direct_event_keepalive_native_tests_ship_20261012.log`.
- All3 firmware cores Release build/sign/merge passed: `evidence/direct_event_keepalive_firmware_build_ship_20261012.log`. Earlier failed logs are superseded; test headers were moved outside target auto-discovery.
- Nuitka/MSVC AMD64 GUI build passed: `tools/scara_studio/build_logs/build_windows_20261012_170555.log`. Inno6.7.3 installer passed: `build_logs/build_installer_0_1_30_20261012.log`. PE machine0x8664/subsystem2.
- Exact standalone alive12seconds hidden/offscreen with isolated user folders/unrelated working directory; only owned process stopped. stdout/stderr empty; no isolated app log created. Startup evidence only.
- Independent Luna/xhigh Auditor **PASS_WITH_NOTES** after KD no-op, Home legacy reserve, deadline correlation, Arm confirmation/duplicate Arm and reset-ACK wording fixes. Target/latency limits remain.

| Artifact | Bytes | SHA256 |
| --- | ---: | --- |
| tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe |15824384|E0FE637A434F0DE5709EDA0C8C7F65C2A6ACBEE729E245C13BD63FA1615812A6|
| tools/scara_studio/deployment/SCARAStudio-Setup-0.1.30.exe |30525318|777BF59D260C15DBEB7795208B2C58A44DFA25EC79C3AB2039D64F11F2359B4E|
| evidence/scara_direct_event_keepalive_20261012_app_combined.hex |1056255|45A23D8CDAC8D1DF3BC87299F0B5C9B26F964B23E142B5F1FE98CBDBF89AEF1B|

Prior0.1.29 preserved: `tools/scara_studio/build_archives/deployment.previous_20261012_170555_8940_d8d28200`.
Production source hashes before/after packaging identical: service3EB454C55C3A3E1590D25D050BC3CFF4AA58512C384484F35F2684B26D05B146; UI809478C3DEC5C184A833B677C93EA713E457DD1E02D93BBC3404502D74AF27A8; transport941DF581AF1B561EC02B57418503EB7260D4FC8827794698C18E15634BA1471C.

Evidence **SOURCE/OFFLINE_TESTED/BUILD_VERIFIED/ARTIFACT_VERIFIED**. No target connection/read/write, flash, download, drive motion or installation performed. No field latency/Home guarantee claimed.

## Explicit candidate flash command — CMD (supplied, not executed)

Executable/scripts/project tcl and SMIF loader exist on this host. This selects archived candidate, independent of later make rebuilds.

```bat
cd /d D:\Senoir_Project\Firmware\Firmware_PSOCE84_FreeRTOS
"C:\Infineon\Tools\ModusToolboxProgtools-1.7\openocd\bin\openocd.exe" -s "C:/Infineon/Tools/ModusToolboxProgtools-1.7/openocd/scripts" -f "openocd.tcl" -c "program {D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/implementation/evidence/scara_direct_event_keepalive_20261012_app_combined.hex} verify reset exit"
```

Next user-controlled step: install0.1.30/program this HEX; confirm Arm log selects `FC04 connection-bound keepalive (250 ms lease)` and measure paired Studio/PSoC timing. Legacy text indicates missing capability. Physical testing remains user-controlled.
