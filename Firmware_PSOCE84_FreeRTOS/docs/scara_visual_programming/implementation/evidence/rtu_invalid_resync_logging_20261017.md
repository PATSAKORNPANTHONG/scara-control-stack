# RTU invalid/resync logging — 2026-10-17

## Change

- Firmware now emits `[MOTION-RTU-INVALID]` from both parser rejection paths that increment the Studio-visible `invalid_frame` counter: complete-length response rejected immediately, or nonempty invalid frame rejected after the RTU quiet-gap.
- Each event carries a monotonic RTU trace id, request owner/unit/function, parser stage, expected and actual response lengths, RX-length hint, unit/function match, CRC availability/result and values, accepted/valid flags, TX/first-RX/RX-span/service-gap timing, plus bounded request and received-byte previews.
- Recoverable valid suffixes continue to emit `[MOTION-RTU-RESYNC]`; they are distinguishable from invalid frames and do not increment the invalid-frame counter.
- Suppressed routine `SEND_OK` and `MODBUS_RX_GAP` serial lines. The in-memory records still pass through the diagnostic consumer. The full Modbus/DATALOG/RTOS periodic summary is printed every 10 seconds; safety/failure/system logs remain immediate.
- The capacity-8 queue prioritizes RTU invalid/resync, watchdog and transport-failure events over routine timing/summary records. Its drop counter remains visible as `timing_diag_dropped`; bursts consisting entirely of high-priority events can still fill it.

Example format (values below are placeholders):

```text
[MOTION-RTU-INVALID] ms=<tick> id=<id> owner=<n> unit=<n> fc=<n> stage=<complete|quiet_gap> expected=<n> actual=<n> rx_hint=<n> unit_ok=<0|1> fc_ok=<0|1> crc_have=<0|1> crc_ok=<0|1> crc_rx=<hex> crc_calc=<hex> valid=<0|1> accepted=<0|1> tx_ms=<n> first_rx_ms=<n> rx_span_ms=<n> max_gap_ms=<n> tx=<hex bytes> rx=<hex bytes>
[MOTION-RTU-RESYNC] ms=<tick> id=<id> unit=<n> fc=<n> raw_len=<n> prefix_bytes=<n> frame_len=<n> tx_len=<n> tx=<hex bytes> rx=<hex bytes>
```

RX preview is capped at the first 12 bytes, and the request preview at 20 bytes, to keep logging bounded. This captures normal short status replies and the beginning of longer frames; it is not a full-payload capture for long FC03/FC04 responses.

## Verification

- Release build command: `make build CONFIG=Release`.
- Build log: `rtu_invalid_resync_build_final_20261017.log` (CM33-S, CM33-NS, CM55 build plus signing, relocation, and combined-image validation completed).
- Candidate HEX: `../../build/firmware_candidates/gateway_rtu_invalid_resync_20261017.hex`.
- Size: 1,079,025 bytes.
- SHA-256: `3035BEA1894DEB559A42DB32E263FB69E2BE160D980E0562E00A66CC75D07673`.
- Evidence level: **BUILD_VERIFIED**. Firmware was not flashed and no live serial/RTU test was run; actual event output and capture completeness remain target-unverified.
