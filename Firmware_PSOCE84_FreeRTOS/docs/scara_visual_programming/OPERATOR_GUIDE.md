# SCARA Studio operator guide (current prototype)

## 1. Start safely

Open SCARA Studio. It starts in **Simulation Only** mode, loads a sample
program, and does not connect to CODESYS or the PSoC. The preview is an
endpoint illustration; it is not a reachability, collision, or safety-envelope
check.

## 2. Create and simulate a recipe

1. Select **New** or **Open…**. New files can be saved under the user's
   `Documents/SCARA Studio` folder; Save uses that folder by default.
2. Use the sequence editor to add/reorder operation cards and edit their
   parameters. Named positions are in millimetres. Available semantic blocks
   include Move to Point, Move Z, Vacuum, Vacuum Cycle, Set DO, Set AO, Wait,
   Wait for DI, and finite Repeat.
3. **Vacuum Cycle** is an authoring/simulation macro over generic DO1–3:
   Suction sets DO3 OFF, DO1/DO2 ON, waits 300 ms by default, then leaves
   suction active until an explicit Hold or Release block. Hold sets DO1–3
   OFF; Release sets DO1/2 OFF and DO3 ON. The dwell is elapsed program time,
   not pneumatic confirmation. The installed DO wiring,
   polarity, and valve assignment have not been commissioned, and SCARA
   Studio's physical output gate remains closed. Use this block in simulation
   until the I/O mapping and tool response are commissioned.
4. Select **Validate** to check references and limits. **Compile preview** only
   creates a local instruction preview; it does not upload anything.
5. Select **Run simulation**, **Step**, **Pause/Resume**, **Stop**, or **Reset**
   to exercise the draft in the virtual backend. DI checkboxes and injected
   faults are virtual simulation inputs. They never change physical I/O.
6. Save the draft and reopen it to continue editing. Draft changes remain
   separate from simulator state and any PLC status display.

## 3. Read-only PLC status (not commissioned)

The **Connect PLC status · read-only** button is opt-in. Version 0.1.7 uses
`127.0.0.1:1503`, Unit ID **255**, at a 500 ms polling interval. The existing
v56/v57 visual-program map can be observed while BootId and capabilities are
zero. The GUI labels this **Prototype · read-only · boot identity unavailable**
and shows the uptime, frame generation, raw DI bitmap and its quality. No
persistent-variable template or commissioning is required to view this data.

The current Control Win endpoint passed a bounded FC04-only connection check
on 2026-10-10: three runtime generations and uptimes increased. Position and DI
quality were unavailable, consistent with missing PSoC feedback; zero raw DI
does not establish a valid all-OFF measurement. If data stop changing, the GUI
marks the snapshot stale. A malformed response or disconnected endpoint still
reports unavailable.

Prototype reads do not send FC16, HELLO, uploads, drive-enable or motion requests.
Source-step correlation, profile binding, retained Apply and PLC teach capture
remain unavailable for this uncommissioned data. The separate legacy telemetry
button reads port 1502 at Unit ID 1.

Select **Teach** to capture a point from the current PLC pose. Capture is
enabled only when the pose and calibration checks pass and the control snapshot
has a valid generation marker. **Capture live pose** adds a named point to the
local recipe; **Insert captured point as Move** adds one undoable sequence
block. Use **Save** to persist the recipe file. The workflow only records
feedback that already exists; it does not release the motors or physically
hand-guide the arm.

The **Physical Controls** and Teach hand-guiding controls remain disabled. The
available legacy “Release” operation disables the drives, without brake-release
confirmation or force feedback, and is not a safe hand-guiding implementation.

### Prototype parameter viewing (Studio 0.1.8 / CODESYS v59)

Connect the Controller Monitor at `127.0.0.1:1503`, Unit `255`, then open
**Controller Parameters** and choose **Read current settings · FC04**.
The prototype snapshot displays actual speed, acceleration, calibration and
three signed Home offsets without requiring commissioning. CRC, frame
generation and parameter ranges are still validated. Editing and Apply remain
disabled for this read-only prototype snapshot.

The user-loaded v59 target was read back successfully: 60 RPM, acceleration
100, Home offsets -54000 / 197000 / 700000 counts. These are test observations,
not values to overwrite another station with. Older projects may report that
parameter data is not published. Failed reads/disconnects mark prior displayed
values last-known/stale; they do not confirm the current PLC parameters.

## 4. Physical operation

This prototype is not a physical robot HMI and must not be used to operate the
robot. Its **PHYSICAL CONTROLS** panel displays Home + Offset, J1–J3 Jog ±,
and Drive Enable/Disable buttons, but every button is disabled and has no
machine command handler. The Teach workspace's motor-release/hand-guiding
button is also disabled. Commissioning and the live command gate are not
available in this prototype. Direct DO/AO controls are also not available in
SCARA Studio. The separate legacy Python HMI has
physical-control buttons and is not part of this application. The Virtual
Cell's bounded X/Y/Z Jog buttons move only the simulated endpoint; they do
not home, enable, or move machine axes. The app's **Stop** button stops only
the simulation. For a real machine, use the machine's approved safety controls
and independent physical E-stop procedure. Do not infer a safe workspace from
the drawing.

## Direct PSoC Home Speed (Studio source 0.1.63)

This section describes the current Direct PSoC settings path; the older prototype/PLC sections above are historical and do not describe this new tab.

1. Stop other control producers, close the legacy Direct GUI, select **Direct PSoC**, connect, and enable the Studio controls using the existing confirmation.
2. Open **Home Speed**. Enter the requested motor RPM for J1, J2 and J3 (1–3000 RPM each). Initial 60/60/180 values are requested defaults, not measurements read from the drives.
3. Select **Write HmSpeed (no movement)** and check all three RPM values in the confirmation. The app reads fresh Home Config and writes each axis in order, waiting for the exact correlated DONE at each step. It sends no Home or Move command.
4. Wait for each axis to show its confirmed write. A failed/interrupted sequence stops; it does not undo prior successful axes or retry uncertain writes. Confirmed values are scoped to this connection and are not numerical drive readback.

The tab and its matching Controller-tree entry are available only in Direct PSoC mode. Studio 0.1.62 fixes the navigation refresh that previously returned Home Speed to Drives. Home+Offset's **Offset RPM** remains separate. Firmware and CODESYS v67 do not need rebuilding for this setting path. To use this source update, close the previous Studio instance and reopen `tools/scara_studio/Launch Source.cmd`; an older installed executable does not update automatically.

Studio 0.1.63 avoids allocating the controller's currently accepted sequence, including after sequence wrap, and logs each Home Speed config/read/write phase with axis, command, sequence and requested RPM. A failed prerequisite is reported as a Home Config read failure, not evidence that a Home Speed write was sent. No uncertain command is retried automatically.

## CODESYS count sequence readiness (Studio source 0.1.63)

### Socket recovery and upstream health (Studio source 0.1.67)

The OPC UA connection and the PLC's PSoC telemetry connection are separate stages. Studio reports upstream PSoC telemetry as unavailable/stale when the OPC UA endpoint is reachable but a supported fresh raw map is missing. The displayed data does not become fresh merely because OPC UA updates. Recovery returns to idle and does not restore cached Enable/reference confirmation or resume a program. Re-confirm the selected axes using Teach HOLD or the combined Home + Offset flow before running motion.

Firmware candidate `gateway_socket_recovery_20261021.hex` closes/reopens a socket whose TCP hardware status remains abnormal for 2 seconds. Transient states that return to LISTEN/EST clear that timer. This starts with socket-local recovery, preserves the existing watchdog and Direct recovery lock, and does not reboot the PSoC or auto-enable drives. Look for `[W5500] ... reason=ABNORMAL_STATUS sr=... dwell_ms=...` and the 10-second `[MODBUS-ADMISSION]` summary. A `Device Busy` caused by the Direct recovery lock still requires explicit operator recovery; it is not a socket-hang trigger.

Use the new firmware and restart Studio using `tools/scara_studio/Launch Source.cmd` for the combined change. The CODESYS v67 project already enables telemetry Auto-reconnect; no PLC download was made for this update. This candidate is compiled/offline tested, not commissioned on the robot.

The toolbar **Enable** acquires the OPC UA control lease. Drive enable is a separate, correlated command: use **Teach HOLD** for the axes used by the recipe and wait for confirmed completion before running. Reconnecting clears this confirmation; an earlier connection's enable is not reused. A count recipe with unconfirmed selected axes is now blocked before the runner queues commands, rather than starting and failing at its first move. I/O-only recipes do not require drive enable.

The recipe's stored execution mode must match the connected backend. Opening a Direct PSoC recipe does not silently migrate it to CODESYS. Select the intended count execution mode while disconnected, reconnect that backend, and confirm its drives. Cartesian recipes are not converted to encoder counts automatically.

### CODESYS Home + Offset and subsequent Sequence (source 0.1.66)

Home + Offset invalidates the PLC's previous drive-enable confirmation. Studio clears its cached confirmation when the correlated Home terminal frame reports that change. The combined button keeps tracking the Home command, waits for its matching DONE, then sends a fresh Teach HOLD for the selected Home axes. Wait for `Home + Offset stage=post_home_hold_done` before running the recipe. A mailbox ACK is not this completion.

If Home or the post-home HOLD fails, times out, is canceled, or loses its session/feedback, Studio stops this flow without retrying. It does not infer Enable from successful Home or an old cached value. A single-axis Home re-confirms only that axis; a recipe using other axes still needs their confirmed Enable. Firmware and the v67 PLC project do not need rebuilding for this Studio change. Close the older Studio instance and open `tools/scara_studio/Launch Source.cmd` to use the source update.

### Switching after a Direct PSoC watchdog expiry

Before switching from Direct to CODESYS, use **Disable**, wait for `FC04 keepalive released`, then disconnect. If the Direct socket was lost before that explicit release, firmware retains its Direct recovery lock. Ordinary PLC writes may receive Modbus exception6 (Device Busy) while read-only telemetry remains fresh; the PLC then reports its command ACK deadline expired. A Studio reconnect alone does not release that firmware lock.

With the machine stopped, an explicit Direct **Disable** can release the orphaned mode after SAFE is applied. If no Direct connection can be opened, an operator board reset clears the stale mode; then connect CODESYS first. Reset is an operator action and is not performed automatically. An active Direct owner cannot be displaced by another session's Disable. Keep the ownership checks in place; do not increase command deadlines to hide denied writes.

## 5. Files and diagnostics

- Recipe files: the user's `Documents/SCARA Studio` folder by default.
- Application log: Qt's per-user AppLocalDataLocation, file
  `scara_studio.log`, with three rotating backups.
- Packaging/build notes: [`tools/scara_studio/PACKAGING.md`](../../tools/scara_studio/PACKAGING.md).

Before reporting an issue, save the draft, note the app version and current
mode, and attach the relevant log lines. Do not include credentials or machine
network details in a public issue.
