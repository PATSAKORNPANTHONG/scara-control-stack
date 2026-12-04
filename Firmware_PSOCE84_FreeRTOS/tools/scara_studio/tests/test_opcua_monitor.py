from __future__ import annotations

import asyncio
from enum import IntEnum

import pytest
from scara_studio.opcua_monitor import (
    INTERFACE_SIGNATURE,
    MONITOR_FRAME_WORDS,
    OpcUaReadOnlySession,
    OpcUaSchemaError,
    OuterFrameTracker,
    age_legacy_telemetry,
    decode_monitor_frame,
    validate_anonymous_loopback_endpoint,
)
from scara_studio.protocol import RUNTIME_MAGIC, RUNTIME_VERSION, ControlResult


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def valid_frame(generation: int = 2) -> list[int]:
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
    ).to_snapshot_words(2)

    runtime = [0] * 64
    runtime[0:4] = [RUNTIME_MAGIC, RUNTIME_VERSION, 0, 2]
    _put_u32(runtime, 4, 55)
    runtime[16] = 0xFFFF
    runtime[24] = 0xFFFF
    _put_u32(runtime, 56, 100)
    runtime[62:64] = [0, 2]

    legacy = [0] * 112
    legacy[0:2] = [0x5343, 2]
    legacy[109] = 5
    legacy[102:106] = [10, 20, 30, 40]
    legacy[106:109] = [50, 60, 70]
    words = [0] * MONITOR_FRAME_WORDS
    words[0:4] = [0x534F, 1, (generation >> 16) & 0xFFFF, generation & 0xFFFF]
    words[4:40] = control
    words[40:104] = runtime
    words[104:216] = legacy
    words[216:218] = words[2:4]
    return words


def test_decode_monitor_frame_reuses_existing_decoders_and_keeps_legacy_best_effort():
    frame = decode_monitor_frame(valid_frame(), received_monotonic_s=10.0)

    assert frame.generation == 2
    assert frame.control.boot_id == frame.runtime.boot_id == 55
    assert frame.runtime.generation == 2
    assert frame.telemetry.snapshot_atomic is False
    assert frame.telemetry.received_monotonic_s == 10.0
    assert frame.telemetry.ina[0].quality.sample_age_ms == 50


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda words: words.__setitem__(0, 0), "magic/version"),
        (lambda words: words.__setitem__(1, 2), "magic/version"),
        (lambda words: (words.__setitem__(2, 0), words.__setitem__(3, 0)), "generation"),
        (lambda words: words.__setitem__(3, 3), "generation"),
        (lambda words: words.__setitem__(217, 0), "markers"),
        (lambda words: words.__setitem__(10, True), "WORD"),
        (lambda words: words.__setitem__(104, 0), "legacy"),
    ],
)
def test_decode_monitor_frame_rejects_bad_outer_or_embedded_contract(mutate, reason):
    words = valid_frame()
    mutate(words)

    with pytest.raises((ValueError, RuntimeError), match=reason):
        decode_monitor_frame(words)


def test_outer_frame_tracker_does_not_refresh_a_repeated_generation():
    tracker = OuterFrameTracker(clock=lambda: 11.0)
    first = valid_frame(2)
    changed_at = tracker.observe(first)

    tracker.clock = lambda: 11.5
    repeated_at = tracker.observe(first)

    assert changed_at == 11.0
    assert repeated_at == 11.0


def test_outer_frame_tracker_rejects_changed_payload_with_repeated_generation():
    tracker = OuterFrameTracker(clock=lambda: 1.0)
    tracker.observe(valid_frame(2))
    changed_payload = valid_frame(2)
    changed_payload[112] ^= 1

    with pytest.raises(OpcUaSchemaError, match="changed without an outer generation"):
        tracker.observe(changed_payload)


def test_outer_frame_tracker_accepts_forward_wrap_and_rejects_rollback():
    tracker = OuterFrameTracker(clock=lambda: 1.0)
    tracker.observe(valid_frame(0xFFFF_FFFE))

    tracker.clock = lambda: 2.0
    assert tracker.observe(valid_frame(2)) == 2.0

    with pytest.raises(OpcUaSchemaError, match="moved backwards"):
        tracker.observe(valid_frame(0xFFFF_FFFE))


def test_repeated_frame_ages_legacy_sensor_quality_without_claiming_atomicity():
    frame = decode_monitor_frame(valid_frame(), received_monotonic_s=20.0)
    aged = age_legacy_telemetry(frame.telemetry, now_monotonic_s=20.6)

    assert aged.received_monotonic_s == 20.0
    assert aged.ina[0].quality.sample_age_ms == 650
    assert aged.ina[0].quality.stale is True
    assert aged.ai_quality[0].sample_age_ms == 610
    assert aged.snapshot_atomic is False


@pytest.mark.parametrize(
    "endpoint",
    [
        "opc.tcp://localhost:4840",
        "opc.tcp://127.0.0.1:4840/SCARA",
        "opc.tcp://[::1]:4840",
    ],
)
def test_validate_anonymous_loopback_endpoint_accepts_only_local_opc_tcp(endpoint):
    assert validate_anonymous_loopback_endpoint(endpoint) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://127.0.0.1:4840",
        "opc.tcp://192.168.1.20:4840",
        "opc.tcp://example.local:4840",
        "opc.tcp://user:secret@127.0.0.1:4840",
        "opc.tcp://127.0.0.1",
    ],
)
def test_validate_anonymous_loopback_endpoint_rejects_remote_or_malformed_urls(endpoint):
    with pytest.raises(ValueError):
        validate_anonymous_loopback_endpoint(endpoint)


class _FakeUA:
    class AttributeIds(IntEnum):
        UserAccessLevel = 18
        ValueRank = 15
        ArrayDimensions = 16

    class NodeClass(IntEnum):
        Object = 1
        Variable = 2
        DataType = 4

    class BrowseDirection(IntEnum):
        Inverse = 1

    class ObjectIds(IntEnum):
        HasSubtype = 45

    class VariantType(IntEnum):
        UInt16 = 5
        String = 12


class _NodeId:
    def __init__(self, namespace: int, identifier: object):
        self.NamespaceIndex = namespace
        self.Identifier = identifier

    def __str__(self):
        return f"ns={self.NamespaceIndex};i={self.Identifier}"


class _Variant:
    def __init__(self, value, variant_type):
        self.Value = value
        self.VariantType = variant_type


class _DataValue:
    def __init__(self, value, good=True):
        self.Value = value if isinstance(value, _Variant) else _Variant(value, _FakeUA.VariantType.UInt16)
        self.StatusCode = _StatusCode(good)


class _StatusCode:
    def __init__(self, good):
        self.good = good

    def is_good(self):
        return self.good


class _BrowseName:
    def __init__(self, name):
        self.Name = name
        self.NamespaceIndex = 2


class _Reference:
    def __init__(self, node):
        self.NodeId = node.nodeid
        self.NodeClass = node.node_class
        self.BrowseName = _BrowseName(node.name)


class _TypeReference:
    def __init__(self, node_id):
        self.NodeId = node_id
        self.NodeClass = _FakeUA.NodeClass.DataType


class _TypeNode:
    def __init__(self, parents):
        self.parents = parents

    async def get_references(self, *, refs, direction, nodeclassmask, includesubtypes):
        assert refs == _FakeUA.ObjectIds.HasSubtype
        assert direction == _FakeUA.BrowseDirection.Inverse
        assert nodeclassmask == _FakeUA.NodeClass.DataType
        assert includesubtypes is False
        return [_TypeReference(parent) for parent in self.parents]


class _Node:
    def __init__(
        self,
        name,
        node_class,
        value=None,
        *,
        type_id=None,
        variant_type=None,
        access=1,
        value_rank=-1,
        dimensions=None,
        good=True,
        parents=(),
    ):
        self.name = name
        self.nodeid = _NodeId(2, id(self))
        self.node_class = node_class
        self.children = []
        self.value = value
        self.type_id = type_id
        self.variant_type = variant_type
        self.access = access
        self.value_rank = value_rank
        self.dimensions = dimensions
        self.good = good
        self.parents = parents

    def add(self, child):
        self.children.append(child)
        return child

    async def get_children_descriptions(self):
        return [_Reference(child) for child in self.children]

    async def read_data_type(self):
        return _NodeId(2 if isinstance(self.type_id, str) else 0, self.type_id)

    async def read_attribute(self, attribute):
        if attribute == _FakeUA.AttributeIds.UserAccessLevel:
            return _DataValue(self.access)
        if attribute == _FakeUA.AttributeIds.ValueRank:
            return _DataValue(self.value_rank)
        if attribute == _FakeUA.AttributeIds.ArrayDimensions:
            return _DataValue(self.dimensions)
        raise AssertionError(f"unexpected attribute: {attribute}")

    async def read_data_value(self):
        value = _Variant(self.value, self.variant_type)
        return _DataValue(value, self.good)

    async def get_references(self, **kwargs):
        return [_TypeReference(parent) for parent in self.parents]


class _Nodes:
    def __init__(self, objects):
        self.objects = objects


class _FakeClient:
    def __init__(self, *, signature=INTERFACE_SIGNATURE, frame=None, access=1, rank=1, dims=(218,), good=True, duplicate=False):
        objects = _Node("Objects", _FakeUA.NodeClass.Object)
        application = objects.add(_Node("Application", _FakeUA.NodeClass.Object))
        gvl = application.add(_Node("GVL_SCARA_OPCUA", _FakeUA.NodeClass.Object))
        if duplicate:
            objects.add(_Node("GVL_SCARA_OPCUA", _FakeUA.NodeClass.Object))
        signature_node = gvl.add(
            _Node(
                "InterfaceSignature",
                _FakeUA.NodeClass.Variable,
                signature,
                type_id=12,
                variant_type=_FakeUA.VariantType.String,
                value_rank=-1,
                dimensions=None,
                good=good,
            )
        )
        self.signature_node = signature_node
        self.frame_node = gvl.add(
            _Node(
                "MonitorFrame",
                _FakeUA.NodeClass.Variable,
                frame if frame is not None else valid_frame(),
                type_id=5,
                variant_type=_FakeUA.VariantType.UInt16,
                access=access,
                value_rank=rank,
                dimensions=dims,
                good=good,
            )
        )
        # A custom WORD alias proves that declared PLC types are resolved by
        # bounded inverse HasSubtype traversal rather than NodeId equality.
        self.frame_node.type_id = "WordAlias"
        self.frame_node.parents = [_NodeId(0, 5)]
        self.signature_node.type_id = "StringAlias"
        self.signature_node.parents = [_NodeId(0, 12)]
        self.nodes = _Nodes(objects)
        self.closed = False
        all_nodes = []
        pending = [objects]
        while pending:
            node = pending.pop()
            all_nodes.append(node)
            pending.extend(node.children)
        self.by_id = {str(node.nodeid): node for node in all_nodes}
        self.types = {
            (2, "WordAlias"): _TypeNode(self.frame_node.parents),
            (2, "StringAlias"): _TypeNode(self.signature_node.parents),
        }

    async def connect(self):
        return None

    def get_node(self, node_id):
        key = (node_id.NamespaceIndex, node_id.Identifier)
        if key in self.types:
            return self.types[key]
        return self.by_id[str(node_id)]

    async def disconnect(self):
        self.closed = True


def test_read_only_session_accepts_unique_schema_with_derived_word_and_string():
    client = _FakeClient()
    session = OpcUaReadOnlySession(client, _FakeUA)

    async def run():
        frame = await session.connect()
        assert frame.generation == 2
        assert frame.telemetry.snapshot_atomic is False
        assert session.connected
        await session.close()

    asyncio.run(run())

    assert client.closed


@pytest.mark.parametrize("raw_status", [False, True])
def test_scalar_signature_allows_omitted_dimensions(raw_status):
    from asyncua import ua

    client = _FakeClient()
    original = client.signature_node.read_attribute

    async def read_attribute(attribute):
        if attribute == _FakeUA.AttributeIds.ArrayDimensions:
            if raw_status:
                return ua.DataValue(StatusCode_=ua.StatusCode(ua.StatusCodes.BadAttributeIdInvalid))
            raise ua.uaerrors.BadAttributeIdInvalid()
        return await original(attribute)

    client.signature_node.read_attribute = read_attribute

    async def run():
        session = OpcUaReadOnlySession(client, _FakeUA)
        assert (await session.connect()).generation == 2
        await session.close()

    asyncio.run(run())
    assert client.closed


@pytest.mark.parametrize("target, error", [
    ("signature_node", "BadUserAccessDenied"),
    ("frame_node", "BadAttributeIdInvalid"),
])
def test_omitted_dimensions_does_not_hide_access_errors_or_missing_array_metadata(target, error):
    from asyncua import ua

    client = _FakeClient()
    node = getattr(client, target)
    original = node.read_attribute

    async def read_attribute(attribute):
        if attribute == _FakeUA.AttributeIds.ArrayDimensions:
            raise getattr(ua.uaerrors, error)()
        return await original(attribute)

    node.read_attribute = read_attribute

    async def run():
        session = OpcUaReadOnlySession(client, _FakeUA)
        with pytest.raises(OpcUaSchemaError, match="ArrayDimensions"):
            await session.connect()

    asyncio.run(run())
    assert client.closed


def test_cancelled_partial_connect_is_disconnected_and_fresh_session_can_connect():
    class _PartialClient(_FakeClient):
        def __init__(self):
            super().__init__()
            self.connect_started = asyncio.Event()
            self.partial_transport_open = False

        async def connect(self):
            self.partial_transport_open = True
            self.connect_started.set()
            await asyncio.Event().wait()

        async def disconnect(self):
            self.partial_transport_open = False
            self.closed = True

    async def run():
        partial_client = _PartialClient()
        partial_session = OpcUaReadOnlySession(partial_client, _FakeUA)
        connecting = asyncio.create_task(partial_session.connect())
        await asyncio.wait_for(partial_client.connect_started.wait(), timeout=1.0)
        connecting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connecting

        assert partial_client.closed
        assert not partial_client.partial_transport_open
        assert not partial_session.connected

        fresh_client = _FakeClient()
        fresh_session = OpcUaReadOnlySession(fresh_client, _FakeUA)
        frame = await fresh_session.connect()
        assert frame.generation == 2
        assert fresh_session.connected
        await fresh_session.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "client, reason",
    [
        (_FakeClient(signature="SCARA_OPCUA_LOOPBACK_TEST_V1"), "signature"),
        (_FakeClient(access=3), "read-only"),
        (_FakeClient(rank=-2), "ValueRank"),
        (_FakeClient(dims=(217,)), "ArrayDimensions"),
        (_FakeClient(good=False), "Good"),
        (_FakeClient(duplicate=True), "unique"),
    ],
)
def test_read_only_session_rejects_wrong_or_ambiguous_schema(client, reason):
    session = OpcUaReadOnlySession(client, _FakeUA)

    async def run():
        with pytest.raises(OpcUaSchemaError, match=reason):
            await session.connect()

    asyncio.run(run())
    assert client.closed
