# OPC UA scalar metadata compatibility fix

## Cause and scope

The user runtime returns `BadAttributeIdInvalid` when Studio reads `InterfaceSignature.ArrayDimensions`. The node is a scalar STRING. Studio incorrectly required this attribute to be readable for both scalars and arrays. OPC UA permits scalar ArrayDimensions to be null or omitted (OPC Foundation conventions: https://reference.opcfoundation.org/Mining/General/v100/docs/3.2).

`opcua_monitor.py` now accepts only BadAttributeIdInvalid (0x80350000) for this optional scalar attribute, whether asyncua raises the SDK error or returns a bad-status DataValue. This occurs only after DataType, read-only access and ValueRank=-1 validation. Existing scalar dimension-value checks still apply when present. Other failures, including permission errors, remain fatal. MonitorFrame remains rank 1 with exactly [218] dimensions and validated UInt16 payload/signature/generation/freshness.

Four regression cases cover omitted scalar dimensions as SDK exception/raw status, denial of scalar attribute access, and missing array metadata. No PLC source, project, firmware, command gates or runtime settings changed. Source candidate remains 0.1.56; close the prior process and reopen `../Launch Source.cmd` to load the correction.

## Evidence

- Source/test scoped Ruff: PASS.
- Transport/schema suite: 33 passed, `../build_logs/opcua_scalar_dimensions_transport_verified_20261019.log`.
- Integrated regression: 1576 passed, 77 failed in 144.36 seconds. Failed IDs exactly match the prior baseline (zero added/removed); known unrelated Home Config collection-error file excluded. `../build_logs/opcua_scalar_dimensions_full_verified_20261019.log`, with hash/comparison record `../build_logs/opcua_scalar_dimensions_evidence_20261019.json`. Full suite remains non-clean.
- Independent read-only review: unavailable; the requested Luna auditor hit its usage limit. No independent PASS is claimed for this fix.
- No live target access or target verification. No installer built.

The earlier `opcua_only_delivery_20261019.json` describes the preceding source snapshot; this fix changes its recorded opcua_monitor.py hash. It remains historical evidence, not a current source manifest.

Earlier attempts are retained: the broad OPC UA filter hit a Qt access violation during worker construction; initial new raw-status test fixtures used the wrong SDK DataValue constructor, then attempted assignment on a frozen dataclass. The actual installed constructor was inspected and the fixture now uses `StatusCode_`. Both failed attempts are test-harness evidence, not passing results. The first integrated run had 78 failures: the same 77 baseline IDs plus that new fixture failure. The corrected final run is recorded separately.
