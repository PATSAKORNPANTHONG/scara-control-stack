# Feedback-age publication and logger fairness follow-up

## User evidence

Studio attachment: `4ba96804-cc2a-4bb6-bd86-6dc400e4aeaf/Pasted text.txt`.
Firmware UART reports two startup periodic summaries, then only W5500 socket
events after link-up. This is not proof that UART stopped or the RTOS froze.

Move XY failure: local snapshot age0ms; all position-word receipt ages0ms;
J1/J2 status ages36/13ms, statuses1; online mask0x07; accepted sequence5,
state2, fault0, active command1; matching host motion identity. Global position
age IR120 is unavailable. A separate FC04 request exceeded the 250ms lease
(lease266ms, request203ms). That transport delay is not proven to share a cause.

## Source diagnosis

1. `accept_new_command()` clears `fresh_position_mask` for post-command DONE
   qualification. Publication incorrectly also uses that mask to decide whether
   retained position samples have an age. Recent valid samples can therefore
   publish unavailable immediately after command acceptance, although
   `poll_valid_mask` and source timestamps still show all axes online. IR120
   aggregates all three published position ages, so this affects Move XY too.
2. Periodic summary enqueue has no post-link suppression. Its UART formatting,
   DATALOG and RTOS-DATALOG reporting are all handled by the logger at priority3,
   below communication at4. SPI completion notifications can be consumed without
   blocking, leaving communication continuously ready and starving the logger.
   This is a source-level scheduling risk consistent with the log, not measured
   proof of the exact scheduling history on the target.

## Frozen implementation scope

- Coordinator age publication uses true position/status-valid bits and timestamps;
  500ms stale/unavailable semantics remain. Post-dispatch `fresh_position_mask`
  reset and DONE qualification remain separate and unchanged.
- Communication fairness grants a bounded one-tick lower-priority opportunity
  after a capped notification-success streak. No per-packet100ms wait, priority
  escalation, watchdog extension or register/map-version change.
- Startup DIAG includes `revision=feedback-age-v2/logger-fairness-v1` so the
  flashed candidate can be identified from UART.
- No Studio source or installer change; use existing Studio0.1.44.

## Verification and candidate

- OFFLINE_TESTED: final strict native GCC regression **10 suites passed**,
  including new fairness test, coordinator, map, streams and watchdog tests.
  `feedback_age_logger_native_final_20261015.log`.
- Both position and status transient-unavailable cases reproduced with failing
  assertions before their respective corrections. Status RED transcript:
  `feedback_age_logger_status_red_20261015.log`; position RED:
  `tmp/ir120_age_20261015_142232/red_native_motion.log`; position GREEN:
  `tmp/ir120_age_20261015_142232/final_native_motion_transcript.txt`. An intermediate
  fixture cleared only the completion bit to model an unavailable measurement;
  it was corrected to clear the actual position-valid bit, with its failed
  checkpoint retained in `green_native_motion.log` in the same directory.
- Post-command masks still clear, and DONE still requires post-dispatch
  position/status samples. Invalid measurement bits and age>=500ms still
  publish unavailable. No fabricated zeros or renewed source timestamps.
- Fairness helper requests one tick after24 successful notification waits,
  including completion notifications that were already pending. Timeout and
  explicit idle delay reset the streak. It does not assume a tick change proves
  the task blocked, and does not add a delay after each SPI transfer.
- BUILD_VERIFIED: final three-core Release build exit0; sign, relocation and
  merge passed. `feedback_age_logger_release_final_20261015.log`. Initial build
  recompiling RTOS exposed an existing `op_len` printf format warning; it is
  recorded in `feedback_age_logger_release_20261015.log`, not silently hidden.
- ARTIFACT_VERIFIED: all Intel HEX record checksums and all three core byte
  maps match the combined candidate; revision string verified in CM33 binary.
  Manifest: `feedback_age_logger_firmware_verification_v2_20261015.json`.
- Deliver only `scara_feedback_age_logger_v2_20261015_app_combined.hex`,
  1062150bytes, SHA256
  `30a5330b33a80ed4f523aa21038b9d4d0b12e4bd437cea725fb2b94a055b2c44`.
  Current `build/app_combined.hex` is identical. Earlier non-v2 candidate is
  retained as superseded evidence, not the delivery artifact.
- Independent v2 source/artifact audit **PASS_WITH_NOTES**: manifest hash/size
  match, current build HEX is byte-identical. UART retarget serialization and
  actual logger recovery remain target-unverified; existing format warning is
  retained as a non-blocking note. No probe, serial, flash, drive enable, motion
  or live I/O operation performed by the agents. Target log recovery and actual
  Move XY execution remain unverified; the separate266ms lease expiry is not
  declared fixed by the publication-age correction.

## Target readback to distinguish this image

Boot output must contain `revision=feedback-age-v2/logger-fairness-v1`.
Use Studio0.1.44. Observe one-second summaries after Ethernet link-up and collect
the first Move XY failure/readback, if any. No automatic motion replay/retry was
added. Native tests are not a measurement of real FreeRTOS CPU/UART scheduling.
