# Program workflow 0.1.35 — 2026-10-13

## Behavior

Program uses the existing Direct connection/command worker for Connect, Disconnect, Arm, Disarm, ResetFault and STOP. No extra socket or automatic machine command is created. Explicit Run confirmation authorizes a validated copy with simulation_only false; saved flags remain intact. No editor physical checkbox is required. Startup is a minimal100ms Delay Direct draft with no physical action; simulator navigation and default sample logs are removed. Internal simulator support and explicit legacy files remain compatible.

The active Direct node is blue-gray and marked DIRECT. The locked editor remains readable/selectable/scrollable; mutation controls hide to expand the tree. Undo/redo, mode/drop/property edits, profile binding and Teach edits remain guarded. Teach and binding handlers reject direct invocation under lock and binding rechecks after its confirmation modal.

Both palettes show DOOn,DOOff,MoveXY,MoveZ,Delay,ForLoop,SequenceLoop. CODESYS constructors preserve single-channel DO and Cartesian pose/mm nodes; Direct preserves atomic grouped DO and encoder-count targets. CODESYS finite rootloops expand with cycle source locations within max256 instructions includingEND. Count0 continuous remains Direct-only. Existing commissioning/capability/watchdog/fault/session/STOP gates remain.

## Evidence

- Final prescribed regression:1252passed,1skipped,36.92s,exit0; `tools/scara_studio/build_logs/program_workflow_full_0_1_35_delivery_20261013.log`.
- Integrated independent audit PASS_WITH_NOTES after resolving profile/Teach lock leakage and hidden simulator child overlay. Finite compiler review passed. Skip is existing host-policy synthetic loopback, not real target verification.
- Real standalone compiler/build exit0: `tools/scara_studio/build_logs/build_windows_20261013_130711.log`, MSVC14.40.33807 HostX64/x64,Nuitka4.1.1,Python3.11.9x64. Real Inno installer compile exit0 in21.609s: `installer_program_workflow_0_1_35_20261013.log`.
- Packaged executable PE machine0x8664,subsystem2; isolated offscreen smoke from unrelatedcwd with workspace-localAPPDATA/LOCALAPPDATA alive after12s, then only ownedPID35256 stopped.8 recorded source hashes unchanged afterbuild (`program_workflow_sources_before_build_20261013.json`). This does not prove clean-host installation, update/data preservation or device integration.
- Offline screenshots1280×800 and1920×1080 at100/125/150% scale. Inspected1280 at100/150%; active row fully visible. Rendered running status was injected locally for layout evidence; no physical sequence was run by agent.

## Artifacts

| Artifact | Bytes | SHA256 |
| --- | ---: | --- |
| `tools/scara_studio/deployment/SCARAStudio-Setup-0.1.35.exe` | 30779146 | `F51CE5842269B0ED9521565D9EA05F82479E3CB151694AB2F208DDF0AAD914AE` |
| `tools/scara_studio/deployment/SCARAStudio.dist/SCARAStudio.exe` | 17114112 | `D0DE51BE86083E4A8F6524A704155CEB1D99E33C4DF13A37E833C78DBE0BA54D` |

Prior0.1.34 deployment preserved at `tools/scara_studio/build_archives/deployment.previous_20261013_130711_13720_c9345a58`.

Evidence level SOURCE/OFFLINE_TESTED/BUILD_VERIFIED/ARTIFACT_VERIFIED. No firmware modification/build/flash, PLC change/download, live controller connection/read/write, Arm/Jog/motion or installer execution was performed. Existing firmware that supports grouped DO remains the matching protocol baseline. User-reported earlier DO Sequence success is not promoted to agent TARGET_VERIFIED evidence.
