# CODESYS monitor reconnect recovery — 0.1.54

## Report and cause

The user reproduced a grey central Connect button after the log reported `PLC monitor · disconnected` in CODESYS mode. Release 0.1.53 repaired Direct PSoC worker lifecycle but did not cover this persistent CODESYS dispatcher.

`SharedReadOnlyMonitorWorker` intentionally keeps its thread alive after `disconnect_extension()`. The central toolbar treated `monitor_worker.isRunning()` as an active connection. The thread therefore kept Connect disabled after the endpoint closed. Connection authorization must use endpoint ownership rather than the lifetime of an idle dispatcher thread.

## Work record

| Task | Owner | State |
| --- | --- | --- |
| Reproduce CODESYS endpoint disconnect and reconnect; scoped fix | executor_codesys_reconnect | RED reproduced grey Connect after endpoint close; GREEN persistent-worker regression passed |
| Integration/version/build | Senior | Complete; 0.1.54 standalone and installer built/hashed; isolated packaged startup passed; 102 focused tests passed |
| Independent read-only review | auditor_codesys_reconnect_054 | PASS_WITH_NOTES; no scoped correctness/safety blocker; full regression remains non-clean |

## Acceptance

- CODESYS Connect returns after explicit extension disconnect while its dispatcher remains alive; repeated reconnect reuses the dispatcher.
- Active/connecting/disconnecting endpoints continue excluding Direct PSoC ownership.
- No write gate is opened and no command is replayed by reconnect; unresolved sequence ownership remains closed.
- Retain 0.1.53 Direct worker lifecycle fixes.

## Evidence boundary

Final verification uses fake clients and monitors with real SharedReadOnlyMonitorWorker scheduling and hard-blocked sockets. No enable, robot motion, firmware flash or output-write action was issued. Full-suite limitations from 0.1.53 remain documented; do not claim a clean full regression without evidence.

During the initial test setup, the default editor mode remained Direct PSoC, so a toolbar click started the Direct connection path to 192.168.1.50:502, Unit 100, unintentionally. The test's window cleanup closed its worker. The log does not establish whether TCP connected; this must not be described as target verification or as zero attempted target access. No arm/motion/output command was requested. The user was informed. Corrected tests explicitly select CODESYS, use fake client factories, prohibit socket creation and do not invoke Direct Connect.

## Verification

- Existing monitor baseline: 60 passed in 5.74 s (`../../build_logs/codesys_reconnect_monitor_baseline_20261018.log`).
- Final reconnect, monitor, shell, Direct recovery, execution integration, packaging and runtime selection: **102 passed in 12.45 s** (`../../build_logs/codesys_reconnect_focused_final_20261018.log`).
- The new test clicks the actual central toolbar, disconnects extension while the real QThread persists, verifies Connect returns without manual refresh, reconnects through the same worker, checks legacy endpoint exclusion and closes the worker on window shutdown.
- Full stable regression: **1506 passed, 77 failed, 1 skipped, 1 collection error in 106.97 s** (`../../build_logs/codesys_reconnect_full_20261018.log`). Comparing exact FAILED test identities against 0.1.53's `reconnect_final_full_20261018.log` yields zero differences. The missing `HOME_CONFIG_BASE_HR` collection error remains. This is not a clean full-suite pass.

## Build delivery

Standalone and installer 0.1.54 are BUILD_VERIFIED / ARTIFACT_VERIFIED; exact logs, SHA-256, archive and smoke evidence are recorded in `../PACKAGING.md`. The packaged executable remained alive for 12 s with isolated user paths and empty output logs. Calibration matched source and all 71 selected build input hashes remained unchanged. The installer was not executed and no physical reconnect is claimed.
