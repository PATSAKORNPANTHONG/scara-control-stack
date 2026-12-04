# RTU stability investigation — 1 November 2026

## Scope

Investigate intermittent loss of MKS drive feedback, including an outage where only one arbitrary Unit remains responsive. Preserve INA current acquisition, motion/STOP priority, reference/calibration, watchdogs, the 700 ms freshness contract, and the existing register map. Offline source/tests/build only; no board flash, serial-port access, drive reset, enable, motion, or output writes are authorized by this task.

## Preserved evidence

- User serial log: `C:/Users/Acer/.codex/attachments/6d9fbcf3-25b4-4e1a-b780-e6f779f60f4b/Pasted text.txt` (796 lines).
- Ten `MOTION-RTU-INVALID` records: Unit 1 = 2, Unit 2 = 6, Unit 3 = 2. All end at `quiet_gap`; eight have expected/actual lengths 7/6 and two 11/10. The initial bytes are damaged while the tails resemble the expected reply.
- No `PLC-WD` expiry appears in this log. Its last Modbus TCP summary has `stream_err=0 stale=0 safe_disc=0 rs485_rx_overflow=0`, with `rs485_tx_sync=83245` and `rs485_tx_irq=0`.
- `first_rx_ms` and `tx_ms` are software-observed times. They are not wire-level first-bit or final-stop-bit timestamps, so they do not prove an electrical collision or its exact timing.
- Before-edit source snapshots and the pre-build combined HEX are under `build_artifacts/rtu_turnaround_poll_20261101/`.
- Pre-build HEX SHA256: `D247831DB438B67F47DDB55F6221DE3EEF4D55634585635A0AC544682F4181BD`. This is the existing local artifact, not a claim about which HEX is on the board.

## Findings

1. The original UART driver queued a short frame, waited synchronously for TX completion with TX_DONE interrupts masked, and enabled TX_DONE only after that wait failed. A higher-priority task could preempt the synchronous waiter across physical TX completion, delaying DE release and receiver enable. A production-driver hardware mock reproduced the vulnerable ordering. The target log is consistent with lost leading response data but does not establish this as the sole physical cause.
2. Original automatic UART recovery starts only when all previously online axes are offline. One surviving Unit prevents recovery, directly explaining why that recovery branch does not run for the user's partial-outage symptom. Recovery rebuilds the PSoC UART/SCB, not the MKS firmware or its power supply.
3. Speed polling currently consumes a scan slot on nearly every scan; trace can bypass its throttle. Speed is not the health evidence for taking an axis online. Simply skipping speed requests would accelerate status/position reads into the freed slots, so true traffic reduction requires preserving a virtual skipped-slot delay.
4. INA current uses the independent I2C field scan with a 10 ms scheduling target. RTU RPM cadence can be reduced without changing that target. A scheduling target is not a measured per-channel sample rate.

## Work and ownership

| Task | Owner | State / dependency |
|---|---|---|
| UART turnaround production-driver mock and fix | rtu_transport_review | Complete; offline tested |
| RPM polling / bounded partial-outage recovery and regressions | rtu_poll_review | Complete; offline tested |
| Runner integration, artifact preservation, offline integration/build | Primary | Release build and HEX validation complete |
| Independent read-only review | rtu_stability_auditor | Integrated source/focused tests: PASS_WITH_NOTES; physical timing unverified |
| On-board A/B verification | User | Pending candidate; not performed here |

Baseline: native `rtu_timing`, `uart_timing`, `rtu`, and `motion` suites passed before changes.

## Delivered behavior

- TX_DONE is armed in a short FIFO/offset critical section before the optional synchronous wait. The stale event is cleared before enqueueing, preserving completion that happens during enqueue/refill. IRQ, synchronous wait, and task fallback claim DE release once. Completion does not clear received reply bytes. A caller entering with PRIMASK set keeps its mask and skips the synchronous wire wait.
- RPM attempts are capped to once per 250 ms per axis, including while trace capture is enabled. HOME limit-input and STOP status polls bypass this throttle. Skipped RPM slots consume the existing software inter-slot delay. This preserves the minimum slot timing, not the exact previous wall-clock scan interval or a guaranteed 4 Hz update rate.
- If any previously online axis becomes stale, a continuous one-second outage can trigger UART recovery in IDLE/DONE/FAULT with the RTU transport idle. Attempts have a five-second cooldown and a maximum of three per continuous outage. The attempt count resets only when every previously seen axis is online again. A drive never seen online is not added to this history automatically.
- Recovery reinitializes only PSoC UART/SCB; it never resets drives, changes baud, replays motion, re-enables drives, clears reference/calibration, or fabricates freshness. Active motion and STOP must resolve through existing safety paths before recovery.
- Recovery attempts and skipped reasons are queued for the existing deferred logger. Skip records have one global five-second rate cap, even if RTU_BUSY and COOLDOWN alternate every poll.
- INA current's 10 ms field-scan target, INA auxiliary 50 ms target, RTU baud, RTOS priorities, PLC watchdog, and 700 ms feedback freshness boundary are unchanged. No Studio or CODESYS project changes were made.

### Recovery diagnostics

Watch `[MOTION-BUS-RECOVERY]` for `event=BUS_RECOVERY_ATTEMPT` or `BUS_RECOVERY_SKIPPED`, with `online`, `ever`, `attempts`, and `result` / `skipped`.

- Axis masks: bit 0 = Unit 1, bit 1 = Unit 2, bit 2 = Unit 3. `ever=0x07 online=0x02` means all three were seen, but only Unit 2 is currently healthy.
- `result=OK` means local UART initialization succeeded, not that the missing MKS drives answered. Only subsequent valid, fresh status and position replies restore online bits.
- Skip reasons are `NOT_TERMINAL`, `RTU_BUSY`, `COOLDOWN`, or `ATTEMPT_LIMIT`. Logs may be delayed or dropped by a full diagnostic queue; `dropped` reports failed enqueue attempts.

## Verification and artifacts

The production UART mock failed against the old ordering and passed after the fix. Further red/green regressions cover an event cleared during initial enqueue and a synchronous wait attempted with caller interrupts masked. Coordinator red/green regressions cover speed throttling, partial outages, bounded recovery, active/STOP/pending-RTU exclusion, full-restoration reset, and alternating skip-reason log flooding.

Integrated native results: **15 of 18 suites passed**. Actual failed tests were retained and were not weakened:

| Suite | Failure | Scope evidence |
|---|---|---|
| telemetry | `test_telemetry_stream.c:121` expects schema 1; current publisher writes schema 2 | Suite compiles only the unchanged telemetry test/publisher |
| w5500_scheduler | `test_w5500_scheduler.c:696` expects first-step S_MODE_WAIT | White-box test includes unchanged W5500 manager, not UART/coordinator |
| live_lease | `test_gateway_app_live_lease.c:90` expects expiry at 250 ms; current configuration uses 500 ms | Suite's tested gateway-app gate/map/config are unchanged in this task |

These failures remain open baseline-contract issues; a clean full-system regression is **not claimed**. Passing suites include UART turnaround/timing, RTU/timing, motion, field I2C, codecs, map, payload tags, datalog tags, TCP streams, relay service/admission, communication fairness, and protocol.

Actual `make build CONFIG=Release` succeeded for CM33 secure, CM33 nonsecure, and CM55. The build log records recompilation of both changed production C files and linking of CM33 nonsecure. The newly combined HEX passed length/checksum verification for all 24,805 Intel HEX records. No firmware was flashed.

- Build log: `build_logs/rtu_stability_release_20261101.log`.
- Candidate: `build_artifacts/rtu_turnaround_poll_20261101/firmware_rtu_stability_Release.hex`.
- Candidate SHA256: `80d76d323d92d8710c50613b7040f0349a799ed2c701173ec862a5c8700589c3`.
- Current normal build output: `build/app_combined.hex` (same candidate at delivery).
- Manifest, before-edit source copies, pre-build HEX, and per-suite logs: `build_artifacts/rtu_turnaround_poll_20261101/`.
- Host mock measurement with 5 ms synthetic replies over 2.5 s: 324 idle transactions, 148 moving transactions (also 148 with trace), 10 speed reads per axis in each window. This is not a target-rate measurement.

Evidence: **OFFLINE_TESTED**, **BUILD_VERIFIED**, and Intel HEX artifact validation; **TARGET_UNVERIFIED**. Independent review passed with notes after fixing the masked-caller and diagnostic-rate-limit findings. Physical DE/RE timing and restoration of real missing drives remain to be tested.

## Required target check after offline verification

Compare the candidate with the preserved baseline at the same baud, cabling, supply, termination, and load. Capture startup plus an idle soak, then separately exercise an authorized motion/DO scenario. Compare per-Unit valid replies, invalid/empty-timeout counts, online mask, status/position ages, IRQ/synchronous release counters, and recovery records. A UART recovery must not replay actions, re-enable drives, fabricate fresh feedback, or restart a prior motion.

If a missing drive still cannot respond to an isolated known-good USB-RS485 master after PSoC is disconnected from the bus, investigate drive-side state, power integrity, termination/bias, transceiver wiring, or interference. Software logs alone cannot distinguish those failures conclusively. Do not introduce an undocumented broadcast reset.

To program the current built Release image manually, from `D:\Senoir_Project\Firmware\Firmware_PSOCE84_FreeRTOS` use `make program CONFIG=Release` in the user's working ModusToolbox environment. Programming is a separate user action; do not run it automatically from this report.
