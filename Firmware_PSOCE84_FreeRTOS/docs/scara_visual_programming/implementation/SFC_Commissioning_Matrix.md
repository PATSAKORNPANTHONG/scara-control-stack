# SFC commissioning matrix

Status: OFFLINE VERIFICATION IN PROGRESS; TARGET CASES NOT EXECUTED. This matrix defines evidence to collect; it grants no target authority.

## Gates and artifact identity

Record the Studio executable/version/hash, firmware HEX/hash/map version, PLC project/hash, controller endpoint, runtime owner, boot nonce, control/transport session, chart ID/revision/hash, configured channel bindings and polarity before each run. Keep the production physical SFC gate closed until the relevant path has evidence and review. A GUI confirmation alone does not commission a build.

The existing 250 ms output watchdog, STOP priority, stale-feedback policy and calibrated parameters must remain unchanged. A relay command response is not contact feedback. Loss of LAN makes relay state unknown; reconnection must not replay an ON request. Use a held trigger/request-ack handshake if the pulse width cannot be guaranteed by measured acquisition and transport gaps.

## Offline behavior cases

Offline tests are authorized by the user's supplied AGENTS verification gates. SOURCE review and compiler success do not satisfy them. Focused logs currently establish individual assertions only, not an automatic PASS for each broader row below.

| ID | Case | Required result/evidence |
|---|---|---|
| O01 | Schema-v1 Sequence open/save and normal run path | No automatic conversion or change of units, blocks, repeat counts or execution backend |
| O02 | Explicit legacy import: finite loops/repeats and count points | Expanded order and count values match the original; source remains unchanged; occurrence mapping exported |
| O03 | Unsupported/oversized import and near-limit timeouts | Explicit rejection/report; no truncation or partial chart replacement; freshness/deadline policy warnings visible |
| O04 | Next held HIGH before eligibility and across Step entry | No transition until a new post-eligibility LOW followed by stable HIGH; one edge cannot skip Steps |
| O05 | Bounce, duplicate sequence, source-time wrap, stale/gapped input | Distinct valid acquisitions alone accrue stability; forward UINT32 wrap accepted; invalid history faults or resets according to the contract |
| O06 | Missing initial DI and competing transitions at deadline | Bounded wait, explicit-priority choice, at most one transition per evaluation; now>=deadline expires |
| O07 | Action mailbox ACK before motion DONE/settled idle | No Step departure on ACK alone; late/duplicate/old-session terminal cannot finish a new action |
| O08 | STOP during motion, during DI wait and during internal delay | Single correlated STOP/disarm path; no next action; unresolved retains ownership without retry |
| O09 | Transport-ending, disconnect and worker-generation change | Chart and active child freeze; no new write after teardown begins; stale callbacks cannot unlock/restart |
| O10 | Modeless Designer close/Escape/main-window close | Dirty edits can cancel close; active/unresolved host retains supervision; inactive view detaches and is deleted |
| O11 | Whole-chart preflight and default commissioning gate | Unsupported later action or unconfirmed CODESYS motion axis blocks before the first output; closed gate sends no request |
| O12 | Legacy command/Teach/Home while hosted chart waits for DI | One producer remains; no manual action, legacy Sequence or backend switch bypasses the host lease |

## Target cases — explicit authority required

Authorize board flash, PLC download, Enable, motion and live output writes separately as applicable. Record the exact authorized operation and equipment condition. Do not run a physical fault-injection case just because an offline case passed.

| ID | Target case | Required result/evidence |
|---|---|---|
| T01 | Read-only paired-artifact baseline | Genuine map8/schema1, nonzero boot nonce, acquisition sequence/timestamp and coherent image/quality/age on Direct and OPC UA paths |
| T02 | Acquisition and transport timing under intended load | Distribution/max observed source gap, receipt gap, RTT/cache residence, input age and input-to-transition latency; no inferred short-pulse guarantee |
| T03 | Next and sensor guards with actual bound channels | LOW/release-to-arm and stable-level behavior match chart configuration; capture source evidence and transition cause |
| T04 | Approved minimal motion action | Controller acceptance, correlated terminal DONE and settled feedback recorded distinctly; no advance on transport ACK |
| T05 | Approved relay output plus sensor confirmation | Output request/ACK separate from physical process feedback; no claim that ACK proves vacuum pickup or contact state |
| T06 | Approved STOP/input-loss/timeout interruption | Existing safety closure and terminal or unresolved result observed; no automatic action restart/replay |
| T07 | Approved disconnect/reconnect and controller boot change | New disarmed session, old run invalidated, old edge history unusable; no automatic enable or output restoration |
| T08 | CODESYS path parity | Raw DI identity preserved through PSoC→PLC→OPC UA→Studio; no FC02/FC04 field splicing; existing watchdog remains met |
| T09 | PLC-owned SFC, only after its implementation/build gates | Transition decisions originate in the PLC, Studio supervises only; ownership/upload/hash/STOP identities and capability are verified separately |

## Evidence record

For every case record: case ID; artifact IDs; owner/backend; chart/bindings; preconditions; authorization (target only); start/end timestamps; expected result; observed result; raw logs/event journal; measured bounds; verdict; reviewer; unresolved limitations. Never replace a missing measurement with zero. Keep SOURCE, OFFLINE_TESTED, BUILD_VERIFIED, ARTIFACT_VERIFIED and TARGET_VERIFIED distinct.

No complete matrix row is marked passed yet. Focused source-runtime/UI/adapter evidence is recorded in `HANDOFF.md` and `tools/scara_studio/build_logs/sfc_focused_20261023_*.log`; remaining panel correlation/readiness cases and integrated regression are pending. Final capability changes require the actual results and independent review, not this checklist.
