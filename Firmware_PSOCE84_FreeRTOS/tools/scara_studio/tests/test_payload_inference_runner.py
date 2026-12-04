from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.domain import validate_execution_mode
from scara_studio.payload_inference import decode_payload_inference_words
from scara_studio.payload_tag import PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG, PAYLOAD_TAG_INFERENCE_FLAG


def _document(blocks, *, points=(), mode="direct_psoc"):
    value = {
        "schema_version": 1,
        "document_id": "payload_inference_test",
        "name": "Payload inference test",
        "revision": 1,
        "simulation_only": False,
        "machine_binding": {
            "machine_id": "unit100",
            "calibration_fingerprint": "00000000",
            "tool_fingerprint": "00000000",
            "verified_at": "2026-10-12T00:00:00Z",
        },
        "execution_mode": mode,
        "points": list(points),
        "tools": [],
        "blocks": list(blocks),
    }
    if mode == "codesys":
        value["codesys_execution"] = "encoder_counts"
    return value


def _point():
    return {
        "id": "target",
        "name": "Target",
        "encoder_counts": [10, 20, 30],
        "provenance": {"source": "manual", "calibration_fingerprint": None},
    }


def _move(*, estimate=True):
    return {
        "id": "move_z",
        "type": "move_z_counts",
        "point_id": "target",
        "speed_rpm": 120,
        "acceleration": 10,
        "timeout_ms": 2000,
        "payload_estimate": estimate,
    }


@dataclass(frozen=True)
class _MotionIdentity:
    sequence: int
    command_code: int
    axis_mask: int
    session_generation: int


@dataclass
class _MotionSnapshot:
    received_monotonic_s: float
    motion_state: int = 3
    motion_fault: int = 0
    accepted_sequence: int = 42
    active_command: int = 1
    online_mask: int = 0b111
    axis_status: tuple[int, int, int] = (1, 1, 1)
    actual_counts: tuple[int, int, int] = (10, 20, 30)
    map_supported: bool = True
    payload_inference_supported: bool = True
    payload_inference: object | None = None
    input_word_received_monotonic_s: tuple[float | None, ...] = ()
    source_age_ms: dict[int, int] = field(default_factory=dict)

    def __post_init__(self):
        if not self.input_word_received_monotonic_s:
            self.input_word_received_monotonic_s = (self.received_monotonic_s,) * 125

    def input_word_fresh(self, offset, now, *, max_age_ms=700):
        received = self.input_word_received_monotonic_s[offset]
        return received is not None and 0 <= (now - received) * 1000 < max_age_ms

    def effective_source_age_ms(self, offset, now):
        received = self.input_word_received_monotonic_s[offset]
        return None if received is None else self.source_age_ms.get(offset, 0)

    def axis_status_fresh(self, axis, now):
        return self.map_supported and self.input_word_fresh(106 + axis, now)

    def motion_fresh(self, axis, now):
        return self.map_supported and self.axis_status_fresh(axis, now)


class _Harness:
    def __init__(self):
        self.now = 10.0
        self.snapshot = _MotionSnapshot(self.now)
        self.actions = []
        self.statuses = []
        self.session = (object(), 1)
        self.motion_identity = None

    def queue(self, kind, *args, token=""):
        self.actions.append((kind, args, token))
        return True

    def runner(self, *, payload_estimate_is_good=None, backend_mode="direct_psoc"):
        return DirectPsocSequenceRunner(
            queue_action=self.queue,
            snapshot_supplier=lambda: self.snapshot,
            precondition=lambda **_kwargs: None,
            stop_allowed=lambda: True,
            disarm_allowed=lambda: True,
            session_supplier=lambda: self.session,
            motion_identity_supplier=lambda: self.motion_identity,
            armed_supplier=lambda: True,
            status_changed=self.statuses.append,
            payload_estimate_is_good=payload_estimate_is_good,
            monotonic=lambda: self.now,
            backend_mode=backend_mode,
        )


def _inference_words(*, revision=2, sequence=42, session=0x12345678, trial=2, state=3):
    # Valid high-word-first result image. Producer boot is fixed and nonzero.
    return (
        0x504C, 1, state, 0, 1, 150, revision, sequence,
        0, 1, (session >> 16) & 0xFFFF, session & 0xFFFF,
        (trial >> 16) & 0xFFFF, trial & 0xFFFF,
        0, 1, 0, 100, 0, 249, 0, 123, 0, 456,
        0, 8, 0, 0, 0, 0, 0, 0,
    )


def _enter_motion_wait(harness, runner, *, revision=2, trial=2, sequence=42):
    runner._state = "running"
    runner._session = harness.session
    runner._connection_session = harness.session
    runner._current_block_occurrence = 1
    runner._current = {"id": "move_z", "type": "move_z_counts", "payload_estimate": True}
    runner._payload_tag_context = {
        "session_id": 0x12345678,
        "trial_id": trial,
        "revision": revision,
    }
    runner._payload_inference_boot_id = 1
    runner._motion_ticket = _MotionIdentity(sequence, 1, 0x04, 1)
    runner._motion_done_confirmed = True
    runner._motion_done_detail = f"Fresh controller feedback confirmed sequence {sequence} and DONE."
    runner._motion_idle_observation = (
        runner._run_counter, 1, harness.session, runner._motion_ticket
    )
    runner._motion_identity_supplier = lambda: runner._motion_ticket
    runner._tick_motion_idle(harness.now)


def test_estimate_in_repeat_gets_new_trial_and_revision_for_each_execution():
    harness = _Harness()
    runner = harness.runner()
    runner.payload_tag_context = {"session_id": 0x12345678, "trial_id": 4, "revision": 10}
    prepared = runner._prepare_document(
        _document(
            [{"id": "repeat", "type": "repeat", "count": 2, "children": [_move()]}],
            points=[_point()],
        )
    )
    internal = prepared["blocks"][0]["children"][0]

    first_words, first_context = runner._stage_payload_tag_context(internal)
    runner.payload_tag_context.update(first_context)
    second_words, _second_context = runner._stage_payload_tag_context(internal)

    assert first_words[7] == PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG | PAYLOAD_TAG_INFERENCE_FLAG
    assert second_words[4:6] != first_words[4:6]
    assert second_words[1] != first_words[1]
    assert first_words[8:10] == (0, 0)


def test_missing_firmware_capability_rejects_before_action_queueing():
    harness = _Harness()
    harness.snapshot.payload_inference_supported = False
    runner = harness.runner()

    accepted = runner.start(
        _document([_move()], points=[_point()]), confirmed_exclusive_control=True
    )

    assert not accepted
    assert harness.actions == []
    assert "payload inference" in harness.statuses[-1].message.lower()
    assert "capability" in harness.statuses[-1].message.lower()


def test_codesys_count_runner_accepts_estimate_and_queues_the_shared_tag_flow():
    harness = _Harness()
    runner = harness.runner(backend_mode="codesys")

    accepted = runner.start(
        _document([_move()], points=[_point()], mode="codesys"),
        confirmed_exclusive_control=True,
    )

    assert accepted
    assert harness.actions
    kind, args, _token = harness.actions[0]
    assert kind == "write_payload_tag"
    assert args[0][7] == 0  # first action is the initial clear, before the estimate tag

    # After the exact clear response, the shared Direct flow emits a Picking
    # tag that requests inference for the following Move Z.
    _kind, _args, clear_token = harness.actions[0]
    assert runner.on_action_finished(clear_token, True, "revision=1")
    runner.tick()
    assert len(harness.actions) == 2
    estimate_kind, estimate_args, _estimate_token = harness.actions[1]
    assert estimate_kind == "write_payload_tag"
    assert estimate_args[0][7] == (
        PAYLOAD_TAG_CAPTURE_NEXT_Z_FLAG | PAYLOAD_TAG_INFERENCE_FLAG
    )

    # The general CODESYS validator remains closed; only the hosted runner
    # opts into estimate metadata for its encoder-count execution path.
    assert any(
        "weight estimate" in message.lower()
        for message in validate_execution_mode(
            _document([_move()], points=[_point()], mode="codesys"),
            mode="codesys",
        )
    )


def test_codesys_count_runner_requires_published_inference_capability():
    harness = _Harness()
    harness.snapshot.payload_inference_supported = False
    runner = harness.runner(backend_mode="codesys")

    accepted = runner.start(
        _document([_move()], points=[_point()], mode="codesys"),
        confirmed_exclusive_control=True,
    )

    assert not accepted
    assert harness.actions == []
    assert "payload inference capability" in harness.statuses[-1].message.lower()


def test_codesys_count_runner_keeps_capture_and_authored_tags_fail_closed():
    harness = _Harness()
    runner = harness.runner(backend_mode="codesys")
    capture = _move(estimate=False)
    capture["payload_capture"] = {"mass_g": 1.0, "mass_known": True}
    authored_tag = {
        "id": "tag",
        "type": "payload_tag",
        "phase": "picking",
        "mass_g": 0.0,
        "mass_known": False,
        "timeout_ms": 1000,
    }

    with pytest.raises(ValueError, match="payload capture"):
        runner.validate_document(
            _document([capture], points=[_point()], mode="codesys")
        )
    with pytest.raises(ValueError, match="payload_tag"):
        runner.validate_document(_document([authored_tag], mode="codesys"))


def test_codesys_inference_result_requires_current_tag_and_motion_identity():
    harness = _Harness()
    runner = harness.runner(
        backend_mode="codesys", payload_estimate_is_good=lambda _result: True
    )
    _enter_motion_wait(harness, runner)

    mismatched = list(_inference_words())
    mismatched[6] = 99
    harness.snapshot.payload_inference = decode_payload_inference_words(tuple(mismatched))
    runner.tick()

    assert runner.state == "running"
    assert runner.current_block_id == "move_z"
    assert runner.payload_presence == "unknown"

    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )
    runner.tick()

    assert runner.state == "completed"
    assert runner.payload_presence == "present"


@pytest.mark.parametrize("backend_mode", ("direct_psoc", "codesys"))
def test_runner_exposes_only_the_matching_current_lift_result(backend_mode: str):
    harness = _Harness()
    runner = harness.runner(backend_mode=backend_mode)
    _enter_motion_wait(harness, runner)

    mismatched = list(_inference_words())
    mismatched[6] = 99
    harness.snapshot.payload_inference = decode_payload_inference_words(tuple(mismatched))
    runner.tick()
    assert runner.payload_estimate_result is None
    assert runner.state == "running"

    harness.snapshot.payload_inference = decode_payload_inference_words(_inference_words())
    runner.tick()

    assert runner.state == "completed"
    assert runner.payload_estimate_result is harness.snapshot.payload_inference
    assert runner.payload_estimate_result is not None
    assert runner.payload_estimate_result.valid is True


@pytest.mark.parametrize(
    "mutation",
    (
        {"tag_revision": 99},
        {"session_id": 99},
        {"trial_id": 99},
        {"motion_sequence": 99},
        {"producer_boot": 0},
        {"producer_boot": 2},
    ),
)
def test_runner_does_not_advance_for_late_or_mismatched_result(mutation):
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    words = list(_inference_words())
    offsets = {
        "tag_revision": 6,
        "motion_sequence": 7,
        "producer_boot": 8,
        "session_id": 10,
        "trial_id": 12,
    }
    for field_name, value in mutation.items():
        words[offsets[field_name]] = value & 0xFFFF
        if field_name in {"session_id", "trial_id"}:
            words[offsets[field_name] + 1] = 0
        if field_name == "producer_boot":
            words[8] = (value >> 16) & 0xFFFF
            words[9] = value & 0xFFFF
    harness.snapshot.payload_inference = decode_payload_inference_words(tuple(words))

    runner.tick()

    assert runner.state == "running"
    assert runner.current_block_id == "move_z"
    assert harness.actions == []


def test_matching_inference_error_is_reported_without_faking_motion_done_or_stopping():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words(state=5)
    )

    runner.tick()

    assert runner.state == "completed"
    assert runner.payload_estimate_result is None
    assert [kind for kind, _args, _token in harness.actions] == []
    assert "estimate unavailable" in harness.statuses[-1].message.lower()
    assert "sequence blocks" in harness.statuses[-1].message.lower()


def test_codesys_logs_only_the_matching_aborted_estimate(caplog):
    harness = _Harness()
    runner = harness.runner(backend_mode="codesys")
    _enter_motion_wait(harness, runner)
    words = list(_inference_words(revision=99, state=4))
    words[3:6] = [3, 3, 54]

    with caplog.at_level("INFO", logger="scara_studio.execution.direct_psoc_runner"):
        harness.snapshot.payload_inference = decode_payload_inference_words(tuple(words))
        runner.tick()
        assert "Payload inference terminal" not in caplog.text

        words[6] = 2
        harness.snapshot.payload_inference = decode_payload_inference_words(tuple(words))
        runner.tick()
        runner.tick()

    assert runner.state == "completed"
    assert caplog.text.count("Payload inference terminal backend=codesys block=move_z") == 1
    assert "reason=3 (lift window was too short) samples=54 model=3" in caplog.text
    assert "trial=2 motion_seq=42" in caplog.text
    assert "54 samples" in harness.statuses[-1].message


def test_matching_valid_result_is_exposed_only_after_matching_done_and_idle():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )

    runner.tick()

    assert runner.state == "completed"
    assert "payload estimate 0.001 g is valid" in harness.statuses[-1].message.lower()


def test_good_correlated_lift_estimate_sets_logical_payload_present():
    harness = _Harness()
    runner = harness.runner(payload_estimate_is_good=lambda _result: True)
    _enter_motion_wait(harness, runner)
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )

    runner.tick()

    assert runner.payload_presence == "present"


def test_correlated_valid_lift_outside_good_range_does_not_set_presence():
    harness = _Harness()
    runner = harness.runner(payload_estimate_is_good=lambda _result: False)
    _enter_motion_wait(harness, runner)
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )

    runner.tick()

    assert runner.payload_presence == "unknown"


def test_grouped_release_marks_no_payload_only_after_successful_action_result():
    harness = _Harness()
    runner = harness.runner()
    runner._state = "running"
    runner._session = harness.session
    runner._connection_session = harness.session
    runner._current = {
        "id": "release",
        "type": "set_do_group",
        "channels": [3, 4],
        "value": False,
        "marks_no_payload": True,
    }
    runner._action_token = "direct-sequence:1:action:1"
    runner._action_deadline = harness.now + 1.0

    assert runner.on_action_finished(runner._action_token, True, "output response")
    runner.tick()

    assert runner.payload_presence == "no_payload"


def test_release_failure_does_not_mark_no_payload_and_disconnect_resets_unknown():
    harness = _Harness()
    runner = harness.runner()
    runner._set_payload_presence("present")
    runner._state = "running"
    runner._session = harness.session
    runner._connection_session = harness.session
    runner._current = {
        "id": "release",
        "type": "set_do",
        "channel": 4,
        "value": True,
        "marks_no_payload": True,
    }
    runner._action_token = "direct-sequence:1:action:1"
    runner._action_deadline = harness.now + 1.0

    assert runner.on_action_finished(runner._action_token, False, "write failed")
    assert runner.payload_presence == "present"

    runner.on_transport_ending()
    assert runner.payload_presence == "unknown"


def test_matching_aborted_result_completes_with_unavailable_estimate_detail():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    aborted = list(_inference_words(state=4))
    aborted[3] = 3
    harness.snapshot.payload_inference = decode_payload_inference_words(tuple(aborted))

    runner.tick()

    assert runner.state == "completed"
    assert "estimate unavailable" in harness.statuses[-1].message.lower()
    assert "aborted" in harness.statuses[-1].message.lower()


def test_missing_matching_result_times_out_with_explicit_estimate_unavailable_status():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    deadline = runner._payload_inference_deadline
    assert deadline is not None

    harness.now = deadline + 0.001
    runner.tick()

    assert runner.state == "completed"
    assert runner.payload_estimate_result is None
    assert "estimate unavailable" in harness.statuses[-1].message.lower()
    assert "timed out" in harness.statuses[-1].message.lower()


def test_operator_abort_preempts_estimate_wait_and_late_result_cannot_advance():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)

    assert runner.request_stop("operator STOP")
    assert runner.state == "stopping"
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )
    runner.tick()

    assert runner.state == "stopping"
    assert [kind for kind, _args, _token in harness.actions] == ["stop"]


def test_reconnect_during_estimate_wait_cannot_accept_old_session_result():
    harness = _Harness()
    runner = harness.runner()
    _enter_motion_wait(harness, runner)
    harness.session = (object(), 2)
    harness.snapshot.payload_inference = decode_payload_inference_words(
        _inference_words()
    )

    runner.tick()

    assert runner.state == "unresolved"
    assert harness.actions == []
