# STOP Path Audit

Updated: 2026-10-08 (Asia/Bangkok)

## Decision

Do not claim Visual endpoint opcode 11 is operational yet. A Modbus/CODESYS
STOP is not an emergency-stop circuit. A sequence-correlated PLC/Gateway monitor
is now staged in v41 source, but it has not been compiler-checked in a CODESYS
project or verified on target. Keep RUN/AUTO and all motion capabilities
disabled, and keep the boot/session commissioning gate FALSE. The existing
legacy STOP button remains available.

## Evidence

1. The legacy HMI maps GUI opcode 6 to `fbScara.StopAll := TRUE`. The controller
   maps that request to PSoC motion command 4 and gives STOP priority over
   normal moves and Reset.
2. The legacy controller previously consumed only the rising edge. If
   `CommandPending` was TRUE, `NewCommandReady` prevented the STOP write from
   entering the single Modbus mailbox; the FB then cleared the one-shot
   `StopAll` input. In that timing window the STOP edge could be lost.
3. Mitigation added to `Codesys_File/FB_SCARA_Controller.st`:
   latch the STOP request internally and clear it only when STOP command 4 is
   actually placed into `MotionImage` and marked pending. An isolated v40
   CODESYS Application build passed with 0 errors/0 warnings and three reload
   checks verified queueing, priority, and clearing only on issue. It has not
   been downloaded or run on a PLC.
4. v39 rejected valid opcodes 7–12 with reason 14 and contained hardcoded
   `StopConfirmed := TRUE`/`StopRequest := FALSE` placeholders. v41 source
   replaces those values for the STOP/session path. It allows opcode 11 only,
   keeps RUN/STEP/PAUSE/RESUME/RESET unsupported, sends one `LegacyStopPulse`,
   and wires the SessionGuard/arbiter STOP latch to a monitor result. The action
   adapter remains disabled, the sequencer start/dispatch inputs remain FALSE,
   and all capability bits remain zero.
5. The Gateway coordinator now keeps STOP in `STOPPING` until the RTU safety
   sequence reports success for all three drive Unit IDs and a new status read
   from each drive reports `STOPPED`. An incomplete/failing ACK mask raises an
   RTU fault; missing stopped feedback raises a timeout fault after 5 seconds.
   This is implemented in source and included in the CM33 firmware build. It
   has not been run against the hardware, so no physical-stop claim is made.
6. Gateway IR91..95 publishes per-axis status ages (91..93) and per-drive STOP
   write-ACK success/failure masks (94..95); IR96..113 publishes accepted
   sequence, state/fault, and per-axis statuses. The Unit-100 map remains 120
   WORDs. v41 source passes these arrays plus `fbScara.Sequence`,
   `Motion_Command[1]`, and `Motion_Commit` into `FB_RobotStopMonitor`. The
   monitor captures only a newly issued command-4 sequence, requires a matching
   Gateway sequence to report STOPPING before DONE, zero fault, ACK masks
   success=`0x07`/failure=0, all three axis statuses STOPPED, and each age under
   500 ms. A 7-second timeout or invalid terminal evidence is a failed /
   unconfirmed result and does not assert `StopConfirmed`. The actual v41
   project has not yet been built: multiple CODESYS processes were present, so
   only the task's own hidden process was stopped after confirming it created
   no native export/project; user windows were left open.

## Required work before Visual STOP can be enabled

- Build and reopen isolated v41 after the user saves/closes existing CODESYS
  work. Verify 0 errors/warnings and all PLC/monitor/bridge reload checks before
  treating the source as compiler-checked.
- Keep the STOP request ID pending until the matching monitor terminal pulse;
  test duplicate and overlapping STOP requests, busy reject, timeout and
  Gateway-fault results in source/model checks.
- Execute the added Gateway STOP regression scenarios with a host test runner,
  then separately verify the three-drive ACK/status sequence under supervised
  commissioning before treating Gateway `DONE` as measured physical evidence.
- Do not clear the arbiter/session STOP latch or report a confirmed stop until
  the defined controller contract is satisfied. Surface a rejected/unconfirmed
  result and direct the operator to the independent physical E-stop when
  transport or feedback fails.
- Keep existing legacy STOP usable regardless of visual-session state; do not
  couple the physical E-stop path to CODESYS, Modbus TCP, the GUI, or Deepcraft.
- Build only an isolated project version. No PLC login/download or robot test
  is authorized by this source review.

## Verification state

- Python source-contract test for the controller latch: added; targeted test
  passes.
- Gateway STOP logic and C regression source: compile cleanly with strict
  warnings; scenario tests cover missing drive ACK, a still-moving status,
  all-axis stopped confirmation, and timeout. The tests were syntax-checked but
  not executed because no native host C test runner is configured here.
- Full ModusToolbox `make build`: passed for the secure CM33, non-secure CM33,
  and CM55 subprojects with the IR91..95 status-age/STOP-ACK publisher; the
  CM33 non-secure object and firmware image were rebuilt. Process exit code 0.
  No programmer or live target connection was used.
- C regression cases assert that the STOP ACK masks, sequence, and fresh status
  ages are published. The test sources are present, but the host assertions
  have not been executed because no C host test compiler/runner is configured.
- v41 Python reference/source tests: **52 targeted protocol/runtime tests pass**;
  Ruff and `compileall` pass. The full Qt/UI suite could not be collected in the
  available Python because PySide6 is missing. These checks do not execute ST.
- v41 CODESYS build: pending. Existing CODESYS processes include a visible
  profile selector; the user-owned processes were not closed or stopped. No v41
  Device export, project, or build report was produced.
- CODESYS v40: fresh project created by native export/import from v39; only
  `FB_SCARA_Controller` changed. Application Build passed with 0 errors and 0
  warnings; save/reopen was clean and three STOP-latch checks passed. This is
  offline project evidence only, not IEC runtime or PLC verification.
- PLC execution, Modbus readback, RTU response behavior, and physical stopping:
  not tested.
