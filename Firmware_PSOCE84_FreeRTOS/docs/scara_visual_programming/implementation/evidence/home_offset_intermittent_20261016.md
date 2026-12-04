# Intermittent HOME ALL — read-only investigation

Evidence date: 2026-10-16 Asia/Bangkok. No target connection, motion, flash, or software build performed for this investigation.

## Evidence inspected

- User attachment `6a8b7db7-5460-49fb-9e09-128bbb5f2feb/Pasted text.txt`: two HOME ALL requests; both CMD8 configuration reads complete for J1/J2/J3, then confirmation and dispatch. First ends in PSoC safety fault/disconnect; second ends at dispatch.
- Current local log `C:/Users/Acer/AppData/Local/SCARA Studio/SCARA Studio/scara_studio.log` captured by read-only inspection: first matching dispatch at 12:09:01.627; firmware safety fault received at 12:09:17.451 (15.824 s later), `state=4 fault=0x0002`. Studio disconnect at 12:09:17.463 follows fault receipt.
- Same local log: next dispatch 12:09:29.966; matching HOME OFFSET DONE at 12:09:51.367, sequence4, axis_mask0x07, reference_mask0x07 (21.401 s after GUI dispatch). Thus the user excerpt omits the later completion. Controller-correlated DONE is not independent physical-position verification.
- Rotated log `.1` contains another fault0x0002 at 11:59:46.115 after dispatch11:59:29.205 (16.910 s). No axis/RTU transaction identity in the safety closure entry.

## Interpretation and limits

`mks_motion_coordinator.c` defines RTU fault2, timeout4, invalid-command1. This event is firmware-reported RTU-class failure, followed by Studio's existing fail-closed disconnect; it is not evidence of a GUI configuration-cache wait or a generic output-lease expiry.

Fault2 covers several paths: failed/malformed downstream command ACK, HOME prime/backoff/offset handling, and stale selected feedback. Aggregate code does not establish which axis, register, phase or physical cause failed. At fault receipt the Studio log shows status ages J1=86ms/J2=63ms/J3=109ms and aggregate position age101ms; that does not identify the earlier firmware fault trigger or prove all sources were healthy then.

Nearby FC04 exchanges complete (typically62–94ms), but observations do not prove absence of a prior watchdog/network event or isolate electrical vs scheduling vs RTU parsing causes. Do not alter retries/timeouts, ignore fault2 or auto-repeat HOME on this evidence.

## Next discriminating evidence

PSoC serial log overlapping 12:09:01–12:09:18, especially `[MOTION-RTU]` TX/RX and complete `[MOTION-TRACE-BEGIN]`…`[MOTION-TRACE-END]`. Need event phase, axis/unit, transaction kind/register, result, response length/bytes, per-axis freshness and limit state. Existing firmware trace already instruments these; read it before adding duplicate logs.

No implementation change made for HOME during this investigation. Prior unbuilt INA numeric-rendering fix is unrelated and must not be attributed to this symptom.

## New capture: reference/coupling unavailable

Attachments `fc09a802-4eb7-4925-abc9-ffe147665d90` (Studio) and `e5adfaf1-aec4-4373-b8d2-407d9e2af4a9` (COM3). User's earlier requested capture now supplied; do not claim serial was not collected.

- Local Studio log dispatch12:17:48.350 at10RPM; FC16 exchanges at12:18:48.419/.472 and FC06 at.532, then FC04 TID897/0x0381 gets no MBAP header within1000ms, error12:18:49.534. Source default HOME total deadline60,000ms invokes STOP on expiry. Timing is consistent with a HOME deadline and subsequent stop/release path, but no explicit action-timeout/phase record proves the original physical stall. Do not conflate the1000ms read timeout with the250ms enabled output lease.
- Next dispatch12:19:28.173 at150RPM;12:19:38.139 firmware image reports state5 (STOPPING), fault0x0002; status ages79/56/32ms, aggregateposition70ms. This is RTU-class failure visible while stopping; whether original HOME ACK/feedback or stop handling created the bit is not identifiable from the aggregate image.
- Serial929lines:596SEND_OK lines,91MODBUS-TCP summaries,79DEEPCRAFT summaries; zero MOTION tags, zero motion trace header/end. Timing diagnostic drop counter rises to3694; this is loss of timing diagnostics, not proof of lost motion commands. No DEEPCRAFT collection (starts/polls0 in summaries).
- Serial finalADU741452, socket LISTEN741527, PLCWD expired741702 withclients0: for this finalsession, watchdog expiry follows socket return-to-listen. It cannot alone establish watchdog initiated the Home failure. Mapping to Studio uses matching final FC04 TID213/0x00D5 but no common timestamp anchor is present.
- `Reference/coupling state unavailable` is rendered when panel reference mask is None/invalid; worker disconnect explicitly sets it toNone. It is not a drive-origin fault or evidence of a changed compensation ratio. Do not retain/show old-session reference as confirmed to hide the message.
- Source trace is buffered and drains after terminal state subject to RTU/safety-idle gates, at500ms/record and up to176records (~88s plus gating). Earlier instruction to capture only3–5s afterfault is insufficient to guarantee a COMPLETE trace. Currentcapture does include ~11s ofpostdisconnectperiodics but no traceheader; running-firmware revision and drain path need verification before requiring another identical capture.

Evidence remains read-only/source analysis. No source safety changes, build, flash, serial access or robot operation performed for this report.

### Source defect in missing-trace diagnostics

Read-only reviewer identified `mks_motion_coordinator.c` malformed `TRANSACTION_COMMAND` response branch (~2255): it records RTU_MALFORMED, then finishes the trace only for MOVE_J or `home_offset_move_active()` (MOVING). HOME_OFFSET in SEEKING/ENABLING can set RTU fault and emergency stop without finishing its already-active trace, so `motion_trace_report_pending` stays false. This is a confirmed diagnostic hole, NOT proof of which malformed transaction occurred in this target capture. Trace drain is additionally behind background-poll scheduling and RTU/safety idle gates. Correct finalization and bounded draining need focused offline verification before a new diagnostic firmware is offered; do not ask the user to repeat the identical capture expecting guaranteed different evidence.

## Follow-up capture after diagnostic delivery

Attachments `68bca2ce-fde2-4cd2-9a7d-f3c5f4ad0eb1` (serial592lines) and `b8582d44-eee4-45f7-b1e2-a672bee19dee` (Studio121lines). Studio text includes older history, so do not count the repeated10RPM/TID897 record as a fresh reproduction.

- Read-only installed-file check: `C:/Program Files/SCARA Studio/SCARAStudio.exe`,18,334,720bytes, SHA256 `5FB14C1D4E881AE239870A254DF7C900C180E36E85C966FEB7E8429AA6CF85D5`, identical to verified0.1.45 portable launcher and different from0.1.46. No matching running process was found during inspection; this proves installed file identity, not every previously launched path. Do not claim new0.1.46 diagnostic execution from this capture.
- Local timestamped log:13:09:20.751dispatch then13:09:24.688state4/fault2. Next13:09:59.133dispatch then13:10:20.563matchingHOME OFFSET DONEseq4/mask7. Later read-config cancellations occur13:10:23.434 and13:10:36.224/.39.535/.42.678; HR112count4 FC03 timeout13:10:26.992, budget82ms/elapsed93ms. These are distinct from motion's RTU-class fault.
- Serial has one trace header,56trace rows,zero trace end andzero captured fault/timeout/interruption event. It ends while draining samples through trace age12016ms. UART lines are interleaved with GATEWAY_TIMING/DATALOG/DEEPCRAFT, including some field corruption; extract each tag carefully and do not interpret adjacency as causal ordering.
- Captured trace seq4cmd10mask7 targets(-54000,187000,650000),150RPM: enable and PRIME ACKs for all3 axes; FC10 offset ACKs all3,6–8ms. J1 initial offset remainednear0, bounded backoff retryACK atage4709ms, limit releasedage5005ms with actual-2139. J1 later reaches around-54018..-54019 (targeterror18..19counts), fresh feedback. This demonstrates progress for recorded J1 phase, not the uncaptured terminal outcome or movement of all axes. No collision or wiring cause inferred.
- Failed earlier attempt has no complete fault trace here; installed Studio is old and trace footer absent. Use delivered0.1.46 and retain trace untilEND before attributing a new candidate regression. Firmware boot marker is absent from this attachment, so exact flashed binary identity remains unverified.

No new source changes/build/target access in this follow-up review. Original diagnostic repair and artifacts remain documented in `home_trace_fix_20261016.md`.
