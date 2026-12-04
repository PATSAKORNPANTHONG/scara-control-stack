"""Export verified Z-lift trials as paired DEEPCRAFT regression tracks."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import uuid
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SAMPLE_PERIOD_MS = 10
MAX_SOURCE_GAP_MS = 25
MAX_J3_CURRENT_AGE_MS = 30
CURRENT_VALUE_INDEX = 40
MOTION_FAULT_INDEX = 50
CURRENT_VALID_INDEX = 52
CURRENT_AGE_INDEX = 56
SOURCE_SEQUENCE_LOW_INDEX = 60
SOURCE_SEQUENCE_HIGH_INDEX = 61
SOURCE_TIME_LOW_INDEX = 62
SOURCE_TIME_HIGH_INDEX = 63
BOOT_GENERATION_LOW_INDEX = 64
BOOT_GENERATION_HIGH_INDEX = 65
COMMAND_SEQUENCE_INDEX = 66
ACCEPTED_SEQUENCE_INDEX = 67
U16_MODULUS = 1 << 16
U32_MODULUS = 1 << 32
U32_HALF = 1 << 31
RAW_HEADER = [f"f{index}" for index in range(68)]


@dataclass(frozen=True)
class _Frame:
    source_ms: int
    source_sequence: int
    boot_generation: int
    command_sequence: int
    accepted_sequence: int
    current_a: float
    current_valid: float
    current_age_ms: float
    motion_fault: float


def export_dataset(
    session_dirs: list[Path],
    output: Path,
    *,
    window_ms: int = 500,
    offset_ms: int = 0,
) -> dict[str, Any]:
    """Create one `.data` input/label pair per eligible trial.

    ``output`` must be a new or empty directory. The returned report also
    includes every trial rejected by state, truth, source identity, timing, or
    signal-quality checks.
    """
    if not session_dirs:
        raise ValueError("Provide at least one capture session directory")
    if isinstance(window_ms, bool) or not isinstance(window_ms, int) or window_ms <= 0:
        raise ValueError("window_ms must be a positive integer")
    if isinstance(offset_ms, bool) or not isinstance(offset_ms, int) or offset_ms < 0:
        raise ValueError("offset_ms must be a nonnegative integer")

    output = Path(output)
    if output.exists():
        if not output.is_dir() or any(output.iterdir()):
            raise FileExistsError(f"Output must be a new or empty directory: {output}")
    else:
        output.mkdir(parents=True)

    accepted: list[dict[str, Any]] = []
    rejections: list[dict[str, Any]] = []
    source_files: list[dict[str, Any]] = []
    seen_trial_ids: set[tuple[str, str]] = set()

    for session_dir in sorted((Path(path) for path in session_dirs), key=lambda item: str(item)):
        loaded = _load_capture(session_dir)
        if isinstance(loaded, str):
            rejections.append(_rejection(session_dir, None, loaded))
            continue

        session, capture_session_id, frames, outcome_events, file_hashes = loaded
        source_files.append(
            {
                "session_id": session["session_id"],
                "capture_session_id": capture_session_id,
                "experiment_session_id": session["experiment_session_id"],
                "directory": str(session_dir),
                "sha256": file_hashes,
            }
        )

        trials_doc = session["trials_doc"]
        for trial in trials_doc["trials"]:
            trial_id = trial.get("trial_id") if isinstance(trial, dict) else None
            duplicate_key = (capture_session_id, str(trial_id))
            if trial_id is not None and duplicate_key in seen_trial_ids:
                rejections.append(_rejection(session_dir, trial_id, "duplicate_trial_id"))
                continue
            if trial_id is not None:
                seen_trial_ids.add(duplicate_key)

            result = _export_trial(
                session,
                capture_session_id,
                frames,
                outcome_events,
                trial,
                window_ms=window_ms,
                offset_ms=offset_ms,
            )
            if isinstance(result, str):
                rejections.append(_rejection(session_dir, trial_id, result, trial))
                continue

            record, input_values, mass_g = result
            folder_name = f"{session['session_id']}_{trial['trial_id']}"
            trial_dir = output / folder_name
            trial_dir.mkdir()
            input_path = trial_dir / "input.data"
            label_path = trial_dir / "mass.data"
            _write_track(
                input_path,
                "j3_current_a",
                ((index * SAMPLE_PERIOD_MS / 1000.0, value) for index, value in enumerate(input_values)),
            )
            _write_track(
                label_path,
                "actual_mass_g",
                ((index * SAMPLE_PERIOD_MS / 1000.0, mass_g) for index in range(len(input_values))),
            )
            record["files"] = {
                "input": {"path": str(input_path.relative_to(output)), "sha256": _sha256(input_path)},
                "label": {"path": str(label_path.relative_to(output)), "sha256": _sha256(label_path)},
            }
            accepted.append(record)

    rejection_counts = dict(sorted(Counter(item["reason"] for item in rejections).items()))
    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "format": "deepcraft_regression_data_tracks",
        "deepcraft_import": {
            "recording_layout": "one folder per trial; select input.data as Data Track and mass.data as Label Track",
            "data_columns": ["Time", "j3_current_a"],
            "label_columns": ["Time", "actual_mass_g"],
            "time_unit": "seconds from start of recording",
            "target_values": "actual_mass_g repeated at each input timestamp",
        },
        "input_features": ["j3_current_a"],
        "target": {"name": "actual_mass_g", "unit": "g"},
        "groups": "experiment_session_id",
        "window": {
            "offset_ms_from_motion_start": offset_ms,
            "duration_ms": window_ms,
            "endpoint": "[start, end)",
            "sample_period_ms": SAMPLE_PERIOD_MS,
        },
        "resampling": {
            "method": "linear_interpolation_on_10ms_grid",
            "max_source_gap_ms": MAX_SOURCE_GAP_MS,
            "interpolate_across_sequence_gaps": False,
        },
        "quality_policy": {
            "j3_current_valid_feature": CURRENT_VALID_INDEX,
            "j3_current_max_age_ms": MAX_J3_CURRENT_AGE_MS,
            "motion_fault_must_be_zero": True,
            "source_sequence_must_be_contiguous": True,
            "boot_generation_and_accepted_command_must_match_trial": True,
        },
        "normalization_policy": "none; fit any normalization only on training sessions",
        "source_sessions": source_files,
        "accepted_trials": len(accepted),
        "rejected_trials": len(rejections),
        "rejection_counts": rejection_counts,
        "accepted": accepted,
        "rejections": rejections,
    }
    manifest_path = output / "export_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return {
        "accepted_trials": len(accepted),
        "rejected_trials": len(rejections),
        "rejection_counts": rejection_counts,
        "rejections": rejections,
        "output": str(output),
        "manifest": str(manifest_path),
    }


def _load_capture(
    session_dir: Path,
) -> tuple[dict[str, Any], str, list[_Frame], dict[str, dict[str, Any]], dict[str, str]] | str:
    required_files = ("session.json", "trials.json", "raw.csv", "events.jsonl")
    paths = {name: session_dir / name for name in required_files}
    missing = [name for name, path in paths.items() if not path.is_file()]
    if missing:
        if "events.jsonl" in missing:
            return "missing_events_file"
        return "missing_capture_files"
    try:
        session = json.loads(paths["session.json"].read_text(encoding="utf-8"))
        trials_doc = json.loads(paths["trials.json"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return "invalid_capture_json"
    if not isinstance(session, dict) or not isinstance(trials_doc, dict):
        return "invalid_capture_json"
    if session.get("schema_version") != SCHEMA_VERSION or trials_doc.get("schema_version") != SCHEMA_VERSION:
        return "unsupported_schema_version"
    if session.get("state") != "stopped":
        return "session_not_closed"
    if session.get("session_valid") is not True:
        return "session_invalid"
    source_clock = session.get("source_clock")
    if not isinstance(source_clock, dict) or source_clock.get("valid") is not True:
        return "source_clock_invalid"
    rows_queued = _number_int(session.get("rows_queued"))
    rows_written = _number_int(session.get("rows_written"))
    if rows_queued is None or rows_written is None or rows_queued != rows_written:
        return "capture_write_loss"

    session_id = _uuid_text(session.get("session_id"))
    capture_session_id = _uuid_text(session.get("capture_session_id"))
    if session_id is None or capture_session_id is None:
        return "invalid_session_identity"
    metadata = session.get("metadata")
    group_id = metadata.get("experiment_session_id") if isinstance(metadata, dict) else None
    if not isinstance(group_id, str) or not group_id.strip():
        return "missing_experiment_session_id"
    group_id = group_id.strip()
    if len(group_id) > 128:
        return "invalid_experiment_session_id"
    if trials_doc.get("session_id") != session_id or trials_doc.get("capture_session_id") != capture_session_id:
        return "capture_identity_mismatch"
    trials = trials_doc.get("trials")
    if not isinstance(trials, list):
        return "invalid_trials_manifest"

    outcome_events: dict[str, dict[str, Any]] = {}
    try:
        event_lines = paths["events.jsonl"].read_text(encoding="utf-8").splitlines()
        for line in event_lines:
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                return "invalid_events_jsonl"
            if event.get("type") != "trial_outcome_recorded":
                continue
            event_trial_id = _uuid_text(event.get("trial_id"))
            if event_trial_id is None:
                return "invalid_events_jsonl"
            if event.get("capture_session_id") != capture_session_id:
                return "event_capture_identity_mismatch"
            # The append order is the correction order. Keep the last audit
            # event for each trial and compare it with trials.json below.
            outcome_events[event_trial_id] = event
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return "invalid_events_jsonl"

    origin_raw = _number_int(session.get("source_timestamp_origin_raw_ms"))
    origin_unwrapped = _number_int(session.get("source_timestamp_origin_unwrapped_ms"))
    if origin_raw is None or not 0 <= origin_raw < U32_MODULUS or origin_unwrapped is None:
        return "invalid_source_clock_origin"
    source_schema = session.get("raw_schema")
    if isinstance(source_schema, dict) and "header" in source_schema and source_schema["header"] != RAW_HEADER:
        return "raw_schema_mismatch"

    try:
        with paths["raw.csv"].open("r", newline="", encoding="utf-8-sig") as stream:
            reader = csv.reader(stream)
            if next(reader, None) != RAW_HEADER:
                return "raw_schema_mismatch"
            rows = [[float(value) for value in row] for row in reader]
    except (OSError, UnicodeDecodeError, csv.Error, ValueError):
        return "invalid_raw_csv"
    if not rows:
        return "empty_raw_csv"
    if len(rows) != rows_written:
        return "capture_row_count_mismatch"
    if any(len(row) != 68 for row in rows):
        return "invalid_raw_row_width"

    frames: list[_Frame] = []
    for row in rows:
        source_seq = _join_u32(row[SOURCE_SEQUENCE_LOW_INDEX], row[SOURCE_SEQUENCE_HIGH_INDEX])
        raw_time = _join_u32(row[SOURCE_TIME_LOW_INDEX], row[SOURCE_TIME_HIGH_INDEX])
        boot_generation = _join_u32(row[BOOT_GENERATION_LOW_INDEX], row[BOOT_GENERATION_HIGH_INDEX])
        command_sequence = _number_int(row[COMMAND_SEQUENCE_INDEX])
        accepted_sequence = _number_int(row[ACCEPTED_SEQUENCE_INDEX])
        current = row[CURRENT_VALUE_INDEX]
        current_valid = row[CURRENT_VALID_INDEX]
        current_age = row[CURRENT_AGE_INDEX]
        motion_fault = row[MOTION_FAULT_INDEX]
        if None in (source_seq, raw_time, boot_generation, command_sequence, accepted_sequence):
            return "invalid_source_identity"
        if not 0 <= command_sequence < U16_MODULUS or not 0 <= accepted_sequence < U16_MODULUS:
            return "invalid_source_identity"
        if not all(math.isfinite(value) for value in (current, current_valid, current_age, motion_fault)):
            return "invalid_current_measurement"
        # A signed modular delta handles captures before and after the session
        # origin, including a 32-bit source timestamp wrap.
        source_delta = ((raw_time - origin_raw + U32_HALF) % U32_MODULUS) - U32_HALF
        frames.append(
            _Frame(
                source_ms=origin_unwrapped + source_delta,
                source_sequence=source_seq,
                boot_generation=boot_generation,
                command_sequence=command_sequence,
                accepted_sequence=accepted_sequence,
                current_a=current,
                current_valid=current_valid,
                current_age_ms=current_age,
                motion_fault=motion_fault,
            )
        )
    for before, after in pairwise(frames):
        if after.source_ms <= before.source_ms:
            return "source_time_not_increasing"

    session_data = dict(session)
    session_data["session_id"] = session_id
    session_data["experiment_session_id"] = group_id
    session_data["trials_doc"] = trials_doc
    file_hashes = {name: _sha256(path) for name, path in paths.items()}
    return session_data, capture_session_id, frames, outcome_events, file_hashes


def _export_trial(
    session: dict[str, Any],
    capture_session_id: str,
    frames: list[_Frame],
    outcome_events: dict[str, dict[str, Any]],
    trial: Any,
    *,
    window_ms: int,
    offset_ms: int,
) -> tuple[dict[str, Any], list[float], float] | str:
    if not isinstance(trial, dict):
        return "invalid_trial_manifest"
    trial_id = _uuid_text(trial.get("trial_id"))
    if trial_id is None:
        return "invalid_trial_identity"
    trial_capture_id = trial.get("capture_session_id")
    if not isinstance(trial_capture_id, str) or not trial_capture_id.strip():
        return "missing_trial_capture_identity"
    if trial_capture_id != capture_session_id:
        return "trial_capture_identity_mismatch"
    trial_metadata = trial.get("metadata")
    trial_group_id = (
        trial_metadata.get("experiment_session_id")
        if isinstance(trial_metadata, dict)
        else None
    )
    if not isinstance(trial_group_id, str) or not trial_group_id.strip():
        return "missing_trial_experiment_session_id"
    if trial_group_id.strip() != session["experiment_session_id"]:
        return "experiment_session_identity_mismatch"
    if trial.get("state") != "completed":
        return "trial_not_completed"

    mass_g = trial.get("actual_mass_g")
    if isinstance(mass_g, bool) or not isinstance(mass_g, (int, float)):
        return "mass_not_numeric"
    try:
        mass_g = float(mass_g)
    except OverflowError:
        return "mass_not_numeric"
    if not math.isfinite(mass_g):
        return "mass_not_numeric"
    outcome = trial.get("outcome")
    truth_status = trial.get("truth_status")
    if (
        outcome == "picked" and truth_status == "verified" and mass_g > 0
    ) or (outcome == "no_pick" and truth_status == "no_pick_verified" and mass_g == 0):
        pass
    elif truth_status in ("verified", "no_pick_verified"):
        return "invalid_verified_truth"
    else:
        return "truth_not_operator_verified"

    outcome_event = outcome_events.get(trial_id)
    if outcome_event is None:
        return "outcome_audit_missing"
    if (
        outcome_event.get("outcome") != outcome
        or outcome_event.get("truth_status") != truth_status
        or not _same_finite_number(outcome_event.get("actual_mass_g"), mass_g)
    ):
        return "outcome_audit_mismatch"

    accepted_ms = _number_int(trial.get("accepted_source_ms"))
    motion_start_ms = _number_int(trial.get("motion_start_source_ms"))
    end_ms = _number_int(trial.get("end_source_ms"))
    capture_start_ms = _number_int(trial.get("trial_source_start_ms"))
    capture_end_ms = _number_int(trial.get("trial_source_end_ms"))
    expected_boot = _number_int(trial.get("device_boot_generation"))
    expected_command = _number_int(trial.get("command_sequence"))
    expected_start_sequence = _number_int(trial.get("source_sequence_start"))
    expected_end_sequence = _number_int(trial.get("source_sequence_end"))
    if None in (accepted_ms, motion_start_ms, end_ms, capture_start_ms, capture_end_ms):
        return "invalid_trial_time_bounds"
    if expected_boot is None or not 0 <= expected_boot < U32_MODULUS:
        return "invalid_trial_boot_identity"
    if expected_command is None or not 0 <= expected_command < U16_MODULUS:
        return "invalid_trial_command_identity"
    if (
        expected_start_sequence is None
        or expected_end_sequence is None
        or not 0 <= expected_start_sequence < U32_MODULUS
        or not 0 <= expected_end_sequence < U32_MODULUS
    ):
        return "invalid_trial_source_sequence_bounds"
    if not (capture_start_ms <= accepted_ms <= motion_start_ms < end_ms <= capture_end_ms):
        return "invalid_trial_time_bounds"

    for event_ms, expected_sequence in (
        (accepted_ms, expected_start_sequence),
        (end_ms, expected_end_sequence),
    ):
        event_frame = next((frame for frame in frames if frame.source_ms == event_ms), None)
        if event_frame is None:
            return "trial_source_identity_missing"
        if (
            event_frame.source_sequence != expected_sequence
            or event_frame.boot_generation != expected_boot
            or event_frame.command_sequence != expected_command
            or event_frame.accepted_sequence != expected_command
        ):
            return "trial_source_identity_mismatch"

    window_start = motion_start_ms + offset_ms
    window_end = window_start + window_ms
    if window_end > end_ms:
        return "short_trial_window"

    # The left bracket may begin before the fixed window, but never more than
    # the allowed source gap away. No sample at or after window_end is used.
    support_start = max(window_start - MAX_SOURCE_GAP_MS, accepted_ms)
    candidate_frames = [
        frame for frame in frames if support_start <= frame.source_ms < window_end
    ]
    if len(candidate_frames) < 2:
        return "insufficient_window_samples"

    for before, after in pairwise(candidate_frames):
        sequence_delta = (after.source_sequence - before.source_sequence) % U32_MODULUS
        if sequence_delta != 1:
            return "source_sequence_gap"
        gap_ms = after.source_ms - before.source_ms
        if gap_ms <= 0:
            return "source_time_not_increasing"
        if gap_ms > MAX_SOURCE_GAP_MS:
            return "source_time_gap"

    for frame in candidate_frames:
        if frame.boot_generation != expected_boot:
            return "boot_generation_mismatch"
        if frame.command_sequence != expected_command or frame.accepted_sequence != expected_command:
            return "command_sequence_mismatch"
        if frame.motion_fault != 0:
            return "motion_fault_present"
        if frame.current_valid != 1:
            return "current_invalid"
        if frame.current_age_ms < 0 or frame.current_age_ms > MAX_J3_CURRENT_AGE_MS:
            return "current_sample_stale"

    grid = list(range(window_start, window_end, SAMPLE_PERIOD_MS))
    times = [frame.source_ms for frame in candidate_frames]
    if not grid or times[0] > grid[0] or times[-1] < grid[-1]:
        return "window_not_fully_covered"
    values = [frame.current_a for frame in candidate_frames]
    resampled: list[float] = []
    right_index = 0
    for target_ms in grid:
        while right_index < len(times) and times[right_index] < target_ms:
            right_index += 1
        if right_index < len(times) and times[right_index] == target_ms:
            value = values[right_index]
        else:
            left_index = right_index - 1
            if left_index < 0 or right_index >= len(times):
                return "window_not_fully_covered"
            left_ms, right_ms = times[left_index], times[right_index]
            gap = right_ms - left_ms
            if gap <= 0 or gap > MAX_SOURCE_GAP_MS:
                return "source_time_gap"
            fraction = (target_ms - left_ms) / gap
            value = values[left_index] + fraction * (values[right_index] - values[left_index])
        if not math.isfinite(value):
            return "invalid_current_measurement"
        resampled.append(float(value))

    record = {
        "session_id": session["session_id"],
        "capture_session_id": capture_session_id,
        "experiment_session_id": session["experiment_session_id"],
        "trial_id": trial_id,
        "command_sequence": expected_command,
        "device_boot_generation": expected_boot,
        "window_start_source_ms": window_start,
        "window_end_source_ms_exclusive": window_end,
        "actual_mass_g": mass_g,
        "truth_status": truth_status,
        "outcome": outcome,
        "sample_count": len(resampled),
        "outcome_audit_event_id": outcome_event.get("event_id"),
        "outcome_audit_source_ms": outcome_event.get("source_ms"),
    }
    return record, resampled, mass_g


def _write_track(path: Path, value_column: str, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("Time", value_column))
        for time_seconds, value in rows:
            writer.writerow((f"{time_seconds:.9f}", f"{value:.9g}"))


def _join_u32(low: float, high: float) -> int | None:
    low_int = _number_int(low)
    high_int = _number_int(high)
    if low_int is None or high_int is None:
        return None
    if not (0 <= low_int < U16_MODULUS and 0 <= high_int < U16_MODULUS):
        return None
    return high_int * U16_MODULUS + low_int


def _number_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value
    if not math.isfinite(value) or not value.is_integer():
        return None
    return int(value)


def _same_finite_number(value: Any, expected: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        numeric_value = float(value)
    except OverflowError:
        return False
    return math.isfinite(numeric_value) and numeric_value == expected


def _uuid_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except (ValueError, AttributeError):
        return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _rejection(
    session_dir: Path,
    trial_id: Any,
    reason: str,
    trial: Any = None,
) -> dict[str, Any]:
    record = {
        "session_directory": str(session_dir),
        "trial_id": trial_id,
        "reason": reason,
    }
    if isinstance(trial, dict):
        record["state"] = trial.get("state")
        record["outcome"] = trial.get("outcome")
        record["truth_status"] = trial.get("truth_status")
        source_reasons = trial.get("exclusion_reasons")
        if isinstance(source_reasons, list):
            record["source_exclusion_reasons"] = source_reasons
    return record
