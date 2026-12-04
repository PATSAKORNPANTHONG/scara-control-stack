# Disconnect / reconnect recovery — 0.1.53

## Scope and root causes

1. An interrupted Direct sequence deliberately remains `unresolved`. The application also used its document lock to disable Connect, preventing a read-only recovery connection after the worker had exited. Connection availability must be independent of document/execution authorization.
2. Worker ownership previously depended on `isRunning()`. A disconnected worker could stop before its queued `finished` callback was processed. A new worker could then be created, and the old worker's callback could clear the new worker reference. Other queued signals also lacked origin checks.
3. Worker constructor/start exceptions left `_connection_starting` set. Failed startup now restores the connection UI if no worker runs; a possibly running worker retains ownership and receives the normal disconnect request until its matching `finished` arrives.

## Acceptance and safety

- Reconnect is available after the previous worker finishes cleanup, including unresolved sequences.
- No overlapping connection workers; callbacks from a retired worker cannot change its successor.
- Unresolved execution/document locks remain intact. Reconnect does not arm, replay commands, reset execution state, or authorize motion.
- STOP, disarm, watchdog, stale feedback and transport ownership behavior remain unchanged.

## Work record

| Task | Owner | State / evidence |
| --- | --- | --- |
| Shell connection gating | executor_reconnect_ui | Complete; RED 1 failed/1 passed, GREEN 2 passed; integration 25 passed |
| Worker lifecycle and stale callbacks | executor_reconnect_worker | Complete; four lifecycle tests plus STOP/watchdog/transport cleanup: 7 passed |
| Integration, version and packaging | Senior | Complete; 0.1.53 standalone and installer built, hashes recorded, isolated 12 s packaged startup passed; combined tests 41 passed |
| Independent read-only review | auditor_reconnect_053 | PASS_WITH_NOTES; scoped 6/6 passed; no blocking reconnect finding |

## Regression baseline

The unmodified full-suite collection is blocked by `tests/test_home_offset_all.py` importing missing `HOME_CONFIG_BASE_HR` from `scara_studio.psoc_direct`. Evidence: application-root `build_logs/reconnect_baseline_full_20261018.log`. This unrelated baseline failure is not repaired or suppressed by this change.

Broader regression with collection errors continued returned **1502 passed, 77 failed, 1 skipped, 1 collection error in 92.70 s** (`build_logs/reconnect_final_full_20261018.log`, application root). The earlier run loaded the panel before the lifecycle fix and imported version 0.1.52 while metadata was being synchronized; it had exactly the same 77 failure identities plus the intentional reconnect RED test and the transient version mismatch (`reconnect_integrated_full_20261018.log`). No new failure identity appears in the stable run. Remaining failures include older telemetry test doubles lacking `received_fresh`, Home timing/event expectations, and prior UI expectations. This is **not a full-suite pass**. Constructor/start-error cleanup and the real-QThread regression are verified separately after this checkpoint.

## Authority and evidence limit

Offline source, simulated Qt tests and packaging only. No controller connection, firmware flash, PLC download, enable, I/O write, or robot motion is authorized or performed by this task. Physical reconnect remains unverified.

Focused final log: application-root `build_logs/reconnect_focused_final_20261018.log`. A real QThread emits connection transitions over three repeated cycles; callbacks were confirmed on the panel's GUI thread. Controlled tests cover delayed finish, all old-worker event types, constructor failure, and partial-start failure. The combined check initially named a nonexistent `test_runtime.py`, resulting in no tests; the corrected run uses `test_packaged_runtime.py` and passed all 41 tests.

Independent audit note (LOW, existing lifecycle cleanup): finished workers remain QObject children of the panel until window destruction. Relay objects are deleted, but finished worker objects are not explicitly scheduled for deletion. This does not permit overlapping workers or stale callback mutation; bounded child-object cleanup is a separate follow-up. Broader regression failures were not independently validated against an exact original-source snapshot, so no clean full regression is claimed.

## Delivery

`deployment/SCARAStudio-Setup-0.1.53.exe` is BUILD_VERIFIED / ARTIFACT_VERIFIED. Version, SHA-256, build logs, archive location and smoke evidence are recorded in `../PACKAGING.md`. The installer was not executed and target behavior remains unverified.
