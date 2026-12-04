"""Behavior tests for exporting trial-level payload-regression examples."""

from __future__ import annotations

import csv
import json
import uuid
from pathlib import Path

import pytest
from scara_studio.payload_capture import PayloadRecorder
from scara_studio.payload_dataset import export_dataset


def _session(
    root: Path,
    *,
    session_id: str | None = None,
    capture_session_id: str | None = None,
    times: list[int] | None = None,
    current=None,
    mass: float = 125.0,
    experiment_session_id: str = "EXP_A",
    truth_status: str = "verified",
    state: str = "completed",
    outcome: str = "picked",
    command_sequence: int = 17,
    boot_generation: int = 9,
    mutate_row=None,
    trials_override=None,
    trial_start_ms: int = 100,
    trial_end_ms: int = 900,
) -> tuple[Path, str]:
    session_id = session_id or str(uuid.uuid4())
    capture_id = capture_session_id or str(uuid.uuid4())
    times = times or list(range(0, 1001, 10))
    current = current or (lambda time_ms: 0.25 + time_ms / 10000.0)
    root.mkdir(parents=True, exist_ok=True)

    session = {
        "schema_version": 1,
        "state": "stopped",
        "session_valid": True,
        "session_id": session_id,
        "capture_session_id": capture_id,
        "metadata": {"experiment_session_id": experiment_session_id},
        "rows_queued": len(times),
        "rows_written": len(times),
        "source_clock": {"valid": True},
        "source_timestamp_origin_raw_ms": times[0] & 0xFFFFFFFF,
        "source_timestamp_origin_unwrapped_ms": times[0],
        "source_timestamp_wrap_count": 0,
        "source_clock_offset_ms": 0,
        "raw_schema": {"header": [f"f{i}" for i in range(68)]},
    }
    (root / "session.json").write_text(json.dumps(session), encoding="utf-8")

    rows: list[list[float]] = []
    for row_index, time_ms in enumerate(times):
        row = [0.0] * 68
        row[40] = float(current(time_ms))
        row[50] = 0.0  # J3-axis motion fault.
        row[52] = 1.0  # J3 INA current valid.
        row[56] = 10.0  # J3 INA sample age (ms).
        source_sequence = (time_ms // 10) & 0xFFFFFFFF
        row[60] = float(source_sequence & 0xFFFF)
        row[61] = float((source_sequence >> 16) & 0xFFFF)
        raw_time = time_ms & 0xFFFFFFFF
        row[62] = float(raw_time & 0xFFFF)
        row[63] = float((raw_time >> 16) & 0xFFFF)
        row[64] = float(boot_generation & 0xFFFF)
        row[65] = float((boot_generation >> 16) & 0xFFFF)
        row[66] = float(command_sequence)
        row[67] = float(command_sequence)
        if mutate_row is not None:
            mutate_row(time_ms, row)
        rows.append(row)

    with (root / "raw.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow([f"f{i}" for i in range(68)])
        writer.writerows(rows)

    trial = {
        "trial_id": str(uuid.uuid4()),
        "capture_session_id": capture_id,
        "metadata": {"experiment_session_id": experiment_session_id},
        "tag": "LOAD_Z_LIFT",
        "action_id": "action-1",
        "accepted_source_ms": trial_start_ms,
        "motion_start_source_ms": trial_start_ms,
        "end_source_ms": trial_end_ms,
        "source_sequence_start": (trial_start_ms // 10) & 0xFFFFFFFF,
        "source_sequence_end": (trial_end_ms // 10) & 0xFFFFFFFF,
        "device_boot_generation": boot_generation,
        "command_sequence": command_sequence,
        "state": state,
        "outcome": outcome,
        "actual_mass_g": mass,
        "truth_status": truth_status,
        "trial_source_start_ms": trial_start_ms,
        "trial_source_end_ms": trial_end_ms,
    }
    trials_doc = {
        "schema_version": 1,
        "session_id": session_id,
        "capture_session_id": capture_id,
        "trials": trials_override if trials_override is not None else [trial],
    }
    (root / "trials.json").write_text(json.dumps(trials_doc), encoding="utf-8")
    events = [
        {
            "event_id": str(uuid.uuid4()),
            "type": "trial_outcome_recorded",
            "capture_session_id": capture_id,
            "source_ms": current_trial.get("end_source_ms"),
            "trial_id": current_trial.get("trial_id"),
            "outcome": current_trial.get("outcome"),
            "actual_mass_g": current_trial.get("actual_mass_g"),
            "truth_status": current_trial.get("truth_status"),
            "previous": None,
        }
        for current_trial in trials_doc["trials"]
    ]
    with (root / "events.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
        for event in events:
            stream.write(json.dumps(event) + "\n")
    return root, session_id


def test_exporter_pairs_one_verified_trial_with_current_only_and_session_group(tmp_path):
    session_dir, session_id = _session(tmp_path / "session")
    output = tmp_path / "deepcraft-data"

    report = export_dataset([session_dir], output)

    assert report["accepted_trials"] == 1
    assert report["rejected_trials"] == 0
    trial_dir = next(path for path in output.iterdir() if path.is_dir())
    input_rows = _read_track(trial_dir / "input.data")
    label_rows = _read_track(trial_dir / "mass.data")
    assert len(input_rows) == len(label_rows) == 50
    assert input_rows[0] == pytest.approx((0.0, 0.26))
    assert input_rows[-1] == pytest.approx((0.49, 0.309))
    assert label_rows[0] == pytest.approx((0.0, 125.0))
    assert label_rows[-1] == pytest.approx((0.49, 125.0))

    manifest = json.loads((output / "export_manifest.json").read_text(encoding="utf-8"))
    assert manifest["input_features"] == ["j3_current_a"]
    assert manifest["target"] == {"name": "actual_mass_g", "unit": "g"}
    assert manifest["resampling"]["method"] == "linear_interpolation_on_10ms_grid"
    assert manifest["accepted"][0]["session_id"] == session_id


def test_exporter_never_copies_mass_or_metadata_into_feature_tensor(tmp_path):
    session_dir, _ = _session(
        tmp_path / "session",
        current=lambda _time_ms: 0.4,
        mass=9876.5,
    )
    output = tmp_path / "deepcraft-data"

    export_dataset([session_dir], output)

    trial_dir = next(path for path in output.iterdir() if path.is_dir())
    input_file = trial_dir / "input.data"
    label_rows = _read_track(trial_dir / "mass.data")
    assert all(row[1] == pytest.approx(0.4) for row in _read_track(input_file))
    assert all(row[1] == pytest.approx(9876.5) for row in label_rows)
    assert "9876.5" not in input_file.read_text(encoding="utf-8")


def test_exporter_preserves_verified_no_pick_as_numeric_zero_target(tmp_path):
    session_dir, _ = _session(
        tmp_path / "session",
        mass=0.0,
        outcome="no_pick",
        truth_status="no_pick_verified",
    )

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 1
    trial_dir = next(path for path in (tmp_path / "deepcraft-data").iterdir() if path.is_dir())
    assert {row[1] for row in _read_track(trial_dir / "mass.data")} == {0.0}


def test_exporter_requires_and_hashes_matching_outcome_audit(tmp_path):
    session_dir, _ = _session(tmp_path / "session")
    events_path = session_dir / "events.jsonl"
    event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[0])
    event["actual_mass_g"] = 126.0
    events_path.write_text(json.dumps(event) + "\n", encoding="utf-8")
    output = tmp_path / "deepcraft-data"

    report = export_dataset([session_dir], output)

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {"outcome_audit_mismatch": 1}
    manifest = json.loads((output / "export_manifest.json").read_text(encoding="utf-8"))
    assert "events.jsonl" in manifest["source_sessions"][0]["sha256"]


def test_exporter_rejects_candidate_with_missing_outcome_audit(tmp_path):
    session_dir, _ = _session(tmp_path / "session")
    (session_dir / "events.jsonl").write_text("", encoding="utf-8")

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {"outcome_audit_missing": 1}


def test_exporter_requires_the_event_log_file(tmp_path):
    session_dir, _ = _session(tmp_path / "session")
    (session_dir / "events.jsonl").unlink()

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {"missing_events_file": 1}


def test_exporter_does_not_use_rows_after_the_fixed_window(tmp_path):
    def mutate(time_ms, row):
        if time_ms >= 600:
            row[40] = 999.0
            row[52] = 0.0
            row[56] = 65535.0

    session_dir, _ = _session(tmp_path / "session", mutate_row=mutate)
    output = tmp_path / "deepcraft-data"

    report = export_dataset([session_dir], output)

    assert report["accepted_trials"] == 1
    trial_dir = next(path for path in output.iterdir() if path.is_dir())
    input_rows = _read_track(trial_dir / "input.data")
    assert input_rows[-1] == pytest.approx((0.49, 0.309))
    assert all(row[1] < 1.0 for row in input_rows)


@pytest.mark.parametrize(
    ("changes", "expected_reason"),
    [
        ({"state": "aborted"}, "trial_not_completed"),
        ({"truth_status": "unknown"}, "truth_not_operator_verified"),
        ({"mass": float("nan")}, "mass_not_numeric"),
        ({"mass": 10**1000}, "mass_not_numeric"),
        ({"trial_end_ms": 580}, "short_trial_window"),
        ({"row": "invalid"}, "current_invalid"),
        ({"row": "stale"}, "current_sample_stale"),
        ({"row": "fault"}, "motion_fault_present"),
        ({"row": "command"}, "command_sequence_mismatch"),
        ({"row": "boot"}, "boot_generation_mismatch"),
        ({"trial": "source_sequence"}, "trial_source_identity_mismatch"),
        ({"trial": "group"}, "experiment_session_identity_mismatch"),
        ({"trial": "missing_capture_id"}, "missing_trial_capture_identity"),
        ({"trial": "other_capture_id"}, "trial_capture_identity_mismatch"),
    ],
)
def test_exporter_reports_ineligible_truth_and_unusable_window_quality(
    tmp_path, changes, expected_reason
):
    def mutate(time_ms, row):
        if time_ms != 250:
            return
        if changes.get("row") == "invalid":
            row[52] = 0.0
        elif changes.get("row") == "stale":
            row[56] = 31.0
        elif changes.get("row") == "fault":
            row[50] = 1.0
        elif changes.get("row") == "command":
            row[67] = 18.0
        elif changes.get("row") == "boot":
            row[64] = 10.0

    session_dir, _ = _session(
        tmp_path / "session",
        state=changes.get("state", "completed"),
        truth_status=changes.get("truth_status", "verified"),
        mass=changes.get("mass", 125.0),
        trial_end_ms=changes.get("trial_end_ms", 900),
        mutate_row=mutate,
    )
    trial_change = changes.get("trial")
    if trial_change in {"source_sequence", "group", "missing_capture_id", "other_capture_id"}:
        trials_path = session_dir / "trials.json"
        trials_doc = json.loads(trials_path.read_text(encoding="utf-8"))
        if trial_change == "source_sequence":
            trials_doc["trials"][0]["source_sequence_start"] += 1
        elif trial_change == "group":
            trials_doc["trials"][0]["metadata"]["experiment_session_id"] = "OTHER_GROUP"
        elif trial_change == "missing_capture_id":
            del trials_doc["trials"][0]["capture_session_id"]
        else:
            trials_doc["trials"][0]["capture_session_id"] = str(uuid.uuid4())
        trials_path.write_text(json.dumps(trials_doc), encoding="utf-8")
    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {expected_reason: 1}
    assert report["rejections"][0]["reason"] == expected_reason


def test_exporter_rejects_source_sequence_gaps_without_bridging_them(tmp_path):
    times = [time_ms for time_ms in range(0, 1001, 10) if time_ms != 250]
    session_dir, _ = _session(tmp_path / "session", times=times)

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {"source_sequence_gap": 1}


def test_exporter_keeps_repeated_command_sequences_as_distinct_trials(tmp_path):
    session_id = str(uuid.uuid4())
    capture_id = str(uuid.uuid4())
    session_dir, _ = _session(
        tmp_path / "session",
        session_id=session_id,
        capture_session_id=capture_id,
        times=list(range(0, 1501, 10)),
        command_sequence=65535,
        trials_override=[
            {
                "trial_id": str(uuid.uuid4()),
                "capture_session_id": capture_id,
                "metadata": {"experiment_session_id": "EXP_A"},
                "accepted_source_ms": 100,
                "motion_start_source_ms": 100,
                "end_source_ms": 600,
                "source_sequence_start": 10,
                "source_sequence_end": 60,
                "trial_source_start_ms": 100,
                "trial_source_end_ms": 600,
                "device_boot_generation": 9,
                "command_sequence": 65535,
                "state": "completed",
                "outcome": "picked",
                "actual_mass_g": 25.0,
                "truth_status": "verified",
            },
            {
                "trial_id": str(uuid.uuid4()),
                "capture_session_id": capture_id,
                "metadata": {"experiment_session_id": "EXP_A"},
                "accepted_source_ms": 700,
                "motion_start_source_ms": 700,
                "end_source_ms": 1400,
                "source_sequence_start": 70,
                "source_sequence_end": 140,
                "trial_source_start_ms": 700,
                "trial_source_end_ms": 1400,
                "device_boot_generation": 9,
                "command_sequence": 65535,
                "state": "completed",
                "outcome": "picked",
                "actual_mass_g": 50.0,
                "truth_status": "verified",
            },
        ],
    )
    output = tmp_path / "deepcraft-data"

    report = export_dataset([session_dir], output)

    assert report["accepted_trials"] == 2
    assert report["rejected_trials"] == 0
    manifest = json.loads((output / "export_manifest.json").read_text(encoding="utf-8"))
    assert {record["session_id"] for record in manifest["accepted"]} == {session_id}
    assert len({record["trial_id"] for record in manifest["accepted"]}) == 2
    assert {record["actual_mass_g"] for record in manifest["accepted"]} == {25.0, 50.0}


def test_exporter_preserves_capture_sessions_as_groups(tmp_path):
    group_id = "EXP_2026_10_31"
    first_dir, first_session_id = _session(
        tmp_path / "first", command_sequence=42, experiment_session_id=group_id
    )
    second_dir, second_session_id = _session(
        tmp_path / "second", command_sequence=42, experiment_session_id=group_id
    )
    output = tmp_path / "deepcraft-data"

    report = export_dataset([first_dir, second_dir], output)

    assert report["accepted_trials"] == 2
    manifest = json.loads((output / "export_manifest.json").read_text(encoding="utf-8"))
    assert manifest["groups"] == "experiment_session_id"
    assert {record["session_id"] for record in manifest["accepted"]} == {
        first_session_id,
        second_session_id,
    }
    assert {record["experiment_session_id"] for record in manifest["accepted"]} == {group_id}
    assert len({record["capture_session_id"] for record in manifest["accepted"]}) == 2


def test_exporter_unwraps_source_timestamp_across_u32_wrap(tmp_path):
    wrap_base = (1 << 32) - 200
    times = list(range(wrap_base, wrap_base + 1001, 10))
    session_dir, _ = _session(
        tmp_path / "session",
        times=times,
        trial_start_ms=wrap_base + 100,
        trial_end_ms=wrap_base + 900,
    )

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 1
    assert report["rejected_trials"] == 0


def test_exporter_reads_completed_trial_written_by_payload_recorder(tmp_path):
    recorder = PayloadRecorder(
        tmp_path / "captures",
        {
            "object_id": "test-object",
            "profile_id": "test-lift",
            "experiment_session_id": "EXP_A",
            "placed_total_mass_g": 30.0,
            "container_tare_g": 0.0,
            "z_up_sign": 1,
        },
    )
    session_dir = recorder.start()
    recorder.submit_frame(_recorder_frame(1, 1000, position=100, target=100))
    trial_id = recorder.arm_trial(action_id="move-z")
    recorder.submit_frame(
        _recorder_frame(2, 1010, command_sequence=11, command=1, state=1, position=100, target=110)
    )
    for sequence, timestamp_ms in enumerate(range(1020, 1530, 10), start=3):
        recorder.submit_frame(
            _recorder_frame(
                sequence,
                timestamp_ms,
                command_sequence=11,
                command=1,
                state=2,
                position=101,
                target=110,
            )
        )
    recorder.submit_frame(
        _recorder_frame(54, 1530, command_sequence=11, command=1, state=3, position=110, target=110)
    )
    recorder.mark_outcome(trial_id, "picked", 29.0)
    recorder.mark_outcome(trial_id, "picked", 30.0)
    recorder.stop()

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 1
    assert report["rejected_trials"] == 0

    capture_manifest = json.loads((session_dir / "session.json").read_text(encoding="utf-8"))
    trials_manifest = json.loads((session_dir / "trials.json").read_text(encoding="utf-8"))
    assert capture_manifest["state"] == "stopped"
    assert capture_manifest["session_valid"] is True
    assert capture_manifest["source_clock"]["valid"] is True
    assert capture_manifest["rows_queued"] == capture_manifest["rows_written"]
    assert trials_manifest["trials"][0]["state"] == "completed"
    assert trials_manifest["trials"][0]["truth_status"] == "verified"
    outcome_events = [
        json.loads(line)
        for line in (session_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("type") == "trial_outcome_recorded"
    ]
    assert len(outcome_events) == 2
    assert [event["actual_mass_g"] for event in outcome_events] == [29.0, 30.0]

    trial_dir = next(path for path in (tmp_path / "deepcraft-data").iterdir() if path.is_dir())
    assert len(_read_track(trial_dir / "input.data")) == 50
    assert {row[1] for row in _read_track(trial_dir / "mass.data")} == {30.0}
    export_manifest = json.loads(
        (tmp_path / "deepcraft-data" / "export_manifest.json").read_text(encoding="utf-8")
    )
    assert export_manifest["accepted"][0]["actual_mass_g"] == 30.0
    assert export_manifest["accepted"][0]["outcome_audit_event_id"] == outcome_events[-1]["event_id"]


def test_exporter_only_accepts_new_or_empty_output_directories(tmp_path):
    session_dir, _ = _session(tmp_path / "session")
    output = tmp_path / "existing"
    output.mkdir()
    (output / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        export_dataset([session_dir], output)

    assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize(
    ("session_change", "expected_reason"),
    [
        ({"session_valid": False}, "session_invalid"),
        ({"state": "recording"}, "session_not_closed"),
        ({"rows_written": 1}, "capture_write_loss"),
        ({"source_clock": {"valid": False}}, "source_clock_invalid"),
        ({"metadata": {}}, "missing_experiment_session_id"),
    ],
)
def test_exporter_rejects_open_invalid_or_incompletely_written_sessions(
    tmp_path, session_change, expected_reason
):
    session_dir, _ = _session(tmp_path / "session")
    session_path = session_dir / "session.json"
    session = json.loads(session_path.read_text(encoding="utf-8"))
    session.update(session_change)
    session_path.write_text(json.dumps(session), encoding="utf-8")

    report = export_dataset([session_dir], tmp_path / "deepcraft-data")

    assert report["accepted_trials"] == 0
    assert report["rejection_counts"] == {expected_reason: 1}


def _read_track(path: Path) -> list[tuple[float, float]]:
    with path.open("r", newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        return [(float(row["Time"]), float(row[reader.fieldnames[1]])) for row in reader]


def _recorder_frame(
    sequence,
    timestamp_ms,
    *,
    command_sequence=10,
    command=0,
    state=0,
    position=100,
    target=100,
):
    frame = [0.0] * 68
    for base in (0, 20, 40):
        frame[base + 12] = 1.0
        frame[base + 13] = 1.0
        frame[base + 14] = 1.0
        frame[base + 15] = 1.0
        frame[base + 16] = 10.0
        frame[base + 17] = 10.0
        frame[base + 18] = 10.0
        frame[base + 19] = 10.0
    frame[40] = 0.3
    frame[42] = float(position)
    frame[43] = float(target)
    frame[47] = float(command)
    frame[49] = float(state)
    frame[50] = 0.0
    frame[51] = 1.0 if command == 1 else 0.0
    frame[52] = 1.0
    frame[53] = 1.0
    frame[54] = 1.0
    frame[55] = 1.0 if command == 1 else 0.0
    frame[56] = 10.0
    frame[57] = 10.0
    frame[58] = 10.0
    frame[59] = 10.0
    source_sequence = sequence & 0xFFFFFFFF
    timestamp = timestamp_ms & 0xFFFFFFFF
    frame[60] = float(source_sequence & 0xFFFF)
    frame[61] = float((source_sequence >> 16) & 0xFFFF)
    frame[62] = float(timestamp & 0xFFFF)
    frame[63] = float((timestamp >> 16) & 0xFFFF)
    frame[64] = 0.0
    frame[65] = 0.0
    frame[66] = float(command_sequence)
    frame[67] = float(command_sequence)
    return frame

