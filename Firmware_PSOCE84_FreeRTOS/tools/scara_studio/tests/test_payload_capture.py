import csv
import json
import math
import threading
import time

import pytest

from scara_studio.payload_capture import PayloadRecorder


def _put_u32(frame, low_index, value):
    frame[low_index] = float(value & 0xFFFF)
    frame[low_index + 1] = float((value >> 16) & 0xFFFF)


def _frame(
    *,
    source_sequence,
    timestamp_ms,
    boot=7,
    command_sequence=10,
    accepted_sequence=10,
    command=0,
    state=0,
    current=0,
    target=0,
    position_valid=True,
    current_age_ms=10,
    position_age_ms=10,
):
    frame = [0.0] * 68
    for base in (0, 20, 40):
        frame[base + 12] = 1.0
        frame[base + 13] = 1.0
        frame[base + 14] = 1.0
        frame[base + 15] = 1.0 if command_sequence == accepted_sequence else 0.0
        frame[base + 16] = float(current_age_ms if base == 40 else 10)
        frame[base + 17] = float(position_age_ms if base == 40 else 10)
        frame[base + 18] = 10.0
        frame[base + 19] = 10.0
    frame[42] = float(current)
    frame[43] = float(target)
    frame[47] = float(command)
    frame[48] = float(command)
    frame[49] = float(state)
    frame[50] = 0.0
    frame[51] = 1.0 if command == 1 else 0.0
    frame[52] = 1.0
    frame[53] = 1.0 if position_valid else 0.0
    frame[54] = 1.0
    frame[55] = 1.0 if command_sequence == accepted_sequence and command != 0 else 0.0
    _put_u32(frame, 60, source_sequence)
    _put_u32(frame, 62, timestamp_ms)
    _put_u32(frame, 64, boot)
    frame[66] = float(command_sequence)
    frame[67] = float(accepted_sequence)
    return frame


def _metadata(**updates):
    value = {
        "experiment_session_id": "payload-pilot-2026-10-31",
        "object_id": "cup-01",
        "profile_id": "lift-a",
        "placed_total_mass_g": 55.0,
        "tare_mass_g": 20.0,
        "z_up_sign": 1,
    }
    value.update(updates)
    return value


def _accepted_trial(recorder, *, first_timestamp=100, first_sequence=1):
    recorder.submit_frame(
        _frame(
            source_sequence=first_sequence,
            timestamp_ms=first_timestamp,
            command_sequence=10,
            accepted_sequence=10,
        )
    )
    trial_id = recorder.arm_trial(action_id="move-z-1")
    recorder.submit_frame(
        _frame(
            source_sequence=(first_sequence + 1) & 0xFFFFFFFF,
            timestamp_ms=(first_timestamp + 10) & 0xFFFFFFFF,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=1,
            current=100,
            target=110,
        )
    )
    return trial_id


def _finish_upward_trial(recorder, *, source_sequence=3, timestamp_ms=120):
    recorder.submit_frame(
        _frame(
            source_sequence=source_sequence,
            timestamp_ms=timestamp_ms,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=2,
            current=100,
            target=110,
        )
    )
    recorder.submit_frame(
        _frame(
            source_sequence=(source_sequence + 1) & 0xFFFFFFFF,
            timestamp_ms=(timestamp_ms + 10) & 0xFFFFFFFF,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=2,
            current=101,
            target=110,
        )
    )
    recorder.submit_frame(
        _frame(
            source_sequence=(source_sequence + 2) & 0xFFFFFFFF,
            timestamp_ms=(timestamp_ms + 20) & 0xFFFFFFFF,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=3,
            current=110,
            target=110,
        )
    )


def test_capture_writes_exact_raw_schema_and_only_verified_truth(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    session_path = recorder.start()
    trial_id = _accepted_trial(recorder)
    _finish_upward_trial(recorder)

    trial_before_label = recorder.trial(trial_id)
    assert trial_before_label["state"] == "completed"
    assert trial_before_label["actual_mass_g"] is None
    assert trial_before_label["truth_status"] == "unverified"

    recorder.mark_outcome(trial_id, "picked", 34.5)
    stopped_path = recorder.stop()
    assert stopped_path == session_path

    with (session_path / "raw.csv").open(newline="", encoding="utf-8") as source:
        rows = list(csv.reader(source))
    assert rows[0] == [f"f{index}" for index in range(68)]
    assert len(rows) == 6
    assert float(rows[2][42]) == 100.0

    trials = json.loads((session_path / "trials.json").read_text(encoding="utf-8"))
    assert trials["schema_version"] == 1
    assert trials["session_id"] == trials["capture_session_id"]
    trial = trials["trials"][0]
    assert trial["trial_id"] == trial_id
    assert trial["command_sequence"] == 11
    assert trial["accepted_source_ms"] == 110
    assert trial["motion_start_source_ms"] == 130
    assert trial["end_source_ms"] == 140
    assert trial["trial_source_start_ms"] == 110
    assert trial["trial_source_end_ms"] == 140
    assert trial["truth_status"] == "verified"
    assert trial["actual_mass_g"] == 34.5

    manifest = json.loads((session_path / "session.json").read_text(encoding="utf-8"))
    assert manifest["metadata"]["placed_total_mass_g"] == 55.0
    assert manifest["metadata"]["experiment_session_id"] == "payload-pilot-2026-10-31"
    assert manifest["raw_schema"]["header"] == [f"f{index}" for index in range(68)]
    assert manifest["source_timestamp_origin_raw_ms"] == 100
    assert manifest["source_timestamp_origin_unwrapped_ms"] == 100


def test_arm_ignores_existing_downward_home_and_non_z_commands(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    recorder.submit_frame(
        _frame(
            source_sequence=1,
            timestamp_ms=100,
            command_sequence=10,
            accepted_sequence=10,
            command=1,
            state=2,
            current=100,
            target=110,
        )
    )
    trial_id = recorder.arm_trial()

    # The currently visible command was accepted before arming and is ignored.
    recorder.submit_frame(
        _frame(
            source_sequence=2,
            timestamp_ms=110,
            command_sequence=10,
            accepted_sequence=10,
            command=1,
            state=2,
            current=100,
            target=110,
        )
    )
    # A newly accepted downward Z command and a HOME command remain skipped.
    recorder.submit_frame(
        _frame(
            source_sequence=3,
            timestamp_ms=120,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=1,
            current=100,
            target=90,
        )
    )
    home = _frame(
        source_sequence=4,
        timestamp_ms=130,
        command_sequence=12,
        accepted_sequence=12,
        command=6,
        state=1,
        current=100,
        target=110,
    )
    home[11] = 0.0
    home[31] = 0.0
    home[51] = 0.0
    recorder.submit_frame(home)
    assert recorder.trial(trial_id)["state"] == "armed"

    recorder.submit_frame(
        _frame(
            source_sequence=5,
            timestamp_ms=140,
            command_sequence=13,
            accepted_sequence=13,
            command=1,
            state=1,
            current=100,
            target=110,
        )
    )
    assert recorder.trial(trial_id)["command_sequence"] == 13
    recorder.stop()


@pytest.mark.parametrize(
    ("current_age_ms", "expected_state"),
    [(699, "completed"), (700, "invalid")],
)
def test_current_age_699_is_usable_but_700_invalidates_capture(
    tmp_path, current_age_ms, expected_state
):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    recorder.submit_frame(_frame(source_sequence=1, timestamp_ms=100))
    trial_id = recorder.arm_trial()
    accepted = _frame(
        source_sequence=2,
        timestamp_ms=110,
        command_sequence=11,
        accepted_sequence=11,
        command=1,
        state=1,
        current=100,
        target=110,
        current_age_ms=current_age_ms,
    )
    recorder.submit_frame(accepted)
    _finish_upward_trial(recorder, source_sequence=3, timestamp_ms=120)
    assert recorder.trial(trial_id)["state"] == expected_state
    recorder.stop()


def test_sequence_and_timestamp_wrap_are_unwrapped_without_false_gap(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    first_sequence = 0xFFFFFFFE
    first_timestamp = 0xFFFFFFF0
    trial_id = _accepted_trial(
        recorder,
        first_sequence=first_sequence,
        first_timestamp=first_timestamp,
    )
    _finish_upward_trial(
        recorder,
        source_sequence=0,
        timestamp_ms=4,
    )
    assert recorder.trial(trial_id)["state"] == "completed"
    assert recorder.trial(trial_id)["accepted_source_ms"] == 0xFFFFFFFA
    assert recorder.trial(trial_id)["motion_start_source_ms"] == 0x10000000E
    recorder.stop()


def test_repeated_action_visits_get_distinct_trial_ids(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    first_trial_id = _accepted_trial(recorder)
    _finish_upward_trial(recorder)
    second_trial_id = recorder.arm_trial(action_id="move-z-1")
    recorder.submit_frame(
        _frame(
            source_sequence=6,
            timestamp_ms=150,
            command_sequence=12,
            accepted_sequence=12,
            command=1,
            state=1,
            current=200,
            target=210,
        )
    )
    _finish_upward_trial(recorder, source_sequence=7, timestamp_ms=160)
    assert first_trial_id != second_trial_id
    assert recorder.status["trial_count"] == 2
    assert recorder.trial(second_trial_id)["command_sequence"] == 12
    recorder.stop()


def test_source_gap_invalidates_trial_but_keeps_raw_frames(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    session_path = recorder.start()
    trial_id = _accepted_trial(recorder)
    recorder.submit_frame(
        _frame(
            source_sequence=5,
            timestamp_ms=140,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=2,
            current=101,
            target=110,
        )
    )
    assert recorder.trial(trial_id)["state"] == "invalid"
    assert "source sequence gap" in recorder.trial(trial_id)["exclusion_reasons"]
    recorder.stop()
    with (session_path / "raw.csv").open(newline="", encoding="utf-8") as source:
        assert len(list(csv.reader(source))) == 4


def test_boot_change_aborts_inflight_trial_and_keeps_raw(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    trial_id = _accepted_trial(recorder)
    recorder.submit_frame(
        _frame(
            source_sequence=3,
            timestamp_ms=120,
            boot=8,
            command_sequence=11,
            accepted_sequence=11,
            command=1,
            state=2,
            current=101,
            target=110,
        )
    )
    assert recorder.trial(trial_id)["state"] == "aborted"
    recorder.stop()


def test_nonfinite_raw_frame_is_preserved_and_invalidates_trial(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    session_path = recorder.start()
    trial_id = _accepted_trial(recorder)
    bad = _frame(
        source_sequence=3,
        timestamp_ms=120,
        command_sequence=11,
        accepted_sequence=11,
        command=1,
        state=2,
        current=101,
        target=110,
    )
    bad[40] = math.nan
    assert recorder.submit_frame(bad)
    assert recorder.trial(trial_id)["state"] == "invalid"
    recorder.stop()
    with (session_path / "raw.csv").open(newline="", encoding="utf-8") as source:
        rows = list(csv.reader(source))
    assert rows[-1][40].lower() == "nan"


@pytest.mark.parametrize(
    "changes",
    [
        {"placed_total_mass_g": -1.0},
        {"placed_total_mass_g": float("nan")},
        {"tare_mass_g": 56.0},
        {"z_up_sign": 0},
        {"experiment_session_id": ""},
        {"experiment_session_id": "x" * 129},
    ],
)
def test_invalid_mass_metadata_is_rejected(tmp_path, changes):
    with pytest.raises(ValueError):
        PayloadRecorder(tmp_path, _metadata(**changes))


def test_invalid_ground_truth_is_rejected_without_fabricating_label(tmp_path):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()
    trial_id = _accepted_trial(recorder)
    _finish_upward_trial(recorder)
    with pytest.raises(ValueError):
        recorder.mark_outcome(trial_id, "no_pick", 0.5)
    assert recorder.trial(trial_id)["actual_mass_g"] is None
    recorder.stop()


def test_unknown_outcome_clears_numeric_truth_and_legacy_tare_is_normalized(tmp_path):
    metadata = _metadata()
    metadata["container_tare_g"] = metadata.pop("tare_mass_g")
    recorder = PayloadRecorder(tmp_path, metadata)
    assert recorder.metadata["tare_mass_g"] == 20.0
    assert "container_tare_g" not in recorder.metadata
    recorder.start()
    trial_id = _accepted_trial(recorder)
    _finish_upward_trial(recorder)
    recorder.mark_outcome(trial_id, "picked", 34.5)
    recorder.mark_outcome(trial_id, "unknown", None)
    assert recorder.trial(trial_id)["actual_mass_g"] is None
    assert recorder.trial(trial_id)["truth_status"] == "unknown"
    recorder.stop()


def test_queue_overflow_latches_invalid_without_blocking_submit(tmp_path, monkeypatch):
    recorder = PayloadRecorder(tmp_path, _metadata(), queue_capacity=1)
    recorder.start()
    recorder._queue.join()
    entered_writer = threading.Event()
    release_writer = threading.Event()
    original_write_frame = recorder._write_frame

    def block_first_write(writer, frame):
        entered_writer.set()
        assert release_writer.wait(timeout=3)
        original_write_frame(writer, frame)

    monkeypatch.setattr(recorder, "_write_frame", block_first_write)
    assert recorder.submit_frame(_frame(source_sequence=1, timestamp_ms=100))
    assert entered_writer.wait(timeout=1)
    trial_id = recorder.arm_trial()
    assert not recorder.submit_frame(_frame(source_sequence=2, timestamp_ms=110))
    assert recorder.status["error"] is not None
    assert recorder.trial(trial_id)["state"] == "invalid"
    release_writer.set()
    recorder.stop()


def test_stop_surfaces_writer_disk_errors(tmp_path, monkeypatch):
    recorder = PayloadRecorder(tmp_path, _metadata())
    recorder.start()

    def fail_write(writer, frame):
        raise OSError("disk full")

    monkeypatch.setattr(recorder, "_write_frame", fail_write)
    recorder.submit_frame(_frame(source_sequence=1, timestamp_ms=100))
    with pytest.raises(OSError, match="disk full"):
        recorder.stop()


def test_stop_times_out_after_two_seconds_and_marks_late_manifest_invalid(
    tmp_path, monkeypatch
):
    recorder = PayloadRecorder(tmp_path, _metadata())
    session_path = recorder.start()
    entered_writer = threading.Event()
    release_writer = threading.Event()
    original_write_frame = recorder._write_frame

    def block_frame(writer, frame):
        entered_writer.set()
        assert release_writer.wait(timeout=4)
        original_write_frame(writer, frame)

    monkeypatch.setattr(recorder, "_write_frame", block_frame)
    assert recorder.submit_frame(_frame(source_sequence=1, timestamp_ms=100))
    assert entered_writer.wait(timeout=1)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="within 2 seconds"):
        recorder.stop()
    assert time.monotonic() - started < 2.8
    assert recorder.status["state"] == "error"
    assert recorder.status["writer_alive"] is True

    release_writer.set()
    assert recorder._writer_finished.wait(timeout=2)
    assert recorder.stop() == session_path
    assert recorder.status["writer_alive"] is False
    manifest = json.loads((session_path / "session.json").read_text(encoding="utf-8"))
    assert manifest["state"] == "error"
    assert manifest["session_valid"] is False
