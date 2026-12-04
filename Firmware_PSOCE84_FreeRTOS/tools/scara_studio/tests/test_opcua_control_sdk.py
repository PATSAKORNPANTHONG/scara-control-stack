"""Real SDK contract against an isolated server; never contacts a PLC."""

from __future__ import annotations

import asyncio
import socket

import pytest
from asyncua import Server, ua
from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_SIGNATURE,
    INTERFACE_VERSION,
    OP_ACQUIRE,
    ControlFrameTracker,
    OpcUaControlClient,
    OpcUaControlError,
    OpcUaControlFrameBusyError,
    OpcUaControlSchemaError,
    OpcUaControlService,
    encode_request,
)


def _read_retry_client(frames, *, rpc_seconds=0.01):
    clock = [10.0]
    reads = []
    client = OpcUaControlClient("opc.tcp://127.0.0.1:4840", clock=lambda: clock[0])
    client._connected = True
    client._nodes = {}
    client._ua = object()

    def read_value(name, _variant):
        if name == "InterfaceSignature":
            return INTERFACE_SIGNATURE
        reads.append(name)
        clock[0] += rpc_seconds
        return frames[min(len(reads) - 1, len(frames) - 1)]

    client.read_value = read_value
    return client, reads


def _read_retry_frame(begin=2, end=2):
    words = [0] * 160
    words[0:4] = [0x5344, 1, 0, begin]
    words[15] = 100
    words[158:160] = [0, end]
    return words


def _telemetry_image(
    *, ir58=100, ina_ages=(8, 40, 72), status_ages=(8, 40, 72), position_age=70
):
    words = [0] * 125
    words[58] = ir58
    words[80] = 7
    words[87:90] = ina_ages
    words[91:94] = status_ages
    words[96] = 1
    words[99] = 0x0007
    words[106:109] = [1, 1, 1]
    words[120] = position_age
    return words


def _telemetry_control_frame(*, generation, gateway_age_ms, raw_words):
    assert len(raw_words) == 125
    words = [0] * FRAME_WORDS
    generation_words = [(generation >> 16) & 0xFFFF, generation & 0xFFFF]
    words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    words[2:4] = generation_words
    words[15] = gateway_age_ms
    words[16:141] = raw_words
    words[158:160] = generation_words
    return words


def test_outer_generations_do_not_restamp_an_unchanged_ir58_image():
    tracker = ControlFrameTracker()
    raw = _telemetry_image(ir58=43805)
    samples = ((0.00, 100), (0.08, 180), (0.16, 260), (0.24, 340), (0.32, 420))

    received_times = []
    for index, (elapsed_s, gateway_age_ms) in enumerate(samples):
        frame = tracker.observe(
            _telemetry_control_frame(
                generation=2 + 2 * index,
                gateway_age_ms=gateway_age_ms,
                raw_words=raw,
            ),
            observed_monotonic_s=10.0 + elapsed_s,
        )
        assert frame.raw_words[58] == 43805
        received_times.append(frame.raw_received_monotonic_s)

    assert received_times == pytest.approx([9.9] * len(samples))

    updated_raw = list(raw)
    updated_raw[58] += 1
    updated = tracker.observe(
        _telemetry_control_frame(
            generation=12,
            gateway_age_ms=100,
            raw_words=updated_raw,
        ),
        observed_monotonic_s=10.4,
    )
    assert updated.raw_words[58] == 43806
    assert updated.raw_received_monotonic_s == pytest.approx(10.3)
    assert updated.raw_received_monotonic_s > received_times[-1]


def test_opcua_snapshot_keeps_gateway_and_source_ages_distinct_until_new_ir58_image():
    now = [100.0]

    class _ClientGeneration:
        connection_generation = 1

    tracker = ControlFrameTracker(clock=lambda: now[0])
    service = OpcUaControlService(
        _ClientGeneration(), clock=lambda: now[0], sleeper=lambda _delay: None
    )
    raw = _telemetry_image(ir58=43805)
    source_age_offsets = (87, 88, 89, 91, 92, 93, 120)

    def observe(generation, observed_s, gateway_age_ms, image):
        now[0] = observed_s
        frame = tracker.observe(
            _telemetry_control_frame(
                generation=generation,
                gateway_age_ms=gateway_age_ms,
                raw_words=image,
            ),
            observed_monotonic_s=observed_s,
        )
        return frame, service._snapshot_from_frame(frame)

    # FEEDBACK_MAX_AGE_MS is 700 ms. Start near that limit so the next
    # generation can make source samples stale while gateway receipt age stays fresh.
    fresh_frame, fresh = observe(2, 100.0, 601, raw)
    assert fresh.required_motion_data_fresh(100.0)
    assert all(fresh.motion_fresh(axis, 100.0) for axis in range(3))
    for offset in source_age_offsets:
        assert fresh.effective_source_age_ms(offset, 100.0) == pytest.approx(
            raw[offset] + fresh_frame.gateway_age_ms, abs=1
        )

    # A newer PLC seqlock generation still carries the old image. Frame[15]
    # advances with time, so its inferred source receipt does not get renewed.
    source_stale_frame, source_stale = observe(4, 100.08, 681, raw)
    assert source_stale_frame.raw_words[58] == fresh_frame.raw_words[58] == 43805
    assert source_stale_frame.raw_received_monotonic_s == pytest.approx(
        fresh_frame.raw_received_monotonic_s
    )
    assert source_stale.required_motion_data_fresh(100.08)
    assert not any(source_stale.motion_fresh(axis, 100.08) for axis in range(3))
    for offset in source_age_offsets:
        assert source_stale.effective_source_age_ms(offset, 100.08) == pytest.approx(
            raw[offset] + source_stale_frame.gateway_age_ms, abs=1
        )

    stale_frame, stale = observe(6, 100.10, 701, raw)
    assert stale_frame.raw_words[58] == 43805
    assert stale_frame.raw_received_monotonic_s == pytest.approx(
        fresh_frame.raw_received_monotonic_s
    )
    assert not stale.required_motion_data_fresh(100.10)
    assert not stale.input_word_fresh(120, 100.10)

    still_stale_frame, still_stale = observe(8, 100.18, 781, raw)
    assert still_stale_frame.raw_words[58] == 43805
    assert still_stale_frame.raw_received_monotonic_s == pytest.approx(
        fresh_frame.raw_received_monotonic_s
    )
    assert not still_stale.required_motion_data_fresh(100.18)

    updated_raw = list(raw)
    updated_raw[58] += 1
    updated_frame, recovered = observe(10, 100.4, 100, updated_raw)
    assert updated_frame.raw_words[58] == 43806
    assert updated_frame.raw_received_monotonic_s > still_stale_frame.raw_received_monotonic_s
    assert recovered.required_motion_data_fresh(100.4)
    assert all(recovered.motion_fresh(axis, 100.4) for axis in range(3))
    for offset in source_age_offsets:
        assert recovered.effective_source_age_ms(offset, 100.4) == pytest.approx(
            updated_raw[offset] + updated_frame.gateway_age_ms, abs=1
        )


@pytest.mark.parametrize("begin,end", [(0, 0), (3, 3), (2, 4)])
def test_publication_overlap_retries_only_the_frame_read(begin, end):
    client, reads = _read_retry_client([
        _read_retry_frame(begin, end), _read_retry_frame(4, 4),
    ])
    frame = client.read_frame()
    assert reads == ["Frame", "Frame"]
    assert frame.generation == 4
    assert frame.outer_changed_monotonic_s == pytest.approx(10.01)
    assert frame.raw_received_monotonic_s == pytest.approx(9.91)


@pytest.mark.parametrize("rpc_seconds,expected_reads", [(0.01, 3), (0.15, 1)])
def test_publication_overlap_has_attempt_and_elapsed_bounds(rpc_seconds, expected_reads):
    client, reads = _read_retry_client([_read_retry_frame(3, 3)], rpc_seconds=rpc_seconds)
    with pytest.raises(OpcUaControlFrameBusyError, match="begin=3, end=3"):
        client.read_frame()
    assert len(reads) == expected_reads
    assert client._tracker._generation is None


def test_nonpublication_schema_error_is_not_retried():
    bad = _read_retry_frame()
    bad[0] = 0
    client, reads = _read_retry_client([bad, _read_retry_frame(4, 4)])
    with pytest.raises(OpcUaControlSchemaError, match="magic/version"):
        client.read_frame()
    assert reads == ["Frame"]


def test_frame_rpc_wait_does_not_refresh_the_source_receipt_time():
    clock = [10.0]
    client = OpcUaControlClient("opc.tcp://127.0.0.1:4840", clock=lambda: clock[0])
    client._connected = True
    client._nodes = {}
    client._ua = object()
    words = [0] * 160
    words[0:4] = [0x5344, 1, 0, 2]
    words[15] = 100
    words[158:160] = [0, 2]

    def read_value(name, _variant):
        if name == "InterfaceSignature":
            return INTERFACE_SIGNATURE
        clock[0] += 0.3
        return words

    client.read_value = read_value
    first = client.read_frame()
    assert first.outer_changed_monotonic_s == 10.0
    assert first.raw_received_monotonic_s == pytest.approx(9.9)
    repeated = client.read_frame()
    assert repeated.outer_changed_monotonic_s == first.outer_changed_monotonic_s
    assert repeated.raw_received_monotonic_s == first.raw_received_monotonic_s


@pytest.mark.parametrize("dashboard_access", [None, False, True], ids=["absent", "read-only", "writable"])
def test_sync_control_sdk_validates_schema_and_writes_typed_mailbox(dashboard_access):
    async def run():
        server = Server()
        await server.init()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        endpoint = f"opc.tcp://127.0.0.1:{port}/isolated-control-test/"
        server.set_endpoint(endpoint)
        namespace = await server.register_namespace("urn:scara:isolated-control-test")
        gvl = await server.nodes.objects.add_object(namespace, "GVL_SCARA_OPCUA_CONTROL")
        words = [0] * 160
        words[0:4] = [0x5344, 1, 0, 2]
        words[15] = 0xFFFF
        words[158:160] = [0, 2]
        definitions = {
            "InterfaceSignature": (INTERFACE_SIGNATURE, ua.VariantType.String, False),
            "Request": ([0] * 32, ua.VariantType.UInt16, True),
            "CommitId": (40, ua.VariantType.UInt32, True),
            "Heartbeat": ([0] * 4, ua.VariantType.UInt16, True),
            "StopId": (10, ua.VariantType.UInt32, True),
            "Frame": (words, ua.VariantType.UInt16, False),
            "PayloadFrame": ([0] * 32, ua.VariantType.UInt16, False),
        }
        if dashboard_access is not None:
            definitions["DashboardZeroCounts"] = ([-54000, 187000, 650000], ua.VariantType.Int32, dashboard_access)
        nodes = {}
        for name, (value, variant_type, writable) in definitions.items():
            node = await gvl.add_variable(namespace, name, value, varianttype=variant_type)
            if isinstance(value, list):
                await node.write_value_rank(ua.ValueRank.OneDimension)
                await node.write_array_dimensions([len(value)])
            await node.set_writable(writable)
            nodes[name] = node
        if dashboard_access is False:
            weights = await server.nodes.objects.add_object(namespace, "GVL_SCARA_PAYLOAD_WEIGHT")
            offset = await weights.add_variable(namespace, "PayloadOffsetMg", -60_000, ua.VariantType.Int32)
            await offset.write_value_rank(ua.ValueRank.Scalar)
            await offset.set_writable()
            await weights.add_variable(namespace, "PayloadRawWeightG", 200.0, ua.VariantType.Double)
            await weights.add_variable(namespace, "PayloadAdjustedWeightG", 140.0, ua.VariantType.Double)
            await weights.add_variable(namespace, "PayloadWeightValid", True, ua.VariantType.Boolean)
        await server.start()
        client = OpcUaControlClient(endpoint)
        try:
            if dashboard_access is True:
                with pytest.raises(OpcUaControlSchemaError, match="DashboardZeroCounts UserAccessLevel"):
                    await asyncio.wait_for(asyncio.to_thread(client.connect), 10)
                return
            # Run synchronous SDK calls outside the server's event-loop thread.
            frame = await asyncio.wait_for(asyncio.to_thread(client.connect), 10)
            assert frame.generation == 2
            if dashboard_access is False:
                assert await asyncio.to_thread(client.read_payload_observation) == ([0] * 32, -60_000)
                await asyncio.to_thread(client.write_payload_offset, -12_345)
                assert await offset.read_value() == -12_345
                assert await asyncio.to_thread(client.read_payload_observation) == ([0] * 32, -12_345)
                with pytest.raises(ValueError, match="between"):
                    await asyncio.to_thread(client.write_payload_offset, 1 << 31)
                assert await offset.read_value() == -12_345
            else:
                assert await asyncio.to_thread(client.read_payload_observation) == ([0] * 32, None)
                with pytest.raises(OpcUaControlError, match="does not expose"):
                    await asyncio.to_thread(client.write_payload_offset, -60_000)
            assert await asyncio.to_thread(client.read_commit_id) == 40
            request = encode_request(session_id=123, request_id=41, operation=OP_ACQUIRE)
            await asyncio.wait_for(asyncio.to_thread(client.write_request, request, 41), 5)
            assert await nodes["Request"].read_value() == list(request)
            assert await nodes["CommitId"].read_value() == 41
            await asyncio.to_thread(client.write_heartbeat, (0, 123, 0, 1))
            assert await nodes["Heartbeat"].read_value() == [0, 123, 0, 1]
            assert await asyncio.to_thread(client.pulse_best_effort_stop) == 11
            assert await nodes["StopId"].read_value() == 11
        finally:
            await asyncio.wait_for(asyncio.to_thread(client.close), 10)
            await server.stop()

    asyncio.run(run())
