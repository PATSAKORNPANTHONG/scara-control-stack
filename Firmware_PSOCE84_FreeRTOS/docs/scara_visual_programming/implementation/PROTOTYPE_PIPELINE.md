# Prototype pipeline plan — 2026-10-10

The user's revised priority is a working single-station prototype. The first
delivery is CODESYS → Modbus FC04 → SCARA Studio → visible, updating values.
Persistence commissioning is no longer a prerequisite for viewing diagnostics.

| Step | Deliverable | Acceptance |
| --- | --- | --- |
| 1: Connect and observe | Existing v56/v57 map, localhost port 1503, Unit 255; read-only prototype monitor | GUI connects with BootId 0/capabilities 0, uptime and generation update; unavailable/stale data remain clearly labelled |
| 2: SoftPLC program pipeline | Compile a small recipe, transfer and execute against a controller-only test backend | Observe a short WAIT/END program and one correlated completion on SoftPLC; define the minimal transfer contract before implementation |
| 3: Physical station | Add one tested command and its actual feedback at a time | Separately authorized station test, starting with STOP/disconnect behavior and one axis or output |
| 4: Expand | Durable identity/settings, multi-session arbitration and broader production hardening | Add only after the preceding pipeline works and the requirement is demonstrated |

## Step 1 scope

Source milestone passed on 2026-10-10: the actual Qt Monitor read changing
runtime generations 230404 → 230506 → 230608 from the local SoftPLC with
BootId 0. Final regression: 770 passed, 1 skipped. Independent source audit:
PASS_WITH_NOTES. Candidate 0.1.7 also passed build-host package audit and an
8-second offline startup smoke; installed/live candidate testing remains open.
See HANDOFF.md and
`evidence/prototype_monitor_live_ui_final_20261010.jsonl`.

- Connect reads the existing control/runtime FC04 windows. When both boot IDs
  are zero and capabilities are zero, the monitor reports a prototype connection
  and displays the frames independently. No persistent-variable scratch project,
  HELLO/session, owner, profile, or retained-settings transaction is required.
- The raw map is still decoded by magic/version, lengths and per-frame generation
  markers, so malformed bytes do not become plausible telemetry. The GUI shows
  the raw DI bitmap with its quality and displays pose only when feedback says it
  is available. Repeating the same frame does not make it fresh.
- Prototype status does not authorize settings Apply, machine binding, teach
  capture from an unvalidated identity, source highlighting, or robot commands.
  These are outside this delivery. Existing simulation editing and recipes work.
- The current CODESYS project can stay as it is for this step. BootId 0 is shown
  as uncommissioned rather than disconnecting the read-only monitor.

## Quick check

Parameter follow-up (0.1.8 / user-loaded v59) also passed live FC04 and source
Qt GUI readback: speed 60 RPM, acceleration 100, Home offsets
[-54000, 197000, 700000] counts. Controller Parameters → Read current settings
displays actual CRC-validated payload; editing/Apply remain closed. Successful
installed 0.1.8 readback and PSoC feedback are separate remaining checks.

In SCARA Studio 0.1.7, open Monitor, use host `127.0.0.1`, port `1503`, Unit `255`,
then Connect. Expect a prototype/read-only label and changing uptime/generation.
Without PSoC feedback, position and DI quality may correctly be unavailable.

The bounded source probe uses the project Python environment:

```powershell
& .\tmp\scara_studio_venv\Scripts\python.exe .\tools\scara_studio\probe_connection.py
```

It sends only FC04 reads, reports three samples, and exits. A successful result
is `CONNECTED_AND_UPDATING`; zero boot IDs do not reject prototype telemetry.
