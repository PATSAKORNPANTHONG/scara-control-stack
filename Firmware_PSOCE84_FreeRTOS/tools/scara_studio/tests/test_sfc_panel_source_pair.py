from __future__ import annotations

from types import SimpleNamespace

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.opcua_control import (
    FRAME_MAGIC,
    FRAME_WORDS,
    INTERFACE_VERSION,
    ControlFrameTracker,
)
from scara_studio.psoc_direct import DIRECT_INPUT_WORDS, DirectPsocSnapshot
from scara_studio.sfc.contract import SFCChart
from scara_studio.sfc.events import RuntimeEventKind, RuntimeState
from scara_studio.sfc.hosted_adapter import (
    HostedSfcState,
    HostedSfcStatus,
    StudioHostedSfcAdapter,
)
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel, _DirectPsocWorker


def _put_u32(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 16) & 0xFFFF
    words[offset + 1] = value & 0xFFFF


def _put_u64(words: list[int], offset: int, value: int) -> None:
    words[offset] = (value >> 48) & 0xFFFF
    words[offset + 1] = (value >> 32) & 0xFFFF
    words[offset + 2] = (value >> 16) & 0xFFFF
    words[offset + 3] = value & 0xFFFF


def _direct_words(*, sequence: int = 1, image: int = 0, source_age_ms: int = 40) -> list[int]:
    words = [0] * DIRECT_INPUT_WORDS
    words[4] = image
    _put_u64(words, 6, 0x123456789ABCDEF0)
    _put_u32(words, 10, sequence)
    _put_u32(words, 12, sequence * 10)
    words[14] = 0x0003  # source identity and acquisition valid
    words[15] = 1
    words[71] = 0x0001
    words[80] = 8
    words[90] = source_age_ms
    return words


def _direct_snapshot(
    *,
    sequence: int = 1,
    image: int = 0,
    source_age_ms: int = 40,
    received_monotonic_s: float = 100.0,
) -> DirectPsocSnapshot:
    return DirectPsocSnapshot(
        words=tuple(
            _direct_words(sequence=sequence, image=image, source_age_ms=source_age_ms)
        ),
        ao_commands=(0, 0, 0, 0),
        received_monotonic_s=received_monotonic_s,
        fc04_elapsed_ms=1.0,
        input_word_received_monotonic_s=(received_monotonic_s,) * DIRECT_INPUT_WORDS,
    )


def _codesys_source_pair(
    *, image: int | None = None, generation: int = 2, observed_at_s: float = 100.0,
    gateway_age_ms: int = 0, owner_session_id: int = 0x1234,
) -> tuple[SimpleNamespace, object]:
    frame_words = [0] * FRAME_WORDS
    frame_words[0:2] = [FRAME_MAGIC, INTERFACE_VERSION]
    _put_u32(frame_words, 2, generation)
    _put_u32(frame_words, 4, owner_session_id)
    frame_words[15] = gateway_age_ms
    # CODESYS uses the NC DI3 emergency input. A ready frame must model its
    # released (high) level unless a test explicitly supplies another image.
    frame_words[16:141] = _direct_words(image=0x0004 if image is None else image)
    _put_u32(frame_words, 158, generation)
    tracker = ControlFrameTracker(clock=lambda: observed_at_s)
    frame = tracker.observe(frame_words, observed_monotonic_s=observed_at_s)
    snapshot = SimpleNamespace(
        words=frame.raw_words,
        received_monotonic_s=frame.raw_received_monotonic_s,
        input_word_received_monotonic_s=(
            frame.raw_received_monotonic_s,
        ) * DIRECT_INPUT_WORDS,
    )
    return snapshot, frame


def _codesys_sfc_chart(revision: int = 1, *, two_actions: bool = False) -> SFCChart:
    entry_actions = [
        {
            "id": "setOutput",
            "type": "set_do",
            "channel": 1,
            "value": True,
            "timeout_ms": 1000,
        }
    ]
    if two_actions:
        entry_actions.append(
            {
                "id": "setOutputAgain",
                "type": "set_do",
                "channel": 2,
                "value": True,
                "timeout_ms": 1000,
            }
        )
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "freshStartChart",
            "name": "Fresh start test",
            "revision": revision,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": [],
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Step A",
                    "entry_actions": entry_actions,
                    "step_timeout_ms": 10_000,
                }
            ],
            "transitions": [],
        }
    )


def _codesys_panel_for_pending_start(qtbot, monkeypatch):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.configure_backend(
        "codesys",
        client_factory=lambda: None,
        service_factory=lambda: None,
        endpoint="opc.tcp://localhost:4840",
    )
    actions = []
    service = SimpleNamespace(
        owns_control_session=True,
        owned_control_session_id=0x1234,
        client=SimpleNamespace(connected=True),
        active_motion_identity=None,
    )
    worker = SimpleNamespace(
        _service=service,
        _client_session=17,
        _armed=True,
        queue_action=lambda kind, *args, token: (
            actions.append((kind, args, token)) or True
        ),
    )
    panel._worker = worker
    panel._connected = True
    panel._armed = True
    current_time = [100.0]
    monkeypatch.setattr("scara_studio.ui.psoc_direct_panel.time.monotonic", lambda: current_time[0])
    panel._monotonic_ms = lambda: int(current_time[0] * 1000)
    stale_snapshot, stale_frame = _codesys_source_pair(
        generation=2, observed_at_s=100.0, gateway_age_ms=600
    )
    panel._last_snapshot = stale_snapshot
    panel._latest_sfc_source_pair = (stale_snapshot, stale_frame)
    return panel, worker, actions, current_time


def test_codesys_sfc_waits_for_a_distinct_control_frame_before_dispatch(qtbot, monkeypatch) -> None:
    panel, _worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    chart = _codesys_sfc_chart()

    assert panel.start_sfc(
        chart,
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )
    assert panel.sfc_active
    assert panel._hosted_sfc is not None
    assert panel._hosted_sfc.state is HostedSfcState.IDLE
    assert actions == []

    # A distinct control frame with stale sample ages does not enqueue the chart.
    current_time[0] = 100.7
    stale_snapshot, stale_frame = _codesys_source_pair(
        generation=4, observed_at_s=100.7, gateway_age_ms=700
    )
    panel._on_sfc_source_ready((stale_snapshot, stale_frame))
    assert panel.sfc_active
    assert actions == []

    # Only a subsequent generation that passes the original <700ms gate starts.
    current_time[0] = 100.8
    fresh_snapshot, fresh_frame = _codesys_source_pair(
        generation=6, observed_at_s=100.8, gateway_age_ms=0
    )
    panel._on_sfc_source_ready((fresh_snapshot, fresh_frame))
    assert panel._pending_hosted_sfc_start is None
    assert panel._hosted_sfc is not None
    assert panel._hosted_sfc.state is HostedSfcState.RUNNING
    assert [action[0] for action in actions] == ["write_do"]


def test_codesys_sfc_uses_a_distinct_control_frame_even_when_current_snapshot_is_fresh(
    qtbot, monkeypatch
) -> None:
    panel, _worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    current_time[0] = 100.0
    current_snapshot, current_frame = _codesys_source_pair(
        generation=2, observed_at_s=100.0, gateway_age_ms=0
    )
    panel._last_snapshot = current_snapshot
    panel._latest_sfc_source_pair = (current_snapshot, current_frame)

    assert panel.start_sfc(
        _codesys_sfc_chart(two_actions=True),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )
    panel._on_sfc_source_ready((current_snapshot, current_frame))
    assert panel.sfc_active
    assert actions == []

    current_time[0] = 100.1
    fresh_snapshot, fresh_frame = _codesys_source_pair(
        generation=4, observed_at_s=100.1, gateway_age_ms=0
    )
    panel._on_sfc_source_ready((fresh_snapshot, fresh_frame))
    assert panel._pending_hosted_sfc_start is None
    assert [action[0] for action in actions] == ["write_do"]


def test_pending_sfc_rejects_delayed_frame_from_reacquired_old_owner(qtbot, monkeypatch) -> None:
    panel, worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    assert panel.start_sfc(
        _codesys_sfc_chart(),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )

    # The OPC UA connection remains the same, but the PLC control owner changes.
    worker._service.owned_control_session_id = 0x5678
    old_owner_snapshot, old_owner_frame = _codesys_source_pair(
        generation=4,
        observed_at_s=100.1,
        gateway_age_ms=0,
        owner_session_id=0x1234,
    )
    current_time[0] = 100.1
    panel._on_sfc_source_ready((old_owner_snapshot, old_owner_frame))

    assert panel._pending_hosted_sfc_start is None
    assert not panel.sfc_active
    assert actions == []


def test_pending_owner_is_pinned_through_host_start(qtbot, monkeypatch) -> None:
    panel, worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    assert panel.start_sfc(
        _codesys_sfc_chart(), confirmed_exclusive_control=True,
        physical_dispatch_authorized=True, authorized_backend="codesys",
    )
    host = panel._pending_hosted_sfc_start.host
    original_start = host.start

    def switch_owner_at_start(now_ms, **expected_identity):
        worker._service.owned_control_session_id = 0x5678
        return original_start(now_ms, **expected_identity)

    monkeypatch.setattr(host, "start", switch_owner_at_start)
    current_time[0] = 100.1
    snapshot, frame = _codesys_source_pair(
        generation=4, observed_at_s=100.1, owner_session_id=0x1234,
    )
    panel._on_sfc_source_ready((snapshot, frame))

    assert not panel.sfc_active
    assert panel._pending_hosted_sfc_start is None
    assert actions == []
    assert "identity changed during admission" in host.status.message


@pytest.mark.parametrize(("gateway_age_ms", "starts"), [(699, True), (700, False), (701, False)])
def test_pending_sfc_keeps_the_strict_700ms_sample_age_boundary(
    qtbot, monkeypatch, gateway_age_ms, starts
) -> None:
    panel, _worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    assert panel.start_sfc(
        _codesys_sfc_chart(),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )
    current_time[0] = 100.0
    snapshot, frame = _codesys_source_pair(
        generation=4,
        observed_at_s=100.0,
        gateway_age_ms=gateway_age_ms,
    )
    panel._on_sfc_source_ready((snapshot, frame))

    if starts:
        assert panel._pending_hosted_sfc_start is None
        assert len(actions) == 1
    else:
        assert panel._pending_hosted_sfc_start is not None
        assert actions == []


def test_active_sfc_fails_closed_when_plc_owner_changes_on_same_transport(
    qtbot, monkeypatch
) -> None:
    panel, worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    current_time[0] = 100.0
    current_snapshot, current_frame = _codesys_source_pair(
        generation=2, observed_at_s=100.0, gateway_age_ms=0
    )
    panel._last_snapshot = current_snapshot
    panel._latest_sfc_source_pair = (current_snapshot, current_frame)
    assert panel.start_sfc(
        _codesys_sfc_chart(),
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )
    current_time[0] = 100.1
    fresh_snapshot, fresh_frame = _codesys_source_pair(
        generation=4, observed_at_s=100.1, gateway_age_ms=0
    )
    panel._on_sfc_source_ready((fresh_snapshot, fresh_frame))
    host = panel._hosted_sfc
    assert host is not None and host.state is HostedSfcState.RUNNING
    assert len(actions) == 1

    worker._service.owned_control_session_id = 0x5678
    token = actions[0][2]
    panel._sequence_runner.on_action_finished(token, True, "Write echo accepted")

    assert host.state is HostedSfcState.UNRESOLVED
    assert len(actions) == 1


@pytest.mark.parametrize("cancel_reason", ["stop", "timeout", "draft", "identity"])
def test_pending_codesys_sfc_never_dispatches_after_cancel(
    qtbot, monkeypatch, cancel_reason
) -> None:
    chart = _codesys_sfc_chart()
    current_draft = [chart]
    panel, worker, actions, current_time = _codesys_panel_for_pending_start(qtbot, monkeypatch)
    supplier = lambda: current_draft[0]
    assert panel.start_sfc(
        chart,
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
        draft_chart_supplier=supplier,
    )
    assert actions == []

    if cancel_reason == "stop":
        assert panel.stop_sfc()
    elif cancel_reason == "timeout":
        current_time[0] += 1.001
        panel._advance_sfc_and_runner()
    elif cancel_reason == "draft":
        current_draft[0] = _codesys_sfc_chart(revision=2)
        fresh_snapshot, fresh_frame = _codesys_source_pair(
            generation=4, observed_at_s=100.1, gateway_age_ms=0
        )
        current_time[0] = 100.1
        panel._on_sfc_source_ready((fresh_snapshot, fresh_frame))
    else:
        worker._service.owns_control_session = False
        fresh_snapshot, fresh_frame = _codesys_source_pair(
            generation=4, observed_at_s=100.1, gateway_age_ms=0
        )
        current_time[0] = 100.1
        panel._on_sfc_source_ready((fresh_snapshot, fresh_frame))

    assert panel._pending_hosted_sfc_start is None
    assert not panel.sfc_active
    assert actions == []


def _panel(qtbot, *, backend: str = "direct_psoc") -> DirectPsocPanel:
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._backend_mode = backend
    panel._sfc_runtime_session_id = lambda: "test-runtime-session"
    panel._monotonic_ms = lambda: 100_200
    if backend == "codesys":
        panel._worker = SimpleNamespace(
            _service=SimpleNamespace(
                owns_control_session=True,
                owned_control_session_id=0x1234,
                client=SimpleNamespace(connected=True),
                active_motion_identity=None,
            ),
            _client_session=17,
            _armed=True,
        )
        panel._connected = True
    return panel


def test_sfc_trace_statuses_reach_messages_without_logging_other_statuses(qtbot) -> None:
    panel = _panel(qtbot)
    messages: list[str] = []
    sequence_statuses = []
    panel.status_changed.connect(messages.append)
    panel.sequence_status_changed.connect(sequence_statuses.append)

    ordinary = HostedSfcStatus(
        HostedSfcState.RUNNING,
        runtime_snapshot=None,
        child_status=None,
        message="SFC is evaluating fresh DI evidence, timers, or internal waits",
    )
    trace = HostedSfcStatus(
        HostedSfcState.RUNNING,
        runtime_snapshot=None,
        child_status=None,
        message="SFC TRACE transition step_a -> step_b",
    )

    panel._on_hosted_sfc_status(ordinary)
    assert messages == []

    panel._on_hosted_sfc_status(trace)
    assert messages == [trace.message]
    assert sequence_statuses[-1].message == f"Studio-hosted SFC: {trace.message}"

    # Explicit identical lifecycle events may represent repeated loop visits.
    panel._on_hosted_sfc_status(trace)
    assert messages == [trace.message, trace.message]


def test_coherent_codesys_pair_is_cached_and_adapted_as_one_di_source(qtbot) -> None:
    panel = _panel(qtbot, backend="codesys")
    worker = panel._worker
    panel._worker_generation = 7
    snapshot, frame = _codesys_source_pair(image=0x0001)
    pair = _DirectPsocWorker._sfc_source_pair(
        SimpleNamespace(control_frame=frame), snapshot
    )

    panel._dispatch_worker_event(worker, 7, "sfc_source", pair)

    assert panel._latest_sfc_source_pair == (snapshot, frame)
    assert panel._last_snapshot is snapshot
    observation = panel._sfc_di_observation()
    assert observation is not None
    assert observation.session_id == "test-runtime-session"
    assert observation.image == 0x0001
    assert observation.map_version == 8


@pytest.mark.parametrize("torn_field", ["word", "receipt_time"])
def test_torn_codesys_pair_is_rejected_and_cannot_supply_di(qtbot, torn_field) -> None:
    panel = _panel(qtbot, backend="codesys")
    worker = panel._worker
    panel._worker = worker
    panel._worker_generation = 4
    coherent_snapshot, coherent_frame = _codesys_source_pair(image=0x0001)
    panel._latest_sfc_source_pair = (coherent_snapshot, coherent_frame)
    panel._last_snapshot = coherent_snapshot

    torn_snapshot, frame = _codesys_source_pair(image=0x0002)
    if torn_field == "word":
        changed_words = list(torn_snapshot.words)
        changed_words[4] ^= 0x0001
        torn_snapshot = SimpleNamespace(
            words=tuple(changed_words),
            received_monotonic_s=torn_snapshot.received_monotonic_s,
            input_word_received_monotonic_s=torn_snapshot.input_word_received_monotonic_s,
        )
    else:
        torn_snapshot = SimpleNamespace(
            words=torn_snapshot.words,
            received_monotonic_s=torn_snapshot.received_monotonic_s + 0.001,
            input_word_received_monotonic_s=torn_snapshot.input_word_received_monotonic_s,
        )
    pair = _DirectPsocWorker._sfc_source_pair(
        SimpleNamespace(control_frame=frame), torn_snapshot
    )

    panel._dispatch_worker_event(worker, 4, "sfc_source", pair)

    assert pair == (torn_snapshot, None)
    assert panel._latest_sfc_source_pair is None
    assert panel._last_snapshot is coherent_snapshot
    assert panel._sfc_di_observation() is None


@pytest.mark.parametrize("stale_callback", ["old_worker", "old_generation"])
def test_old_worker_or_generation_cannot_replace_the_current_source_pair(
    qtbot, stale_callback
) -> None:
    panel = _panel(qtbot, backend="codesys")
    worker = panel._worker
    old_worker = object()
    panel._worker = worker
    panel._worker_generation = 9
    current_snapshot, current_frame = _codesys_source_pair(image=0x0001)
    current_pair = (current_snapshot, current_frame)
    panel._latest_sfc_source_pair = current_pair
    panel._last_snapshot = current_snapshot
    stale_snapshot, stale_frame = _codesys_source_pair(image=0x0002)
    stale_pair = (stale_snapshot, stale_frame)

    callback_worker = old_worker if stale_callback == "old_worker" else worker
    callback_generation = 9 if stale_callback == "old_worker" else 8
    panel._dispatch_worker_event(
        callback_worker, callback_generation, "sfc_source", stale_pair
    )

    assert panel._latest_sfc_source_pair is current_pair
    assert panel._last_snapshot is current_snapshot
    observation = panel._sfc_di_observation()
    assert observation is not None
    assert observation.image == 0x0001


def test_new_connection_clears_previous_pair_and_old_worker_callback_is_ignored(
    qtbot, monkeypatch
) -> None:
    panel = _panel(qtbot)
    old_worker = object()
    panel._worker = None
    panel._connected = False
    panel._worker_generation = 3
    old_snapshot = _direct_snapshot(image=0x0001)
    panel._latest_sfc_source_pair = (old_snapshot, None)

    # Start the real connection setup path without starting its QThread. The
    # worker's client/service are only used inside run(), so this stays offline.
    monkeypatch.setattr(_DirectPsocWorker, "start", lambda self: None)
    panel.connect_direct()

    new_worker = panel._worker
    new_generation = panel._worker_generation
    assert new_worker is not None
    assert new_generation == 4
    assert panel._latest_sfc_source_pair is None
    assert panel._last_snapshot is None

    panel._dispatch_worker_event(
        old_worker,
        3,
        "sfc_source",
        (old_snapshot, None),
    )
    assert panel._latest_sfc_source_pair is None

    # Release the unstarted QThread through the panel's normal owner cleanup.
    panel._on_worker_finished(new_worker, new_generation)


def test_direct_sfc_authorization_is_rejected_after_backend_switch(qtbot) -> None:
    panel = _panel(qtbot)
    panel.configure_backend(
        "codesys",
        client_factory=lambda: None,
        service_factory=lambda: None,
        endpoint="opc.tcp://localhost:4840",
    )
    messages: list[str] = []
    panel.status_changed.connect(messages.append)
    chart = SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "directGrantChart",
            "name": "Direct grant backend test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "onlyStep",
            "points": [],
            "tools": [],
            "steps": [
                {
                    "id": "onlyStep",
                    "name": "Only step",
                    "entry_actions": [],
                    "step_timeout_ms": 1000,
                }
            ],
            "transitions": [],
        }
    )

    accepted = panel.start_sfc(
        chart,
        confirmed_exclusive_control=True,
        physical_dispatch_authorized=True,
        authorized_backend="direct_psoc",
    )

    assert accepted is False
    assert panel._hosted_sfc is None
    assert messages and "authorizes direct_psoc only" in messages[-1]


def test_stale_direct_di_cannot_dispatch_action_or_advance_hosted_chart(qtbot) -> None:
    panel = _panel(qtbot)
    queued_actions: list[tuple[str, tuple[object, ...], str]] = []
    now_ms = [1000]
    runtime_session = "test-runtime-session"
    runner = DirectPsocSequenceRunner(
        queue_action=lambda kind, *args, token: (
            queued_actions.append((kind, args, token)) or True
        ),
        snapshot_supplier=lambda: None,
        precondition=lambda **_kwargs: None,
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: "control-session",
        connection_session_supplier=lambda: "transport-session",
        motion_identity_supplier=lambda: None,
        armed_supplier=lambda: True,
        status_changed=lambda _status: None,
        backend_mode="direct_psoc",
        monotonic=lambda: now_ms[0] / 1000,
    )
    chart = SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "staleInputChart",
            "name": "Stale input panel test",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": [],
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Step A",
                    "entry_actions": [
                        {
                            "id": "firstDo",
                            "type": "set_do",
                            "channel": 1,
                            "value": True,
                            "timeout_ms": 1000,
                        }
                    ],
                    "step_timeout_ms": 10_000,
                },
                {
                    "id": "stepB",
                    "name": "Step B",
                    "entry_actions": [],
                    "step_timeout_ms": 10_000,
                },
            ],
            "transitions": [
                {
                    "id": "advanceOnDi",
                    "from": "stepA",
                    "to": "stepB",
                    "guard": {"kind": "level", "channel": 1, "expected": True},
                    "stable_ms": 0,
                    "wait_timeout_ms": 5000,
                    "priority": 0,
                }
            ],
        }
    )
    host = StudioHostedSfcAdapter(
        chart,
        runner=runner,
        session_supplier=lambda: "control-session",
        connection_session_supplier=lambda: "transport-session",
        runtime_session_id_supplier=lambda: runtime_session,
        observation_supplier=panel._sfc_di_observation,
        status_changed=lambda _status: None,
        backend_mode="direct_psoc",
        clock_ms=lambda: now_ms[0],
        physical_dispatch_authorized=True,
    )
    panel._sequence_runner = runner
    panel._hosted_sfc = host
    panel._monotonic_ms = lambda: now_ms[0]

    assert host.start(now_ms[0])
    assert host.runtime_snapshot is not None
    assert host.runtime_snapshot.state is RuntimeState.WAITING_INPUT

    worker = object()
    panel._worker = worker
    panel._worker_generation = 1
    stale_snapshot = _direct_snapshot(
        sequence=1,
        image=0x0001,
        source_age_ms=699,
        received_monotonic_s=1.001,
    )
    panel._dispatch_worker_event(
        worker, 1, "sfc_source", (stale_snapshot, None)
    )
    assert panel._latest_sfc_source_pair == (stale_snapshot, None)
    assert panel._sfc_di_observation() is None

    now_ms[0] = 1001
    panel._advance_sfc_and_runner()

    snapshot = host.runtime_snapshot
    assert snapshot is not None
    assert snapshot.state is RuntimeState.WAITING_INPUT
    assert snapshot.active_step_id == "stepA"
    assert snapshot.active_action_ticket is None
    assert all(
        event.kind not in {
            RuntimeEventKind.ACTION_DISPATCHED,
            RuntimeEventKind.TRANSITION_TAKEN,
        }
        for event in host._runtime.events
    )
    assert runner.state == "idle"
    assert queued_actions == []
