# PLC SFC image contract — candidate v1

Status: SOURCE only, 2026-10-24. This is a bounded graph encoding on the existing
OPC UA transport, not a new TCP protocol. No PLC graph execution capability is
enabled by producing or uploading an image. PLC validator/runtime and the public
OPC UA upload binding remain integration prerequisites.

## Representation

All offsets are zero-based WORD offsets. UINT32/DINT fields use high WORD first;
signed targets use two's complement. CRC is IEEE CRC32 over big-endian bytes of
every WORD, with header WORDs 6 and 7 replaced by zero. The source SHA256 covers
the full canonical chart JSON (sorted keys, compact separators, UTF-8, no ASCII
escaping); it identifies source content, not compilation or commissioning proof.

| Header WORD | Meaning |
|---|---|
| 0, 1 | magic 0x5346, image version 1 |
| 2–3 | exact total WORD count |
| 4–5 | nonzero source revision |
| 6–7 | image CRC32 |
| 8, 9, 10, 11 | Step, Transition, Action, Guard counts |
| 12 | initial Step index |
| 13, 14, 15 | flags 0, layout 1, reserved 0 |
| 16–31 | source SHA256, 16 high-byte-first WORDs |

Rows follow in this order: Steps, Transitions, Actions, Guards. There is no
padding or trailing data. Capacity is 32 Steps, 64 Transitions, 128 Actions and
128 Guards, at most 4,768 WORDs. Capacity overflow is an explicit rejection.

| Row | WORD fields |
|---|---|
| Step (12) | first Action, Action count, first Transition, Transition count, timeout UINT32, identity UINT32 (index+1), terminal BOOL, three reserved zeros |
| Transition (12) | source Step, target Step, root Guard, priority, stable UINT32, wait timeout UINT32, identity UINT32 (index+1), two reserved zeros |
| Action (16) | opcode, mask, J1/J2/J3 DINT targets, master RPM, two reserved zeros, acceleration, duration/timeout UINT32, DO value, speed policy |
| Guard (12) | opcode, channel/left child, level/right child, reserved zero, timer UINT32, six reserved zeros |

Steps partition Action and Transition rows contiguously. Transitions are grouped
by source Step and sorted by unique increasing priority. IDs returned by the
Studio compiler map row indices back to saved source identities.

## Action subset and planning

Opcodes: 1 count motion, 2 DO, 3 wait. Motion masks are exactly 3 (XY) or 4 (Z).
Only selected targets are nonzero on the wire. Master RPM is 1–3000 and
acceleration 1–255. Motion speed policy is 1: calculate coordinated per-axis RPM
at dispatch using fresh actual counts; never compile equal axis RPM as a
substitute. Existing limit/calibration/reference/admission gates still apply.

DO uses masks 1–15 and a BOOL desired value. Channels marked damaged are rejected
by the compiler. Transport acknowledgement cannot establish physical relay
state. Wait has only duration; all other payload fields are zero. Unsupported
actions are rejected rather than silently omitted or reinterpreted.

## Guard subset and state ownership

Opcodes: 1 always, 2 DI level, 3 rising, 4 falling, 5 timer, 6 AND, 7 OR. DI wire
channels are 0–15 (UI DI1–DI16). Variadic groups lower into balanced binary trees.
Children must be distinct earlier nodes, maximum encoded depth 32. Every node
belongs to exactly one Transition; sharing edge/debounce history is forbidden.

Evaluation must preserve the host's tri-state rules, evaluate every child, and
reset/consume history at the Transition root, not independently at each lowered
binary group. Stable DI time accrues only from new valid acquisition identities.
Unknown/stale input cannot satisfy a condition. Next requires release-to-arm
after eligibility. A tick takes at most one Transition. Action acceptance is not
completion; motion completion also requires settled fresh feedback.

## Transactional upload reference

`plc_store.py` is an offline reference, not an OPC UA client or a PLC runtime.
The adapter must validate current boot/session on every operation and revoke
staging on disconnect, boot change or lost ownership. Transfer IDs are nonzero
UDINTs; within the same validated boot/session, only a forward modular distance
of 1 through 0x7fffffff is accepted. An adapter must not accept an old session
merely because its transfer ID differs.

Begin records identity, exact image length and expected CRC only while idle.
Chunks contain 1–128 WORDs and advance contiguously. Exact already-staged chunk
replays are harmless; conflicting/partial overlaps and gaps are rejected.
Commit requires the same identity, complete image, idle runtime, strict image
validation and matching Begin CRC. Only then does it replace the active image.
Abort/disconnect drops staging and preserves the previous active image. Neither
commit nor reconnection starts execution or restores an old command lease.

The final PLC implementation must bound work per scan, enforce upload expiry,
publish correlated status and maintain an immutable active bank during execution.
The reference store does not implement PLC scan scheduling or transport expiry.

## PLC source implementation and caller obligations

Candidate source lives under `Codesys_File/sfc_ownership/`; no canonical project
has been replaced and none of these additions is compiler or target verified.

- `FB_SFCImageCrc`: 32 WORDs per scan, high-byte-first IEEE CRC with the two
  header CRC WORDs zeroed.
- `FB_SFCImageValidator`: CRC then one guard/action/transition row per scan;
  strict partition/priority/reference checks, bounded postorder guard metadata,
  and one 32-cell transitive-closure row per scan to reject zero-work cycles.
- `FB_SFCImageStore`: two banks, bounded chunks, idle-only Begin/Commit,
  immutable validation bank, and active-bank publication only after success.
  Upload inactivity expires at 15 seconds; validation has a separate 120-second
  ceiling. The maximum scan count and configured task period must be measured
  before commissioning; timeout values are not proof of scan timing.
- `FB_SFCDITracker`: map8/schema1 input identity and latched continuity checks;
  no duplicate receipt restamping, no in-run recovery after input fault.
- `FB_SFCGuardEvaluator`: balanced tree evaluation with separate node histories,
  root-only unmatched-edge consumption and fresh post-eligibility release.
- `FB_SFCGraphRuntime`: ordered entry actions, local wait, priority transitions,
  correlated action receipt/terminal result, run/visit identity and shared STOP
  monitoring. `Commissioned` defaults FALSE. It emits dispatch intent and never
  writes Modbus or controls a drive directly.

The store exposes `ActiveGeneration`: a reader accepts metadata only when the
generation is the same nonzero even value before and after copying. A runtime
captures the selected bank/revision/CRC before Run. Upload must remain idle-only
throughout execution/STOP; a cross-task caller must serialize admission against
bank publication. An OPC UA frame publisher must copy the readbacks coherently,
not expose independent mutable fields as one trusted snapshot.

The graph runtime's `ControllerReady` input means stable **admission evidence**,
not the drive's idle bit. `ControllerIdle` is separate and may be FALSE during an
accepted action. Action results must include run ID, visit ID, global image
action index and the exact nonzero downstream command sequence, together with
the exact dispatch ID and captured PLC boot, session and owner epoch. Dispatch exposes these captured
identities; the adapter must preserve them in its journal rather than stamping
late responses with the current session. Motion DONE
also requires fresh settled feedback. Stop confirmation requires this run ID
and the shared monitor generation. UNKNOWN keeps STOP required, never releases
ownership or retries motion, and cannot be cleared by ordinary chart Reset.

The caller still has to wire AUTO ownership admission, count-motion preparation
and dispatch-time RPM planning, common controller dispatch/result correlation,
STOP generation/run association, coherent map8 observation and standard OPC UA
upload/control/supervision. These are required implementation work, not optional
commissioning details. No new source helper alone opens a capability gate.

## Common controller action journal

`FB_SFCPlanCountSpeed` computes selected-axis RPMs from fresh actual counts;
unselected RPM fields are zero for `FB_SFCPrepareCountMove`. The preparer remains
responsible for calibration, limits, authority, references and the full action
ticket. A planner result alone does not grant a command.

`FB_SFCActionJournal` accepts only count motion or DO-group intent. It verifies
the preparer's complete ticket/target/mask/timeout against the image action,
checks current AUTO ownership/ARM evidence and emits one request into the
existing guarded controller: operation13 count motion or operation16 DO group.
It holds the payload while waiting for controller results. Runtime dispatch IDs
are scoped to a run; controller request IDs use a separate monotonic counter
across chart runs. Exhaustion rejects further dispatch instead of reusing a
controller result identity. Controller session/request matching is separate from
the result's full runtime ticket.

Rejection can report FAILED before ACCEPTED without inventing an acknowledgement.
After acceptance, terminal results must retain the exact command identity. Motion
requires the controller's correlated terminal state plus fresh settled feedback.
DO completion means the accepted requested image is echoed in a later fresh
gateway snapshot while relay synchronization is ready; it does **not** mean
independently measured relay contact or load state. Missing relay/echo evidence
cannot be substituted with an assumed physical value.

Timeout, cancellation or lost authority holds the journal unresolved and triggers
the runtime STOP path. It cannot auto-retry. Resolution requires an explicitly
matched confirmed STOP and logical idle; unrelated STOP history cannot clear it.
Selected motion-feedback freshness is a separate input from settled/idle: losing
it during motion faults immediately. Losing fresh I/O or relay synchronization
during a DO action also faults immediately rather than waiting for an echo or
the full action timeout.

The shared visual bridge now has opt-in SFC AUTO acquire/release and STOP inputs.
They route through its existing arbiter and monitor. Simultaneous manual/AUTO
acquisition is still decided by the arbiter's reject-both rule. SFC commissioning
defaults FALSE; STOP remains routable after commissioning evidence is revoked.
The PLC host/multiplexer and public OPC UA binding are still required.

## Host and ingress source integration

`FB_SFCExecutionHost` now composes session admission, DI tracker, graph runtime,
count planner/preparer and action journal. Each scan first consumes the prior
journal result, then produces the current dispatch. It does not auto-enable
drives: `EnableAuthorityValid` and `ControllerEnabled` must be supplied by a
correlated AUTO-session setup service before Run is accepted. Configuration,
selected-axis reference/enable evidence and limits still gate every count move.
No caller may stamp manual-session evidence with a new AUTO session identity.

`DUT_SFCControllerIngress` is an internal typed PLC interface, not an OPC UA
wire type. The manual bridge and host export it. `FB_SFCControllerIngressMux`
selects only the actual arbiter owner with matching boot/epoch and a nonzero
session. It preserves reference-invalidation pulses even when permission is
revoked, blocks legacy ingress while admission is reserved, and reports dual
owner claims through the shared confirmed STOP route. Global STOP bypasses the
ordinary selector. Candidate PLC_PRG routes controller payload through this
selector in correlated mode, preserving direct manual payload in legacy mode.

The top-level SFC host call, request/heartbeat service, coherent bank selection,
AUTO-session ARM/enable/reference setup, frame publisher and Studio supervision
are not yet connected. The host instance therefore cannot acquire or dispatch
in the current candidate. `SfcModeCommissioned` defaults FALSE.

Runtime UNKNOWN cannot be reset into motion. A **new explicit STOP** may retry
only the shared stopping procedure; it captures a new monitor generation and
keeps the failed action/run ticket. A held STOP, recovered connection or lease
does not retry it. After a matching confirmed stop, ownership can be released
and the chart remains faulted until explicit reset/new Run. A changed PLC boot
cannot confirm the old boot's run and needs separate session invalidation and
commissioning recovery; it must never be treated as action completion.

Controller source reconciliation: `opcua_control/FB_SCARA_Controller_OPCUA.st`
now carries the canonical v69 native DO4 group-mask/one-byte image/freshness/flush
changes. The obsolete single-channel damaged mask was also removed from the
bounded DO1–DO4 branch, matching the current hardware configuration. Canonical
artifacts themselves remain untouched. The historical v64 builder now refuses
runtime execution before opening a project because its pinned v63 baseline is
incompatible with these current sources; its pure helper functions remain
available. The final combined builder must use the v69 baseline and import the
new DUT/FB dependencies in order. No combined builder has run.
