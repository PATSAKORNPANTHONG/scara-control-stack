# SFC DI acquisition identity — implementation contract candidate

2026-10-23. SOURCE design only. Map v7 remains the running baseline. No firmware, PLC or client capability is enabled by this document.

## Producer and atomic observation

The MCP23017 successful acquisition completion in `proj_cm33_ns/devices/i2c/field_i2c_service.c` is the producer. Commit the decoded DI image, source quality, age reset, acquisition sequence and source timestamp under the existing `gateway_io_map` mutex. Increment sequence only on a successful completed acquisition, including an unchanged input image. Neither a Modbus read, TLM publication nor a PLC scan advances it. I2C failure uses one atomic DI-unavailable operation to mark quality stale, age unavailable and acquisition-valid clear while preserving the last image/sequence/timestamp. The existing separate age/status calls are insufficient for this new contract.

Generate a 64-bit per-boot nonce before CM55 starts, using the locally available full Crypto TRNG, with checked enable/read/status and AP+RC health tests explicitly enabled (PDL defaults disable them). Collect two healthy32-bit draws into temporary storage; publish only after both succeed. All initialization/read waits need a finite bound; PDL Start/ReadData/Trng_Ext contain unbounded waits and must not be called directly in this path. The candidate uses a shared 2,000,000-poll budget before the RTOS tick starts, not a calibrated wall-clock deadline; startup duration still needs target measurement. Do not substitute reset flags, uptime, silicon UID, PLC BootId or zero on failure. Failed identity generation leaves physical DI guards unavailable. This nonce provides probabilistic uniqueness, not a durable never-repeat counter; a strict no-repeat requirement needs separately designed retained storage. Give this service exclusive Crypto ownership and preserve startup error handling.

## Candidate map v8 layout

Retain the 125-WORD FC04 snapshot and existing IR4 DI image, IR71 quality, IR80 map version and IR90 source age. Local map inspection identifies IR6–15 as presently unassigned. All multiregister integers are high WORD first.

| Offset | Meaning |
|---|---|
| IR6–9 | UINT64 acquisition boot nonce |
| IR10–11 | UINT32 successful acquisition sequence |
| IR12–13 | UINT32 acquisition completion uptime, milliseconds |
| IR14 | Source flags: bit0 boot identity valid; bit1 latest acquisition succeeded with valid identity (clear on acquisition error); other bits reserved zero |
| IR15 | DI source schema version, initially 1 |

Read-only map audit confirms IR6–15 are conflict-free across current setters and raw snapshots; this numeric allocation is frozen for the v8 candidate. Do not change `GATEWAY_IO_INPUT_COUNT`, silently interpret v7 reserved words, or enable partially migrated consumers. TLM1 includes these raw offsets. Because its schema1 promises fixed low-map semantics, emit schema2 for map8 while retaining the existing frame length/layout; update each reader to accept schema2 explicitly and inspect IR80. Preserve schema1 decoding for existing captures and reject unsupported schema/map combinations. The current logger does not gate IR80 and has fixed CSV headings; its decoder/header migration is required, not assumed complete.

## Consumer requirements

- Take image, quality, age, source identity, flags and both versions from one mutex-protected FC04 image. The existing legacy CODESYS FC02 DI image plus separately read FC04 metadata is insufficient for SFC evidence.
- CODESYS must propagate this PSoC identity unchanged. PLC runtime generation and PLC boot identity remain separate. Inspect the current OPC UA **control** frame as well as the legacy visual runtime frame before selecting a versioned transport extension; never assume spare words in either.
- The current OPC UA control bridge already copies all125 raw FC04 words into Frame16..140; preserve that path and migrate its explicit map7 action gate to validated map8 support. No extra control-frame slots are needed for these low-map fields. The legacy visual64-word frame cannot fit all identity fields and requires a separate versioned layout before PLC-owned SFC uses it. Never splice FC02 image into either SFC observation.
- `DIObservation` carries session, nonce, sequence, source timestamp, image, validity, source age, receipt time, map version and source schema. `InputTracker` requires an explicit expected map version. Legacy v7 cannot produce trusted SFC observations.
- Compare UINT32 sequence deltas modulo 2^32: 1..0x7fffffff is forward (including wrap), zero duplicate, larger old/ambiguous. Boot/session changes invalidate the run. Duplicate acquisitions never arm an edge or accrue stable time.
- Distinct acquisitions must span the configured stability duration with bounded source-time and receipt gaps. Add elapsed receipt time to reported source age; repeated delivery does not refresh acquisition age. Invalid quality, mismatched schema, stale data or excessive gap requests controlled STOP and a new run.
- At the Python boundary, `source_age_ms` is a conservative upper bound at local receipt: include raw source age plus full request RTT (and any additional bounded PLC/cache residence), rather than raw IR90 alone. The guard's receipt-minus-age capture estimate must be a lower bound before it can prove post-eligibility acquisition. If the OPC UA cache path cannot bound residence, physical edge/stability admission remains unavailable until that transport contract is added. Virtual sampling has zero transport delay.

## Remaining implementation and evidence

Implementation status, 2026-10-23: firmware nonce/publication and TLMschema2 now have a successful Release build; Direct and OPC UA evidence adapters plus hosted panel integration have SOURCE reviews. The v69 candidate transports all125 raw words and has saved/reopened mapping evidence, while library-resolution integration is being rebuilt separately. None of this proves source timing, entropy behavior or control on the target. Paired Studio packaging and explicitly authorized commissioning remain required before physical SFC admission. PLC-owned SFC needs its separate chart/ownership/status contract and runtime implementation. No register writes, flash, PLC download or physical actions are authorized by this contract.
