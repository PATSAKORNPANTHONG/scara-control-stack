# SCARA Visual Programming — Proposed Data and Runtime Contract

Status: **Proposed v1 protocol contract; a matching local implementation exists, but it is not commissioned.** The v56 retained-settings CODESYS candidate maps 376 holding WORDs and 11,650 input WORDs, including the event journal and 66-WORD coherent settings snapshot. Its offline build report records 0 compile errors/warnings, 0 additional-check errors, clean save/reopen assertions, and a 14,146,625-byte native Device export. Settings capability bit6 is false by default and motion Enable/Dispatch remain closed. This is offline artifact evidence only: deployed/running project identity, live target mapping/readback, runtime timing, and restart durability remain unverified. Keep target capabilities and dispatch gated until the required target checks pass.

The exact register ranges below are reserved by this design. If the installed CODESYS server library cannot expose the required contiguous images, stop at the transport integration boundary, document the measured limitation, and revise this contract/version together. Do not silently truncate arrays or map the new protocol onto occupied legacy words.

## 1. Compatibility and connection

Keep the legacy host/port/unit configuration unchanged: `127.0.0.1:1502`, Unit ID `1`, holding offsets `0..31`, and input offsets `0..111`. The visual-program extension uses a second local CODESYS Modbus TCP server on `127.0.0.1:1503`, Unit ID `255` (`0xFF`); the new application connects to this endpoint. CODESYS documents `0xFF` as the Unit Identifier to use for direct Modbus/TCP requests. The separate visual extension does not change the legacy operator HMI or map.

Proposed expanded server images:

- Holding/output image: at least 376 WORDs, offsets `0..375`.
- Input/status image: at least 320 WORDs for the v1 control/profile/runtime windows. A server that advertises the read-only event journal defined in §7.1 must expose 11,584 WORDs, offsets `0..11583`. A server that also advertises the retained-parameter capability in §10.2 must expose 11,650 WORDs, offsets `0..11649`.
- Read discrete/coil support is not required for the extension; existing I/O remains available through legacy status/controller services.

The extension server must allocate backing arrays with exactly matching configured lengths and verify the actual exposed ranges after build. Use a separate FB-backed server instance rather than enlarging the device-tree server: the v15 experiment changed the configured assembly-size parameters but CODESYS kept the generated I/O channels at 10 WORDs, so that approach is not trusted. A client should attempt the capability window and report “visual-programming extension unavailable” on exception/version mismatch. It may still offer legacy manual HMI functions if their own compatibility checks pass.

For the separate PSoC Unit-100 Gateway map (not the port-1503 extension map), preserve all legacy offsets IR0..IR119 and publish the previously unused IR91..IR95 as STOP feedback: IR91/92/93 are J1/J2/J3 status sample age in milliseconds (`65535` means unavailable/stale; only `0..499 ms` is fresh); IR94 is the 3-bit per-drive STOP write-ACK success mask; IR95 is the 3-bit STOP write-ACK failure mask. Bits 0..2 correspond to Unit IDs 1..3. IR120 appends the worst encoder-position sample age across J1/J2/J3 (`65535` if any axis age is unavailable; otherwise the maximum age). Map v7 appends the four verified Home Config masks at IR121..IR124, yielding 125 input WORDs with no existing offset shifts. A single FC04 read of IR0..IR124 uses the Modbus maximum quantity of 125 WORDs. Existing clients that request only IR0..IR119 remain compatible. Studio consumes Home Config from this same correlated CMD8 DONE snapshot instead of issuing a second armed FC03 request. TLM1 schema 1 deliberately remains fixed through IR120 to fit its 512-byte W5500 buffer. This telemetry is needed for PLC-side sequence-correlated STOP completion and for refusing to publish a current FK pose from stale position data. STOP may only be considered terminal when the PLC also confirms its dispatched sequence matches IR96, Gateway state is DONE (`3`) with no fault, success mask is `0x07`, failure mask is zero, and all three axis status values are STOPPED (`1`) with fresh ages. Do not infer physical stop from ACK masks alone.

The same legacy map reports the 16-channel DI sample quality at IR71 and sample age in milliseconds at IR90 (`65535` means unknown/stale). Quality bit0 means valid and bit3 means stale; DI has no calibration flag. A successful MCP23017 read updates the DI image, sets valid quality, and resets age to zero; a failed read clears valid quality, sets stale, and marks age unknown. `WAIT_DI` may use a DI bit only when quality is valid, not stale, and age is below 500 ms (`0..499`). I2C expander readiness (IR79 bit0) is initialization state, not sample freshness. These fields use existing source-7 status/age slots. IR120 remains the position-age extension; IR121..IR124 are the map-v7 Home Config snapshot.

For legacy AI/INA telemetry, combine each channel's status word with its source-age word. A sample is stale when the explicit stale bit is set, the age is `65535` (unknown), or age is at least 500 ms, even if the valid/calibrated bits remain set. Only ages `0..499` ms satisfy the same strict freshness boundary used by the PLC-side health checks. The read-only view may keep the numeric value visible for diagnosis, but must label it stale and omit it from any “valid current” trend series.

| Area | Function | Zero-based offsets | Count | Purpose |
| --- | --- | --- | --- | --- |
| Holding | FC16 | 0–31 | 32 | Existing single-command mailbox |
| Input | FC04 | 0–111 | 112 | Existing v2 robot/I/O telemetry |
| Holding | FC16 | 128–159 | 32 | Extension control request and commit token |
| Input | FC04 | 128–159 | 32 | Capabilities/session/upload request result |
| Holding | FC16 | 160–217 | 58 | Candidate retained-parameter bank; used only by settings PREPARE |
| Holding | FC16 | 256–375 | 120 | Upload chunk staging window |
| Input | FC04 | 256–319 | 64 | Coherent program/runtime/pose snapshot |
| Input | FC04 | 226–249 | 24 | Optional coherent read-only event-journal header |
| Input | FC04 | 320–11583 | 11,264 | Optional 512-entry read-only event journal (22 WORDs per entry) |
| Input | FC04 | 11584–11649 | 66 | Optional coherent retained-parameter snapshot (§10.2) |

FC16 chunk count 120 and FC04 runtime count 64 remain within normal Modbus per-request word limits. A whole program is not transmitted in a single request.

## 2. Numeric conventions and identities

- Every WORD is unsigned 16-bit, transmitted big-endian.
- U32 and signed DINT use high WORD first. Signed values use two's-complement.
- Coordinates in the extension are signed micrometres; document/UI values are millimetres.
- CRC is IEEE CRC-32 as returned by `zlib.crc32(bytes) & 0xffffffff`, with no application-specific XOR. Bytes are the big-endian serialization of the specified WORDs.
- CRC/fingerprints detect accidental mismatch; they provide no authentication.
- `boot_id`: PLC startup generation, changes on every application start, with a verified non-repeating implementation.
- `session_id`: nonzero U32 generated by the client, accepted by HELLO and leased by the PLC. It is a command-ownership token, not user authentication.
- `request_id`: nonzero monotonic U32 within a session; identifies protocol operations and their results.
- `upload_id`: nonzero U32 for one staging transfer or retained-parameter transaction.
- `run_id`: nonzero U32 identifying an execution. A fresh RUN uses a fresh ID; STEP/RESUME/STOP identify the same existing run.
- `program_revision`: execution-relevant source revision, checked with the program CRC.
- `action_id`: PLC-generated U32 for one executed instruction occurrence. It must not be equated to the 16-bit legacy/gateway sequence.

Before wrapping request/run/action IDs, renew the session or advance a generation. Never let rollover make an old result appear current.

## 3. Control request layout

Offsets are relative to holding register 128:

| WORD index | Meaning |
| --- | --- |
| 0 | Magic `0x5356` |
| 1 | Extension version `1` |
| 2 | Operation code |
| 3 | Flags; zero in v1 |
| 4–5 | Request ID U32 |
| 6–7 | Session ID U32 |
| 8–9 | Expected boot ID U32; zero only for HELLO |
| 10–11 | Upload ID U32; settings transaction ID for opcodes 14–16 |
| 12–13 | Run ID U32; zero when not applicable |
| 14–15 | Program revision U32; base settings fingerprint for opcodes 14–16 |
| 16–17 | Total compiled-image WORD count U32; 58 for opcode 14, zero for opcodes 15–16 |
| 18–19 | Whole-image CRC32; candidate settings CRC for opcodes 14–16 |
| 20–21 | Chunk index U32, starting at zero |
| 22 | Chunk valid-word count, 1–120 |
| 23 | Reserved zero |
| 24–25 | CRC32 of valid chunk words |
| 26 | Parameter; start-PC must be zero in v1, settings encoding version `1` for opcodes 14–16 |
| 27 | Reserved zero |
| 28–29 | CRC32 of request WORDs 0–27 |
| 30 | Reserved zero |
| 31 | Nonzero 16-bit transport commit token |

Fields not used by an operation must be zero. A RUN supplies revision and active-image CRC even though no upload ID is required. It always begins at PC 0.

### Request publication order

1. For CHUNK, write valid chunk WORDs to holding 256 onward.
2. For PREPARE_SETTINGS, write the complete 58-WORD candidate to holding 160–217 first.
3. Write request WORDs 0–30 to holding 128–158.
4. Write holding 159 last, using FC16 count 1 with a fresh token.
5. PLC copies the header, applicable chunk, or candidate into private local storage, verifies CRC/token stability and bounds, and processes the request once.
6. Client waits for the matching session/request response before changing the header, chunk window, or candidate window.

FC16 success confirms transport write, not application acceptance. The PLC must not interpret a partially received/stale header. A single producer/session, final commit token, private snapshot, and CRC validation are all required. Document the CODESYS communication-task/PLC-task synchronization used for image access.

### Operation codes

| Code | Operation | Behavior |
| --- | --- | --- |
| 1 | HELLO | Negotiate capabilities and acquire session; refuse replacing an active lease |
| 2 | HEARTBEAT | Renew session lease; no robot operation |
| 3 | BEGIN_UPLOAD | Create staging state for upload ID/length/revision/CRC |
| 4 | UPLOAD_CHUNK | Validate and copy one contiguous chunk |
| 5 | COMMIT_UPLOAD | Validate complete image/binding and atomically select active program |
| 6 | CANCEL_UPLOAD | Discard staging data; active program unchanged |
| 7 | RUN | Start active program at PC 0 using a new run ID |
| 8 | STEP | Start at PC 0 or execute next instruction of the same paused run |
| 9 | PAUSE | Request pause at next instruction boundary |
| 10 | RESUME | Continue the paused run |
| 11 | STOP | Inhibit dispatch and request stop for the current run |
| 12 | RESET_RUN | Reset terminal program state after prerequisites are rechecked |
| 13 | RELEASE_SESSION | Release only when no active run/action requires ownership |
| 14 | PREPARE_SETTINGS | Validate and privately snapshot one 58-WORD retained-parameter candidate; no live setting changes |
| 15 | COMMIT_SETTINGS | Atomically apply the matching prepared candidate to the declared retained settings only |
| 16 | CANCEL_SETTINGS | Discard the matching private candidate; no live setting changes |

Settings request fields are exact: opcodes 14 and 15 require a nonzero transaction ID in WORDs 10–11, the base settings fingerprint in WORDs 14–15, candidate length `58` for PREPARE and `0` for COMMIT, candidate CRC32 in WORDs 18–19, zero chunk fields, and encoding version `1` in WORD 26. CANCEL uses the same transaction ID, base fingerprint, candidate CRC, and encoding version, with length and chunk fields zero. All other operation-inapplicable fields are zero. The CRC covers only the candidate's exact 58-WORD scope; it may legitimately be zero.

Before any settings transaction, the client must hold fresh individually coherent control, runtime, and settings frames with the same boot identity and active program revision/CRC; the control/runtime calibration and tool fingerprints must also agree. Frame-local seqlock generations are validated independently, not compared across windows. The calibration fingerprint must agree with the canonical settings payload. The program must be quiescent (`EMPTY`, `READY`, `DONE`, or `ABORTED`), the owner must be `NONE`, the controller fault must be clear, the PLC session must be inactive before HELLO, and no STOP, home, or legacy command may be pending. HELLO and each PREPARE/COMMIT/CANCEL/RELEASE result must be correlated by boot, session, and request ID. HEARTBEAT renews the 1,000 ms session lease during the transaction.

PREPARE requires capability bit6 and checks the fresh settings CRC against the base fingerprint, candidate CRC and canonical schema, parameter domains, and transaction ID. It copies the candidate to a private PLC bank and changes no active/retained setting. COMMIT accepts only the exact prepared identity, then rechecks session/lease, STOP, fault, owner, and quiescent controller state at the atomic apply point. The controller updates only the fields represented by the 58-WORD candidate; it must not use the general Visu staging bank or alter timeout, home speeds, targets, saved points, or other retained settings. The controller reports an applied/rejected result keyed to the transaction ID and request ID. A STOP or lease expiry before the apply point cancels with no settings change; after the apply point, success stays latched and cannot be relabeled rejected. CANCEL, boot change, session release, or lease expiry before apply discards the private bank. Duplicate requests with identical content are idempotent; altered duplicates fail.

The public mailbox is single-result: an operator STOP or a newer public non-heartbeat request can supersede the visible COMMIT result. Keep the internal keyed settings outcome and transaction echo latched independently so STOP priority is never delayed. If the client observes that the COMMIT request/result was superseded after publication, it must treat the outcome as uncertain, never replay COMMIT, and reconcile by reading a coherent settings snapshot against the exact candidate and CRC. Release the session only after reconciliation and a fresh idle/owner-NONE check; a non-matching readback is not proof that COMMIT failed if identity or coherence changed.

After a successful COMMIT, the client waits for the correlated terminal result and then reads a coherent settings snapshot. It confirms the boot identity and exact candidate WORDs/CRC before releasing the session. A timeout after a published PREPARE, COMMIT, or RELEASE is uncertain: do not resend it. Reconnect read-only and reconcile the settings snapshot and session state. A matching snapshot proves the runtime values changed, not nonvolatile durability. Copying to CODESYS `VAR RETAIN` is a source/build fact; restart or power-loss persistence remains TARGET_VERIFIED only after the exact target's restart test.

STOP is also reachable through the existing opcode 6 path, regardless of Auto ownership. Route it through the arbiter. Do not make an extension-session mismatch prevent the operator's existing Stop request from reaching the controller.

For the visual opcode 11 path, distinguish request acceptance from confirmed
stop. The PLC emits one edge to the legacy controller, captures only a newly
issued mailbox opcode 4 sequence, and waits for Unit-100 IR96 to match that
sequence. It must first observe Gateway state `STOPPING` (5), then `DONE` (3)
with fault zero, IR94 success mask `0x07`, IR95 failure mask zero, all three
axis status words equal to `STOPPED` (1), and IR91..IR93 each fresh (`0..499`
ms). A bounded timeout or any matched-sequence fault completes the visual
request as rejected/unconfirmed and must not clear the STOP latch. The visual
request stays pending until that terminal result; a second STOP request is
rejected as busy while monitoring is active. This PLC/Gateway STOP is not an
independent safety-rated E-stop, and offline compilation is not commissioning
evidence.

Duplicate `{boot, session, request}` with identical content returns the same protocol result without a second action. A duplicate with different content is rejected. Keep the result for the latest non-heartbeat request separately from heartbeat results so housekeeping cannot hide upload/run acknowledgements. Replaying older request IDs must not create a new run.

## 4. Capability/control-result window

The fixed 32-WORD payload below stays at input offsets 128–159. Read it as one 36-WORD FC04 window at offsets 126–161: offsets 126–127 are the start generation and 160–161 are the end generation, both U32 high-WORD first. The PLC marks both ends odd while updating and publishes matching even end then start markers after the payload. Accept a frame only when the markers match, are nonzero, and are even. This sequence lock is a read-coherence guard, not a freshness clock; its value advances by two and wraps to 2 before U32 overflow. The client retries only odd/mismatched frames up to three reads with a 1 ms delay; payload/schema errors are not retried. Older zero-capability servers have zero in these reserved marker slots and remain readable as explicitly unsequenced diagnostics only; nonzero capabilities require a valid guarded frame.

Payload table, relative to input offset 128:

| WORD index | Meaning |
| --- | --- |
| 0 | Magic `0x5356` |
| 1 | Extension version `1` |
| 2 | Capability flags |
| 3 | Max compiled instruction count; initially 256 |
| 4 | WORDs per instruction; 24 |
| 5 | Max chunk WORDs; 120 |
| 6–7 | Boot ID |
| 8–9 | Active session ID, zero when absent |
| 10–11 | Latest non-heartbeat request ID, including while its result is pending |
| 12 | Request result: 0 none, 1 accepted/completed, 2 rejected, 3 pending |
| 13 | Extension reject/error reason |
| 14–15 | Staging upload ID; echo the settings transaction ID from PREPARE acceptance through its terminal result; program upload and settings staging may not overlap |
| 16–17 | Next required chunk index |
| 18–19 | Number of WORDs received into staging |
| 20–21 | Active program revision |
| 22–23 | Active image CRC32 |
| 24–25 | Live calibration fingerprint |
| 26–27 | Live tool-configuration fingerprint |
| 28 | Command owner: 0 NONE, 1 MANUAL, 2 AUTO |
| 29 | Lease remaining ms, saturated at 65535 |
| 30 | Latest heartbeat transport token |
| 31 | Upload state: 0 empty, 1 receiving, 2 committed, 3 rejected |

Capability bits: bit0 sequencer available, bit1 pure-Z absolute action available, bit2 verified machine binding available, bit3 coherent pose/runtime snapshot available, bit4 live DI freshness verification available, bit5 correlated motion-terminal result available, bit6 retained-parameter transaction available. Other bits zero. Live Run requires all capabilities used by that program; simulation may model them. Bit6 is independent of motion dispatch. Keep bit6 zero until the parameter transaction, exposed map, validation, and retained restart behavior have passed target commissioning.

Proposed reason values: 1 version/magic, 2 bounds, 3 request CRC, 4 session/boot, 5 ownership/busy, 6 out-of-order chunk, 7 chunk CRC, 8 program CRC, 9 instruction/schema unsupported, 10 calibration/tool mismatch, 11 prerequisite not met, 12 unknown/stale result, 13 timeout, 14 unavailable capability, 15 duplicate ID with altered payload. Keep legacy controller reject values separate and report them verbatim in the runtime window.

## 5. Compiled image format

The compiled byte stream is a 16-WORD header followed by fixed 24-WORD instructions. Capacity is 256 instructions including exactly one END at the end, therefore at most 6,160 WORDs per image. Keep separate bounded staging and active storage; estimate memory and verify the target runtime configuration.

### Image header

| WORD index | Meaning |
| --- | --- |
| 0 | Magic `0x5052` |
| 1 | Binary instruction format version `1` |
| 2 | Instruction count, including END |
| 3 | Instruction size, 24 WORDs |
| 4–5 | Calibration fingerprint |
| 6–7 | Tool-configuration fingerprint |
| 8–9 | Program revision |
| 10–11 | Total image WORD count, including header |
| 12–13 | Reserved zero |
| 14 | Flags; zero in v1 |
| 15 | Reserved zero |

The whole-image CRC is in the upload control header, not inside the image, avoiding a self-referential checksum.

### Instruction layout

| WORD index | Meaning |
| --- | --- |
| 0 | Instruction opcode |
| 1 | Axis mask for motion; zero for non-motion |
| 2–3 | Source-node ordinal U32, starting at 1; zero for generated END |
| 4–5 | Repeat occurrence ordinal U32, zero outside Repeat |
| 6–7 | Arg0 DINT |
| 8–9 | Arg1 DINT |
| 10–11 | Arg2 DINT |
| 12 | Requested/cap speed RPM, motion only |
| 13 | MKS acceleration parameter, motion only |
| 14 | Elbow mode: `0xFFFF` Auto, 0 Down, 1 Up; zero for other instructions |
| 15 | Reserved zero |
| 16–17 | Instruction timeout ms U32 |
| 18–23 | Reserved zero |

Timeouts must be nonzero and bounded to 3,600,000 ms for ordinary instructions. END uses zero for all action-related fields. The UI's normal motion/DI timeout bound may be narrower. Wait Time compiler timeout is `duration_ms + 5000`, keeping even the maximum UI wait bounded; the PLC validator rejects a WAIT_MS timeout shorter than its duration.

| Opcode | Instruction | Arguments and completion |
| --- | --- | --- |
| 1 | MOVE_POSE | Arg0 X_um, Arg1 Y_um, Arg2 Z_um; mask 3 XY or 7 XYZ; complete only on correlated motion-terminal success |
| 2 | MOVE_Z | Arg0 Z_um; mask 4; preserve J1/J2; complete on correlated motion-terminal success |
| 3 | SET_DO | Arg0 channel 1–16; Arg1 0/1; complete on latched write acceptance and matching commanded mirror; no claim of pneumatic confirmation |
| 4 | SET_AO | Arg0 channel 1–4; Arg1 mV for 1/2 or microamps for 3/4; validated command acceptance is not measured terminal feedback |
| 5 | WAIT_MS | Arg0 duration ms; complete on PLC elapsed timer |
| 6 | WAIT_DI | Arg0 channel 1–16; Arg1 expected 0/1; Arg2 stable ms; requires available, fresh DI and stable matching value |
| 255 | END | Completes the program; no motion/I/O |

Finite Repeat is expanded by the compiler; no jump/loop opcode exists in v1. Vacuum blocks lower to SET_DO using the bound tool map. The PC source map retains original node IDs and iteration paths; node ordinals/occurrence numbers allow UI lookup. If/Else or a new motion mode requires a separately specified instruction-format revision/capability.

## 6. Upload state machine

- BEGIN is accepted only when the runner is inactive; verify length/capacity and session/boot before allocating staging state.
- Chunks are contiguous: offset = `chunk_index * 120`; the final chunk has its actual remaining-word count.
- Require every non-final chunk to contain 120 WORDs. Reject gaps, overlap, oversize, and trailing data.
- A duplicate already-accepted chunk is idempotent only when upload ID, index, count, and bytes/CRC match; report the current next index without appending it again.
- COMMIT verifies received count, full CRC, header consistency, every instruction, END, ranges, live binding, and required capabilities. PLC semantic validation is incremental (at most four instruction rows and 64 CRC WORDs per PLC scan); the staging image is immutable until validation completes.
- Store each committed image in the inactive one of two fixed-capacity banks; never copy over the selected active bank. Publish an odd `ActiveImageGeneration` before changing bank data/metadata, switch `ActiveBankIndex` only after the inactive-bank copy and metadata are complete, then publish the next even generation. Refuse an invalid bank selector, an interrupted/odd generation, or any commit that would wrap the generation. Failed/cancelled staging never changes the selected active program.
- The bridge sequencer captures an even, nonzero `ActiveImageGeneration` and the selected bank when starting a run, reads only that captured bank, and checks both selector and generation before each execution scan. A mismatch enters the confirmed STOP/fault path rather than reading a different program. Any additional PLC consumer must sample an even generation, read only the corresponding sampled bank, and confirm that generation is unchanged/even before accepting the result. Do not sample a new selector partway through a multi-WORD read. These generation/index values are internal PLC state, not new Modbus words; external monitoring uses the existing coherent runtime-snapshot generation. The store/sequencer are called in one cyclic bridge task, and upload is prohibited outside idle states; verify target task assignment and memory behavior before enabling COMMIT.
- Run and upload are mutually exclusive in v1. Do not stream an unvalidated program while executing it.
- On restart, clear staging and session state; any retained program must be revalidated before explicit Run.

## 7. Coherent runtime snapshot

Relative to input offset 256, 64 WORDs:

| WORD index | Meaning |
| --- | --- |
| 0 | Magic `0x5254` |
| 1 | Runtime snapshot version `1` |
| 2–3 | Snapshot generation U32, start marker |
| 4–5 | Boot ID |
| 6–7 | Session ID |
| 8–9 | Run ID |
| 10–11 | Program revision |
| 12–13 | Active image CRC32 |
| 14 | Program state code |
| 15 | Action phase code |
| 16 | Active PC, zero-based; `65535` when none |
| 17 | Instruction count |
| 18–19 | Active source-node ordinal |
| 20–21 | Active occurrence ordinal |
| 22–23 | Active action ID |
| 24 | Last completed PC; `65535` when none |
| 25 | Last action result: 0 none, 1 success, 2 rejected, 3 timeout, 4 aborted, 5 fault |
| 26–27 | Completed action ID |
| 28 | Extension/program error |
| 29 | Legacy controller reject reason |
| 30 | Legacy motion fault word |
| 31 | Command owner |
| 32–33 | Elapsed run ms U32 |
| 34–35 | Elapsed active-instruction ms U32 |
| 36–37 | Heartbeat age ms U32 |
| 38–39 | FK current X_um DINT |
| 40–41 | FK current Y_um DINT |
| 42–43 | FK current Z_um DINT |
| 44–45 | Live calibration fingerprint |
| 46–47 | Live tool fingerprint |
| 48–49 | Completed source-node ordinal |
| 50–51 | Completed occurrence ordinal |
| 52 | Runtime flags |
| 53 | Digital input image, 16-channel bitmask; bit 0 is DI1 |
| 54–55 | Controller feedback age ms U32; `0xFFFFFFFF` if unavailable |
| 56–57 | PLC/application uptime ms U32 |
| 58 | DI quality flags from the Unit-100 source map: bit0 valid, bit1 over-range, bit2 calibrated, bit3 stale |
| 59 | DI sample age in milliseconds, `0xFFFF` if unknown |
| 60–61 | Reserved zero |
| 62–63 | Snapshot generation U32, end marker |

Action-result correlation rules:

- A successful terminal result (`LastActionResult = 1`) is associated with `LastCompletedPC`, `CompletedSourceOrdinal`, `CompletedOccurrenceOrdinal`, and `CompletedActionId` for the last successful motion action. A later completed non-motion instruction can advance the source/PC completion fields without changing the last successful motion `CompletedActionId`.
- A non-success motion result (`2` rejected, `3` timeout, `4` aborted, `5` fault) is associated with the still-held `ActivePC`, active source/occurrence ordinals, and `ActiveActionId`; `CompletedActionId` remains the previous successful motion action and must not be used to identify the failure.
- An operator STOP during a dispatched motion action does not publish `ABORTED` until the STOP monitor confirms the stop. Until then `ProgramState = STOPPING` is the authoritative state. The action result is latched on that confirmation and held until reset or another terminal result.
- The PLC-local action timeout and a correlated controller rejection must also update `LastActionResult`; an older success must never remain visible as the result for a current failed action. Acceptance ACK by itself is never a terminal success.

Program codes: 0 EMPTY, 1 READY, 2 RUNNING, 3 PAUSING, 4 PAUSED, 5 STOPPING, 6 DONE, 7 ABORTED, 8 FAULT. Action codes: 0 IDLE, 1 DISPATCH, 2 WAIT_ACCEPT, 3 WAIT_TERMINAL, 4 SUCCESS, 5 FAILURE.

Runtime flags: bit0 pose valid, bit1 motion feedback freshness known/acceptable, bit2 DI freshness known/acceptable, bit3 program binding valid, bit4 pause pending, bit5 stop pending. A monitor may display FK coordinates only when bit0 and bit1 are both set and feedback age is known (`0..500 ms`, inclusive); `0xFFFFFFFF`, an unset freshness flag, or a greater age must be shown as unavailable/stale rather than as a measured coordinate. DI bit2 is set only when source quality has `valid=1`, `stale=0`, and sample age is below 500 ms. The snapshot also carries the raw DI bitmap, source quality word, and source age so a monitor can distinguish unavailable, unverified, invalid, stale, and fresh values. Publish unavailable/freshness-unknown explicitly; a fresh PLC snapshot does not prove fresh encoder data.

Use private snapshot construction and an odd/even generation protocol when publishing to the server. The writer first invalidates the old end/start pair with the next odd generation, writes the payload, writes the next even end marker, then writes the even start marker last. Clients accept only matching, nonzero, even start/end generations; reject odd or mismatched/torn reads and retry within a bounded schedule. The writer must stop before generation wrap and require a new boot identity. This ordered scheme prevents a reader that started before a write from accepting an old marker pair over a changing payload. Verify the server's concurrent memory-read behavior on the target.

A read-only client must track when it first observes a new, valid generation within the current boot. Repeated successful Modbus reads of the same generation do not refresh snapshot age. Mark the snapshot stale after 1500 ms without generation progress, clear any live source highlight, and block teach capture; also mark it stale when the transport read itself is older than 1500 ms. Reject a generation rollback or boot-ID change within one monitor connection and require an explicit reconnect. The first valid generation observed after connecting is the local age baseline; this cannot establish how old that image was before the connection, so live target startup behavior still needs verification.

### 7.1 Read-only runtime event journal

The event journal preserves program transitions that occur between GUI polls. It is independent of command capabilities and adds no writable Modbus range. An all-zero header at offsets 226–249 is reserved exclusively for older/unsupported extension servers, which continue to use the v1 latest-completion latch. A reader may fall back to that latch only when the entire header is zero. A journal-capable server must never publish an all-zero header: while its boot identity is unavailable, it publishes the recognizable magic/version and coherent nonzero/even generation markers, with boot ID zero, session ID zero, `oldest=next=1`, capacity 512, flags/overwrites/reserved fields zero, and no records. Readers reject this nonzero header as unavailable and fail closed without using the latch fallback; do not append records until a nonzero boot identity is available. Any other nonzero header with unknown magic/version or invalid markers is an incompatible/corrupt feed and must likewise fail closed rather than silently fall back.

Header: FC04 input offsets 226–249 (24 WORDs), guarded by an odd/even generation. Offsets 228–229 are the start generation; offsets 242–243 are the end generation. Publish the odd end/start pair before changing header fields, publish the matching nonzero even end marker and then start marker last. Header generation never wraps: before exhaustion, set the exhaustion flag in one final valid generation and stop appending. Read all 24 WORDs in one request, retrying odd/mismatched markers at most three times with 1 ms delay.

| Header WORD | Meaning |
| --- | --- |
| 0 | Magic `0x4556` (`EV`) |
| 1 | Journal version `1` |
| 2–3 | Header generation U32, start marker |
| 4–5 | PLC boot ID U32 |
| 6–7 | Session ID U32, zero when no session is active |
| 8–9 | Oldest retained event sequence U32, inclusive; starts at `1` |
| 10–11 | Next event sequence U32, exclusive; empty journal has `oldest=next=1` |
| 12–13 | Total ring overwrites U32, saturating at `0xFFFFFFFF` |
| 14 | Capacity, exactly `512` entries |
| 15 | Flags: bit0 ring overwrite has occurred, bit1 event sequence exhausted, bit2 header generation exhausted; other bits zero |
| 16–17 | Header generation U32, end marker |
| 18–23 | Reserved zero |

The journal is a 512-entry ring beginning at input offset 320. Slot for sequence `s` is `(s - 1) mod 512`; each slot is 22 WORDs. Event sequence values begin at 1 and never wrap. Sequence `0xFFFFFFFF` is reserved as the exhausted exclusive `next` value: sequence `0xFFFFFFFE` is the last assignable event; after publishing it, set flag bit1, publish `next=0xFFFFFFFF`, and never append another event. Header generation advances by two through nonzero even values; `0xFFFFFFFE` is the last valid generation. When the current generation is `0xFFFFFFFC`, publish one final header at `0xFFFFFFFE` with flag bit2 set and stop appending; never wrap the generation. On boot or session identity change, clear the in-memory ring and restart sequence at 1. During an active session, preserve events across runs. When a new append overwrites the oldest row, increment the overwrite counter, advance `oldest`, and set flag bit0.

| Record WORD | Meaning |
| --- | --- |
| 0–1 | Event sequence U32, start marker; nonzero |
| 2–3 | Run ID U32 |
| 4–5 | Program revision U32 |
| 6–7 | Active image CRC32 U32 |
| 8 | PC; `0xFFFF` when the event has no instruction source |
| 9 | Event kind: 1 instruction completion, 2 program completion, 3 action failure pending stop, 4 terminal action failure, 5 stop confirmed without an active action, 6 non-action program/instruction fault |
| 10 | Action result: 0 none, 1 success, 2 rejected, 3 timeout, 4 aborted, 5 fault |
| 11 | Program state using the v1 codes in the runtime window |
| 12 | Extension/program error code |
| 13 | Reserved zero |
| 14–15 | Action ID U32; zero when not an action event |
| 16–17 | Source-node ordinal U32; zero when not source-attributed |
| 18–19 | Occurrence ordinal U32; zero when not source-attributed |
| 20–21 | Event sequence U32, end marker; must equal WORDs 0–1 |

Each record is immutable after publication. Before writing a reused slot, set both sequence markers to zero; write all identity/payload fields, then the end sequence and start sequence last. Readers request at most five records (110 WORDs) per FC04 request and never cross the ring boundary in one request. Bracket every record page with a coherent 24-WORD header read: read and validate header H1, read the page, then read and validate header H2. Accept the page only when every header WORD in H1 and H2 is identical (including generation, boot/session, range, overwrite count, flags, and capacity) and every record's start/end sequence equals its expected value. If H1/H2 differ, a header is torn, or any row marker fails, retry the entire bracket at most three times; on failure keep the reader cursor unchanged. A later `oldest` advancing past the cursor is reported as an explicit history gap; never synthesize missing events.

Source rules: instruction completion records use `LastCompletedPC` and the exact completed source/occurrence identity; terminal failures use the exact active PC/source/occurrence/action identity; the record carries revision/CRC so a UI maps a local block only when its compiled image matches. Synthetic END/DONE uses kind 2 with PC at END and zero source/action identity. A no-action confirmed STOP uses kind 5, PC `0xFFFF`, and zero source/action identity. Non-action faults use kind 6 and the sequencer's active source identity only if it is valid. ACK, `CompletedActionId`, and transport success are never event completion evidence.

On first connection, start at the oldest retained sequence and report a history gap if it is greater than 1. Track the next expected event sequence within the same boot/session; if the ring overran while disconnected, emit one gap event covering the missing range, then continue at the oldest retained row. If a stable bracket reports a boot/session identity change, discard any staged page, reset the cursor to the new identity's `oldest`, and report a history gap if it is greater than 1; do not compare its sequence against the prior identity. A header bracket must remain identical for a page to be accepted, even if the new range still contains the requested sequence. Event feed and status windows remain read-only. The local v55 project passed compile, save/reopen, map assertions, and native Device export; target scan timing, live server read coherence, and runtime buffer sizing remain unverified and require target verification.

## 8. Required cross-language fixtures

Provide fixed vectors for negative coordinates/counts, `0xFFFF` elbow, WORD order, CRC bytes, repeated chunk replay, wrong session/boot, short final chunk, corrupted image, END bounds, and source-node iteration mapping. The simulator, Python codec, and ST implementation must agree on these fixtures before live upload.

The retained-settings v1 cross-language vector (including negative DINT/Home offsets, boundary motion values, scoped/calibration CRCs, and its 66-WORD coherent snapshot) is `implementation/fixtures/retained_settings_v1.json`. It is synthetic codec evidence and must never be presented as a live PLC profile.

Keep a fixture showing a move that reaches terminal success between two 40 ms polls. The application must still recognize the correct completion from the latched result without requiring a visible EXECUTE sample.

## 9. Known integration gaps

1. The v50/v51/v55 statements below are historical project checkpoints. The current local v56 retained-settings output project maps 376 holding WORDs and 11,650 input WORDs, including the 66-WORD settings snapshot at 11584–11649; the v56 build/reopen/native-export report is `Codesys_File/codesys_visual_runtime_v56_report.txt`. This verifies that local artifact only; deployed-target identity and live map readback at the proposed lengths/addresses are still required.
2. v50 publishes a canonical calibration fingerprint from active retained controller settings to control and runtime snapshots. The v51 source candidate exports the canonical retained calibration vector read-only; later isolated builds include it. v54 conditionally publishes FK pose-valid/freshness flags and pose values only when `ActualPositionValid` is true and IR120-derived feedback age is known and <=500 ms. These are source/build facts: target calibration values, axis/register mapping, pose readback, and scaling remain uncommissioned; tool fingerprint remains zero until a physical DO/DI map is commissioned.
3. A narrow pure-Z controller route exists in the isolated source/build, but it is not commissioned or enabled through the bridge.
4. The v55 action-result and completed-action identity fields, alongside the correlated STOP monitor, are carried into v56. Their runtime behavior and motion-terminal correlation remain unverified on the deployed target. Require correlated terminal evidence; ACK or an uncorrelated DONE state is insufficient.
5. DI freshness is represented in the existing legacy map at IR71/IR90, wired into the `WAIT_DI` bridge, and staged into the coherent runtime snapshot at words 53, 58, and 59. Python decodes these fields for read-only UI display. The v56 candidate has build/reopen evidence, but target map readback and freshness/timeout behavior remain unverified; keep the live DI-freshness capability disabled until target checks and commissioning pass.
6. The app-session lease is implemented in the v55 session guard and carried into the v56 candidate; it remains distinct from the PLC→PSoC watchdog. Its deployed lease timing, expiry, and stop behavior remain unverified and require target validation.

## 10. Canonical installation fingerprints

Compute fingerprints over canonical big-endian WORD vectors, rather than language-specific JSON/float string formatting. CRC convention is the same as section 2. The UI renders the resulting U32 as eight hexadecimal characters in the source document; the protocol transfers it as a U32.

Quantize dimensional values with round-half-away-from-zero in both Python and ST, and reject overflow/non-finite values. An installation profile records original parameter values, this encoding version, and the fingerprint. The app compares the profile's fingerprint with the PLC before treating its preview limits as applicable.

### Calibration vector, 56 WORDs

| WORD index | Normalized live retained value |
| --- | --- |
| 0 | Calibration encoding version, 1 |
| 1 | Reserved zero |
| 2–3 | Link1 length in micrometres U32 |
| 4–5 | Link2 length in micrometres U32 |
| 6–7 | MotorCountsPerRev multiplied by 1,000, U32 |
| 8–9 | GearJ1 multiplied by 1,000,000, U32 |
| 10–11 | GearJ2 multiplied by 1,000,000, U32 |
| 12–13 | ZeroJ1_Count DINT |
| 14–15 | ZeroJ2_Count DINT |
| 16 | J1 count sign SINT widened to signed WORD |
| 17 | J2 count sign SINT widened to signed WORD |
| 18–19 | J1 minimum millidegrees DINT |
| 20–21 | J1 maximum millidegrees DINT |
| 22–23 | J2 minimum millidegrees DINT |
| 24–25 | J2 maximum millidegrees DINT |
| 26 | J2 compensation enabled, 0/1 |
| 27 | Reserved zero |
| 28–29 | J1 compensation reference counts DINT |
| 30–31 | J2 compensation counts DINT |
| 32–33 | Z pitch in micrometres U32 |
| 34–35 | Z gear multiplied by 1,000,000, U32 |
| 36–37 | Z zero counts DINT |
| 38 | Z count sign SINT widened to signed WORD |
| 39 | Reserved zero |
| 40–41 | Z minimum counts DINT |
| 42–43 | Z maximum counts DINT |
| 44–45 | HomeOffset_Counts[0] DINT |
| 46–47 | HomeOffset_Counts[1] DINT |
| 48–49 | HomeOffset_Counts[2] DINT |
| 50 | SynchronizedArrival enabled, 0/1 |
| 51 | Planner-contract version, 1 for the verified existing approximation |
| 52–55 | Reserved zero |

### Read-only retained profile window (v51 source candidate)

The candidate adds no new Modbus device, function code, command, capability, or image-length change. It uses the existing 320-WORD FC04 input image and publishes a 64-WORD window at offsets IR162–IR225:

| Input offset | Meaning |
| --- | --- |
| 162–163 | Start generation U32, high WORD first |
| 164–165 | PLC boot ID U32, high WORD first |
| 166–167 | Canonical calibration CRC32 U32, high WORD first |
| 168–223 | Canonical calibration vector WORD0–WORD55 from the table above |
| 224–225 | End generation U32, high WORD first |

The PLC invalidates both markers with the next odd generation, writes boot ID and payload, writes the matching even end marker, and publishes the even start marker last. A valid profile requires matching, nonzero, even markers, nonzero boot ID and CRC, supported encoding/planner versions, canonical reserved fields, valid retained-value ranges, and a recomputed CRC match. If the PLC has not validated the retained settings or boot identity, it publishes a zero vector/fingerprint; clients must reject it. Generation is local to this frame: it guards the profile payload and tracks profile-frame freshness, and is not a cross-window identity.

The read-only client reads control IR126–IR161, profile IR162–IR225, then control IR126–IR161 again. It accepts the profile only when each frame's own seqlock is valid, the bracketing control snapshots have the same logical identity (excluding only their frame-local generation), and boot ID plus calibration CRC agree; otherwise it retries a bounded number of times and fails closed. A saved JSON profile records the observed boot ID and profile-frame generation for traceability, but neither value is a permanent machine identity. This read path cannot change PLC parameters, enable a tool, or authorize motion. Python codec/storage and fake-transport tests exist. The GUI exposes a manually requested export only while fresh control/runtime snapshots have matching boot/session/program, calibration, and tool identity and a nonzero calibration fingerprint; it serializes the FC04 read through the shared worker. This has only fake-transport/UI test evidence. The candidate v51 CODESYS build, mapped-window readback, and target coherence are not yet verified.

### Settings wire image, version 1

The candidate bank is holding WORDs 160–217 (58 WORDs). The coherent FC04 snapshot is input WORDs 11584–11649 (66 WORDs):

| Snapshot WORD | Meaning |
| --- | --- |
| 0–1 | Start generation U32; must match this settings frame's end marker |
| 2–3 | PLC boot ID U32 |
| 4–5 | Scoped retained-parameter CRC32 over payload WORDs 6–63 |
| 6–61 | Canonical calibration vector WORD0–WORD55 from the calibration table above, including Home offsets |
| 62 | Motion speed RPM, U16; valid `1..3000` |
| 63 | Motion acceleration, U16; valid `1..255` |
| 64–65 | End generation U32 |

The start/end markers are nonzero, equal, and even; publish them with the same ordering used by the other coherent snapshots. Generation is local to this settings frame: it detects torn reads and tracks frame freshness, but it is not compared numerically with control, runtime, or profile frame generations. The boot ID must match control and runtime. Recompute the scoped CRC over payload WORDs 6–63. Independently recompute the canonical calibration fingerprint over payload WORDs 6–61 and require it to match the control/profile calibration fingerprint. CRC value zero is valid if the exact words produce it; validity comes from schema, boot, generation, and CRC equality, never a nonzero-CRC sentinel. The 58-WORD CRC is a **scoped settings fingerprint**, not an identity for every retained variable in the controller.

The calibration fields use the canonical scales, signed DINT high-WORD-first encoding, reserved fields, and domain checks from the calibration table. The `SynchronizedArrival` field and planner-contract version are identity fields, not editable settings in version 1; a client preserves their snapshot values. The mutable v1 settings are the other declared calibration values (including three Home offsets) plus motion speed and acceleration. These are retained values only; this interface does not request motion, enable drives, modify digital outputs, or invoke Home.

To read a stable settings snapshot, read coherent control frame C1, read all 66 settings WORDs in one FC04 request, then read coherent control frame C2. Accept only when C1 and C2 have the same logical control identity (all existing identity/result fields, excluding only the frame-local generation and naturally decreasing lease countdown), boot/session/program identity and calibration/tool fingerprints are stable across control and runtime, settings-frame markers validate independently, calibration fingerprint agrees with the canonical payload, and CRC/domain checks pass. The client must retain the accepted session/program/calibration/tool identity alongside the settings snapshot, even though those fields are proved by the bracketed control/runtime reads and are not repeated in the 66-WORD image. Before accepting a user Apply/HELLO, compare both fresh live windows against that retained identity. Before queueing and publishing PREPARE, both windows must still match the baseline program/calibration/tool identity and show the exact newly requested transaction session. After PREPARE acceptance, before queueing COMMIT and again immediately before COMMIT publication, require that exact transaction session and unchanged baseline program revision/CRC, calibration fingerprint, and tool fingerprint. Missing read-time identity fails closed. After COMMIT, accept only a new coherent snapshot whose captured session is the active transaction session, program revision/CRC and tool fingerprint match the baseline, calibration fingerprint matches the candidate, and settings payload WORDs/CRC match the exact candidate. Such a readback provides the commit proof; a mismatched identity or payload remains uncertain and must not release the session. Do not require the control, runtime, and settings frame generations to be equal: the PLC may republish each frame on its own scan and these FC04 reads are sequential. The settings mailbox remains serialized; PREPARE rechecks the candidate's base settings CRC and controller state before COMMIT. The 66-WORD request fits the Modbus FC04 maximum of 125 WORDs. If the server exposes the event journal but not this complete appended range, settings capability remains unavailable.

No nonzero tool-coordinate offset is supported by this encoding/version. If one is added, revise the calibration encoding and update both codecs/fixtures rather than leaving it outside the binding identity.

### Tool vector, 66 WORDs

WORD0 is tool encoding version 1; WORD1 is zero. Then encode sixteen four-WORD rows ordered by physical DO channel 1–16:

- row WORD0: role, 0 unmapped or 1 vacuum;
- row WORD1: flags, bit0 on-level, bit1 vacuum-success DI level, bit2 fault policy set-off; other bits zero;
- row WORD2: vacuum-success DI channel 1–16, or 0 for absent;
- row WORD3: reserved zero.

All fields of an unmapped row are zero. The installed PLC/tool service owns this vector. The app's source tools must match the applicable installed rows; authoring names/IDs do not change the physical mapping fingerprint. The broader installation may contain unused tools, so hash the whole installed vector rather than just the tools referenced by one recipe.
