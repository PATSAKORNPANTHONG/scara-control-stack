# SCARA Studio 0.1.28 Direct Home + Offset and drive-state visibility

## Scope and ownership

User reports Direct DO/Jog working and requests Home seeks limit then moves to offset, plus clear enable/disable/unavailable status. USER_REPORTED target behavior only. Service and UI Executors ran on gpt-6-luna/xhigh with disjoint source/test ownership; independent read-only Luna/xhigh Auditor reviewed actual final source. Senior owns version manifests, integration, build and this record. No agent connected to a target or issued output/motion commands.

## Implemented contract

- Direct PSoC → Drives: choose J1/J2/J3, Read Home Config, enter signed absolute encoder target and offset-move RPM, Home + Offset confirmation. Selected axis only; no automatic motion on read/refresh. Default target0 is an explicit operator target, not an inferred calibration.
- CMD8 mailbox FC16 HR96..111 uses matching sequence, command8 and DONE before deferred FC03 HR112..115. Holding masks are direction/valid/EndLimit/noLimit; FC04 IR112..115 diagnostics are separate. Cache ages from CMD8 publication, expires before10seconds, and is invalidated across STOP/reset/fault/session changes. Firmware retains the remapped-input reject gate. Host requires valid and noLimit off; EndLimit is displayed/preserved, not rewritten.
- CMD10 homes at the drive's stored homing speed, enables/primes, then moves to signed absolute encoder counts at caller RPM/acceleration. Default mailbox and host command deadline60seconds; watchdog remains250ms. This is a move command, not retained calibration or a persistent MKS offset write. Firmware unchanged.
- New commands reject terminal DONE at/after deadline and wrong identities. Fault wins over timeout. Timeout STOP remains correlated and issued once. Pending FC03 cannot run after CMD8 deadline or publish a cache when its read returns late; socket timeout is bounded to watchdog and command headroom. Legacy commands retain their previous deadline ordering.
- Per-axis table shows raw F1 hex, decoding only proven0x0001=Stopped. Separate enable command-state displays Enabled/Disabled only from matching command DONE; initial, stale, fault and reconnect states show Unknown with any previous value explicitly cached/stale. It does not claim a measured enabled bit. J1–J3 remain visible and initial unknown labels localize. DO damage restrictions remain intact.

## Verification

- Service focused final run28passed; UI focused50passed. Independent Auditor PASS_WITH_NOTES after re-auditing timeout/identity/fault/config fixes. Auditor reviewed tests but did not run them or perform hardware checks.
- Senior prescribed run_tests.ps1 final: **990passed,1skipped in31.64seconds**. Raw log tools/scara_studio/build_logs/packaging_tests_0_1_28_ship_20261012.log. Loopback test skipped when OS denies listener/client access.
- Earlier failed runs retained: packaging_tests_0_1_28_20261012.log (reset compatibility) and packaging_tests_0_1_28_final_20261012.log (axis-table geometry). Both issues fixed. Pre-last-audit regression packaging_tests_0_1_28_release_20261012.log passed986/1skip; final ship run is authoritative.
- Offline screenshots inspected at1280×800 (English/Thai) and1920×1080 Thai: direct_home_0_1_28_release_1280_en_20261012.png, direct_home_0_1_28_release_1280_th_20261012.png, direct_home_0_1_28_release_1920_th_20261012.png. Offscreen screenshots do not verify native Windows scaling.

## Windows package

- Version0.1.28 synchronized in pyproject/runtime/PKG-INFO/Inno/expected installer. Previous deployment preserved at tools/scara_studio/build_archives/deployment.previous_20261012_150922_34776_f6caa23c.
- build_windows.ps1 -ReplaceExistingOutput passed with Python3.11.9x64, Nuitka4.1.1, MSVC14.40.33807 HostX64/x64. Log build_logs/build_windows_20261012_150922.log; scan found no Traceback/PermissionError/FATAL/nested return_code/lock error.
- Standalone15,363,584bytes, AMD64 PE0x8664, GUI subsystem2. SHA256 AF2BCD3280715B704597F0F926BA1B5840CBDA54DE368E96754467D5B9F37A7D.
- Inno6.7.3 build_installer.ps1 Successful compile(19.531sec), raw log build_logs/build_installer_0_1_28_20261012.log. Existing deprecated x64 identifier warning non-fatal.
- SCARAStudio-Setup-0.1.28.exe30,430,938bytes, SHA256 D61D2AD036B7D3DFBE9808191CC94D8B99E239ADB9C9DF1691F823CB60E50354.
- Hidden isolated app-data startup from unrelated working directory stayed alive12seconds (PID39828, only this launched process stopped). Log build_logs/smoke_0_1_28_20261012.log. Build-host startup only; no installer execution, clean-host or hardware validation.

Evidence SOURCE / OFFLINE_TESTED / BUILD_VERIFIED. Target Home + Offset remains unverified. No physical output, PLC/PSoC access, drive enable/motion, flash/download or user installation performed.
