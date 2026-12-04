# SCARA Studio 0.1.27 damaged DO command disable

User requested disabling DO1–DO8, DO11 and DO14 and displaying damaged/uncommandable status. Damage classification is USER_REPORTED, not measured hardware telemetry.

## Implementation and audit

- Service Executor owns psoc_direct.py/test_psoc_direct.py: zero-based disabled set {0,1,2,3,4,5,6,7,10,13}; write_do rejects before armed checks/heartbeat/coil writes. 32 focused tests passed, covering both values on blocked and remaining channels.
- UI Executor owns psoc_direct_panel.py/test_psoc_direct_panel.py: localized status, persistent button gates, handler rejection before token/queue/state mutation. 39 focused tests passed.
- Senior synchronized five version manifests to0.1.27, ran full regression, inspected screenshots and built package.
- Independent Luna/xhigh Auditor: PASS_WITH_NOTES. Source checks confirm exact channels and preserved telemetry/STOP/reset/disarm. Additional explicit disconnect/reconnect test was suggested; source reconnect gate was reviewed without finding a failure. Auditor did not execute tests or access target.

## Verification

- run_tests.ps1:959 passed,1 skipped in34.05s. The skipped synthetic loopback case is OS-restricted. Raw log: tools/scara_studio/build_logs/packaging_tests_0_1_27_20261012.log.
- Offscreen screenshots inspected: disabled_do_0_1_27_1280_20261012.png and disabled_do_0_1_27_1920_20261012.png. Native Windows DPI validation was not performed.
- build_windows.ps1 -ReplaceExistingOutput: passed, log build_windows_20261012_141331.log. Existing deployment archived at deployment.previous_20261012_141331_40760_4e51895d. Log scan found no Traceback/PermissionError/FATAL/nested return_code/lock error.
- build_installer.ps1: Inno6.7.3 Successful compile(22.547sec), full log build_installer_0_1_27_20261012.log. Existing deprecated x64 architecture warning only.
- Standalone:15,232,000bytes, AMD64 machine0x8664, Windows GUI subsystem2. SHA256 E141AD39C87DCA906C056457F388E22B129FDC865E24F1B013098B32A365668F.
- Installer:30,401,271bytes. SHA256 122519165FB887B7B5A07623FE3450FE07C99EED532C42BCF1738C47AA71785E.
- Isolated app-data hidden startup from unrelated working directory stayed alive12seconds; only the launched process PID40588 was stopped. Log smoke_0_1_27_20261012.log. Build-host startup only.

Evidence levels: SOURCE / OFFLINE_TESTED / BUILD_VERIFIED. No target command, physical OFF write, network connection, installation, flash, motion or PLC download occurred. Hardware state and other command producers are unaffected by this Studio Direct PSoC command block.
