# Direct PSoC Home / Disarm candidate — 2026-10-12

Status: source and offline tests complete; Studio and firmware builds verified. Final independent audit recorded below. Target behavior remains unverified by the agent.

## Observations

- User-installed 0.1.30 reports Home configuration prerequisite, occasional unconfirmed Enable rejection, fault/lease closure and Disarm disconnect. Actual local Studio log was copied to `scara_studio_0_1_30_home_disarm_user_log_20261012.log` in this evidence directory.
- Two captured Disarm sequences show successful KD response, a subsequent FC04 response, then FC03 total-deadline timeout. Source inspection confirms SAFE closes every Modbus control socket 250ms after the last qualifying activity; exact KD intentionally does not renew it.
- Reference HMI automatically reads Home configuration before asking for confirmation and sending CMD10. Studio's previous UI required a separate manual read.
- Project Python3.11.9 uses a15.625ms monotonic source. This explains timing granularity but does not establish the cause of a particular late callback/response. No clock, lease duration or task-priority adjustment is part of this candidate.
- The supplied serial excerpt lacks periodic logger records. Existing captures show summaries at comparable request load; current priority starvation is not established.

## Intended fixes

- One Home + Offset click: selected-axis CMD8, matching DONE, FC03 configuration, session/axis/sequence and freshness validation, user confirmation, then existing CMD10. STOP, Disarm, Disconnect, fault/stale feedback or input changes cancel the pending UI chain. Manual Read Home Config never dispatches motion.
- Jog UI requires selected-axis command-confirmed Enable and fresh feedback, matching existing service rules.
- Pre-clear watchdog/fault diagnostics retain pending request identity and timing evidence; absent measurements remain unavailable. Expired responses never refresh a lease.
- Firmware retains only the exact generation of an explicitly released monitor during SAFE, strictly read-only. Queued writes, malformed/partial frames, bridge work or staged pre-SAFE read responses close it. The SAFE image must be applied before reads continue. Other clients and watchdog250ms behavior are preserved.

## Verification and delivery

- Studio prescribed regression: **1034 passed,1 skipped in33.26s**, `tools/scara_studio/build_logs/packaging_tests_0_1_31_ship_20261012.log`. Initial caplog order dependency is preserved in `packaging_tests_0_1_31_probe_logging_20261012.log`; fixed with a test-local monkeypatch that restores prior logger state. No production logging configuration weakened.
- Native C runner: **8 suites PASS**, `home_disarm_native_tests_ship_20261012.log`. Cases include read-only SAFE monitoring, queued-write and pre-boundary partial/KA rejection, post-boundary TCP fragmentation, staged/inflight FC04 closure, exact KD echo, generation change, SAFE-applied gating, denied/successful explicit KA and orphan KD.
- Firmware actual Release compiler: all3 cores build complete/toolchainPASS, `home_disarm_firmware_build_ship_20261012.log`. No RTOS/logger priority changes.
- Nuitka4.1.1/MSVC AMD64 GUI build passed, `tools/scara_studio/build_logs/build_windows_20261012_224725.log`; Inno6.7.3 installer passed, `build_installer_0_1_31_20261012.log`. Packaged EXE subsystem2/machine0x8664, isolated hidden/offscreen startup alive12seconds, stdout/stderr empty. Previous deployment preserved at `build_archives/deployment.previous_20261012_224725_37084_71fb4ea7`.
- Independent Luna/xhigh Auditor: **PASS_WITH_NOTES**, reviewed actual source and the new logs; no remaining blocking correctness/safety finding. Source findings addressed include automatic Home config-session assignment, removal of unknown-session fallback, post-SAFE fragment reassembly and complete-KA rejection before SAFE application. Notes: hardware behavior remains unverified.

### Artifacts

| Artifact | Bytes | SHA256 |
|---|---:|---|
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.31.exe` |30545586|`1A7A4B6A3D3321F2BC20B0DFA0E211E7BF79E9AD29B8D352013500E9CEC28BB4`|
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` |15915520|`D0CC8F2B7936AE0689AFB33BB09EBD0C5EBE628304293C1740D0B17BACF04C01`|
| `scara_home_disarm_20261012_app_combined.hex` (this evidence directory) |1059810|`C372782D59BAF8F3298E7383946B283439F0390989D8A1BD7EFAB5DDC0997208`|

Frozen production source SHA256: service `8E4EE696DA2C4A274A4682EA4A3F54D35F336FC49D92FA235DB7C393E3463C84`; panel `20B2A84A782ADB48F7533A5E067B96D7E5EDAC97FBB631053B44D9E6C970FB89`; Modbus server `105C44F2B7681F3D100984EECF59AF6C8A5BA93B93835DA62A97366996A6D3E9`.

### Exact candidate flash command (CMD; user-operated)

```bat
cd /d D:\Senoir_Project\Firmware\Firmware_PSOCE84_FreeRTOS
"C:\Infineon\Tools\ModusToolboxProgtools-1.7\openocd\bin\openocd.exe" ^
  -s "C:/Infineon/Tools/ModusToolboxProgtools-1.7/openocd/scripts" ^
  -f "openocd.tcl" ^
  -c "program {D:/Senoir_Project/Firmware/Firmware_PSOCE84_FreeRTOS/docs/scara_visual_programming/implementation/evidence/scara_home_disarm_20261012_app_combined.hex} verify reset exit"
```

All work is offline. No target connection, firmware flash, PLC download, drive enable, motion or DO/AO write was performed. Existing user-reported hardware behavior is not agent-run target evidence. Intermittent expiry/fault and serial logger silence remain unlocalized; the new pre-close diagnostic retains the evidence needed for the next paired capture.
