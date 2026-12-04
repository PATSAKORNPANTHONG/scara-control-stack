from __future__ import annotations

import asyncio
import socket

import pytest
from asyncua import Client, Server, ua
from scara_studio.opcua_monitor import (
    OpcUaLiveStatusAdapter,
    OpcUaMonitorError,
    OpcUaReadOnlySession,
)
from scara_studio.protocol import ControlResult
from test_legacy_telemetry import legacy_words

_MONITOR_SIGNATURE = "SCARA_STUDIO_OPCUA_MONITOR_V1"


def _runtime_words() -> tuple[int, ...]:
    """Build a valid runtime window using the existing wire contract."""
    words = [0] * 64
    words[0:4] = [0x5254, 1, 0, 2]
    words[4:6] = [0, 55]  # Same PLC boot identity as the paired control window.
    words[14] = 1  # READY.
    words[16] = 0xFFFF
    words[24] = 0xFFFF
    words[38:44] = [0, 1234, 0xFFFF, 0xFFFE, 0, 3000]
    words[56:58] = [0, 1234]
    words[62:64] = [0, 2]
    return tuple(words)


def _monitor_words(*, generation: int = 2, mutation: int = 0) -> tuple[int, ...]:
    control = ControlResult(
        capabilities=0,
        max_instructions=256,
        instruction_words=24,
        max_chunk_words=120,
        boot_id=55,
        session_id=0,
        completed_request_id=0,
        result=0,
        reason=0,
        staging_upload_id=0,
        next_chunk_index=0,
        received_words=0,
        active_revision=0,
        active_crc32=0,
        calibration_fingerprint=0,
        tool_fingerprint=0,
        command_owner=0,
        lease_remaining_ms=0,
        heartbeat_token=0,
        upload_state=0,
    )
    control_words = control.to_snapshot_words(generation=2)
    runtime = list(_runtime_words())
    legacy = legacy_words()
    # A changing legacy value under a repeated outer generation must not make
    # the read look newly published.
    legacy[8] = (legacy[8] + mutation) & 0xFFFF
    marker = (generation >> 16, generation & 0xFFFF)
    return (
        0x534F,
        1,
        *marker,
        *control_words,
        *runtime,
        *legacy,
        *marker,
    )


def _ephemeral_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


async def _start_server(case: str = "valid"):
    server = Server()
    await server.init()
    port = _ephemeral_loopback_port()
    endpoint = f"opc.tcp://127.0.0.1:{port}/scara-studio-monitor-test/"
    server.set_endpoint(endpoint)
    namespace = await server.register_namespace("urn:scara:studio:monitor-integration-test")

    string_alias = await server.get_node(ua.ObjectIds.String).add_data_type(
        ua.NodeId(3013, namespace), "MonitorSignatureString"
    )
    word_alias = await server.get_node(ua.ObjectIds.UInt16).add_data_type(
        ua.NodeId(3014, namespace), "MonitorWord"
    )
    gvl = await server.nodes.objects.add_object(namespace, "GVL_SCARA_OPCUA")
    signature = None
    frame = None

    if case != "missing_signature":
        signature_value = (
            "SCARA_STUDIO_OPCUA_MONITOR_V0"
            if case == "wrong_signature"
            else 0 if case == "signature_wrong_type" else _MONITOR_SIGNATURE
        )
        signature_type = ua.ObjectIds.Int32 if case == "signature_wrong_type" else string_alias.nodeid
        signature = await gvl.add_variable(
            namespace,
            "InterfaceSignature",
            signature_value,
            varianttype=(ua.VariantType.Int32 if case == "signature_wrong_type" else ua.VariantType.String),
            datatype=signature_type,
        )
        await signature.set_writable(case == "signature_writable")

    if case != "missing_frame":
        words = list(_monitor_words())
        if case == "bad_magic":
            words[0] ^= 1
        elif case == "bad_version":
            words[1] += 1
        elif case == "short_frame":
            words.pop()
        elif case == "zero_generation":
            words[2:4] = words[216:218] = [0, 0]
        elif case == "odd_generation":
            words[2:4] = words[216:218] = [0, 3]
        elif case == "torn_generation":
            words[216:218] = [0, 4]

        frame_datatype = (
            ua.ObjectIds.Int32 if case == "frame_wrong_datatype" else word_alias.nodeid
        )
        frame_variant = (
            ua.VariantType.UInt32 if case == "frame_wrong_variant" else ua.VariantType.UInt16
        )
        frame_value = words
        if case == "scalar_frame":
            frame_value = 0x534F
        frame = await gvl.add_variable(
            namespace,
            "MonitorFrame",
            frame_value,
            varianttype=frame_variant,
            datatype=frame_datatype,
        )
        if case != "scalar_frame":
            await frame.write_value_rank(ua.ValueRank.OneDimension)
            await frame.write_array_dimensions([len(words)])
        await frame.set_writable(case == "frame_writable")

    await server.start()

    if case == "bad_signature_quality" and signature is not None:
        value = ua.DataValue(
            ua.Variant(_MONITOR_SIGNATURE, ua.VariantType.String),
            ua.StatusCode(ua.StatusCodes.BadOutOfService),
        )
        await signature.write_attribute(ua.AttributeIds.Value, value)
    elif case == "bad_frame_quality" and frame is not None:
        value = ua.DataValue(
            ua.Variant(list(_monitor_words()), ua.VariantType.UInt16),
            ua.StatusCode(ua.StatusCodes.BadOutOfService),
        )
        await frame.write_attribute(ua.AttributeIds.Value, value)

    return server, endpoint, signature, frame


async def _stop_server(server: Server) -> None:
    await server.stop()


def test_asyncua_server_roundtrips_derived_read_only_monitor_frame_and_reconnects():
    async def run() -> None:
        server, endpoint, _signature_node, frame_node = await _start_server()
        client = Client(endpoint, timeout=3.0)
        session = OpcUaReadOnlySession(client, ua)
        try:
            connected = await asyncio.wait_for(session.connect(), timeout=5.0)
            assert connected.generation == 2
            assert connected.control.boot_id == 55
            assert connected.control.snapshot_generation == 2
            assert connected.runtime.boot_id == 55
            assert connected.runtime.generation == 2
            assert connected.runtime.uptime_ms == 1234
            assert connected.telemetry.state == 3
            assert connected.telemetry.sequence == 44
            assert connected.telemetry.axes[0].actual_counts == -123456
            assert connected.telemetry.digital_inputs == 0x8001
            assert connected.telemetry.ina[0].current_ma == pytest.approx(12.345)
            assert connected.telemetry.snapshot_atomic is False
            assert len(connected.words) == 218

            clock = [10.0]
            status_adapter = OpcUaLiveStatusAdapter(connected, clock=lambda: clock[0])
            live_status = status_adapter.connect(connected)
            assert live_status.control.boot_id == 55
            assert live_status.runtime.uptime_ms == 1234
            assert live_status.snapshot_age_ms(10.0) == 0

            first_published_at = connected.outer_changed_monotonic_s
            repeated_words = _monitor_words(generation=2)
            await frame_node.write_value(ua.Variant(list(repeated_words), ua.VariantType.UInt16))
            repeated = await session.read_frame()

            assert repeated.generation == connected.generation
            assert repeated.outer_changed_monotonic_s == first_published_at
            assert repeated.telemetry.sequence == connected.telemetry.sequence
            assert repeated.telemetry.received_monotonic_s == first_published_at

            clock[0] = 10.6
            repeated_status = status_adapter.poll(repeated)
            assert repeated_status.received_monotonic_s == 10.6
            assert repeated_status.snapshot_age_ms(10.6) == pytest.approx(600)

            # Changed payload requires a new publication generation.
            await frame_node.write_value(ua.Variant(
                list(_monitor_words(generation=2, mutation=1)), ua.VariantType.UInt16
            ))
            with pytest.raises(OpcUaMonitorError, match="without an outer generation"):
                await session.read_frame()
            await frame_node.write_value(ua.Variant(
                list(_monitor_words(generation=4, mutation=1)), ua.VariantType.UInt16
            ))
            advanced = await session.read_frame()
            assert advanced.generation == 4
            assert advanced.telemetry.sequence == 45

            await session.close()
            replacement_client = Client(endpoint, timeout=3.0)
            replacement = OpcUaReadOnlySession(replacement_client, ua)
            try:
                reconnected = await asyncio.wait_for(replacement.connect(), timeout=5.0)
                assert reconnected.generation == 4
                assert reconnected.telemetry.sequence == 45
            finally:
                await replacement.close()
            status_adapter.close()
        finally:
            await session.close()
            await _stop_server(server)

    asyncio.run(run())


@pytest.mark.parametrize(
    "case",
    [
        "missing_signature",
        "missing_frame",
        "wrong_signature",
        "signature_wrong_type",
        "bad_signature_quality",
        "bad_frame_quality",
        "signature_writable",
        "frame_writable",
        "frame_wrong_datatype",
        "frame_wrong_variant",
        "bad_magic",
        "bad_version",
        "short_frame",
        "scalar_frame",
        "zero_generation",
        "odd_generation",
        "torn_generation",
    ],
)
def test_asyncua_server_rejects_invalid_monitor_contract(case: str):
    async def run() -> None:
        server, endpoint, _signature_node, _frame_node = await _start_server(case)
        session = OpcUaReadOnlySession(Client(endpoint, timeout=3.0), ua)
        try:
            with pytest.raises(OpcUaMonitorError):
                await asyncio.wait_for(session.connect(), timeout=5.0)
        finally:
            await session.close()
            await _stop_server(server)

    asyncio.run(run())
