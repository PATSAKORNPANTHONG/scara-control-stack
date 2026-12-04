# Example Program

`pick_place.simulation.json` is an offline source-document fixture, not a machine commissioning recipe.

The program contains a finite Repeat of three pick-and-place passes. Each pass has ten executable blocks. The proposed compiler therefore emits **31 instructions including END**, a **760-WORD / 1,520-byte image**, and **seven upload chunks** at 120 WORDs per chunk; the last chunk has 40 valid WORDs.

All coordinates are in millimetres. DO1/DI1, Z heights, points, speed, and tool polarity are example values. `simulation_only` is true and `machine_binding` is null, so a live upload must be refused until the document is deliberately reviewed and rebound to the installed machine.

For the normal simulation demonstration, the backend may use a documented fixture that makes the vacuum-success DI true 100 ms after Vacuum ON and false after Vacuum OFF. Also provide a simulation control that suppresses that transition to demonstrate Wait DI timeout. This automatic sensor response is a simulation model, never live controller logic.

Expected behavior:

1. Move above the pick position and descend in Z.
2. Command vacuum ON and wait for the simulated DI to remain true for 50 ms.
3. Lift to travel height, transfer in XY, and descend to place height.
4. Command vacuum OFF, wait 200 ms, and lift.
5. Repeat three times, then report DONE for the run.

The active source card and occurrence should be highlighted correctly in every pass. A source card is represented once in the editor even when its compiled instruction occurs several times.
