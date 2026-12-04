from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from scara_studio.live_monitor import LiveStatus
from scara_studio.parameter_commit import SettingsCommitCoordinator, SettingsCommitState
from scara_studio.parameters import SettingsCandidate, SettingsReadIdentity, SettingsSnapshot
from scara_studio.protocol import (
    CAP_RETAINED_SETTINGS,
    ControlResult,
    Operation,
    ProgramState,
    RuntimeSnapshot,
    crc32_words,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURE_PATH = ROOT / "docs" / "scara_visual_programming" / "implementation" / "fixtures" / "retained_settings_v1.json"
BOOT_ID = 0x12345678
SESSION_ID = 0x23456789
TRANSACTION_ID = 0x3456789A


@pytest.fixture(scope="module")
def fixture():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


class Harness:
    def __init__(self, fixture):
        self.now = 100.0
        self.queued = []
        self.fixture = fixture
        self.base_cal_crc = fixture["base_calibration_crc32"]
        self.candidate_cal_crc = fixture["candidate_calibration_crc32"]
        self.base_settings_crc = fixture["base_settings_crc32"]
        self.candidate_settings_crc = fixture["candidate_settings_crc32"]
        self.snapshot = SettingsSnapshot.from_words(
            fixture["snapshot_words"],
            received_monotonic_s=self.now,
            control_generation=44,
            runtime_generation=46,
            control_boot_id=BOOT_ID,
            runtime_boot_id=BOOT_ID,
            read_identity=SettingsReadIdentity(
                session_id=0,
                program_revision=0,
                program_crc32=0,
                calibration_fingerprint=self.base_cal_crc,
                tool_fingerprint=0,
            ),
        )
        edit = fixture["edited_candidate"]
        self.candidate = SettingsCandidate(
            edit["calibration"],
            edit["speed_rpm"],
            edit["acceleration"],
            base_settings_crc32=self.base_settings_crc,
        )
        self.coordinator = SettingsCommitCoordinator(
            self.queue,
            clock=lambda: self.now,
            request_timeout_ms=1000,
        )

    def queue(self, request):
        self.queued.append(request)
        return True

    def status(
        self,
        generation,
        *,
        latest_request_id=1,
        result=0,
        session_id=0,
        transaction_echo=0,
        lease_ms=0,
        heartbeat_token=0,
        calibration_crc=None,
        program_state=ProgramState.EMPTY,
        owner=0,
        controller_fault=0,
        capabilities=CAP_RETAINED_SETTINGS,
        control_generation=None,
        runtime_generation=None,
        control_tool_fingerprint=0,
        runtime_tool_fingerprint=None,
    ):
        if calibration_crc is None:
            calibration_crc = self.base_cal_crc
        control = ControlResult(
            capabilities=capabilities,
            max_instructions=256,
            instruction_words=24,
            max_chunk_words=120,
            boot_id=BOOT_ID,
            session_id=session_id,
            completed_request_id=latest_request_id,
            result=result,
            reason=0,
            staging_upload_id=transaction_echo,
            next_chunk_index=0,
            received_words=0,
            active_revision=0,
            active_crc32=0,
            calibration_fingerprint=calibration_crc,
            tool_fingerprint=control_tool_fingerprint,
            command_owner=owner,
            lease_remaining_ms=lease_ms,
            heartbeat_token=heartbeat_token,
            upload_state=0,
            snapshot_generation=(generation if control_generation is None else control_generation),
        )
        runtime = RuntimeSnapshot(
            generation=(generation if runtime_generation is None else runtime_generation),
            boot_id=BOOT_ID,
            session_id=session_id,
            run_id=0,
            program_revision=0,
            image_crc32=0,
            program_state=int(program_state),
            action_phase=0,
            active_pc=0,
            instruction_count=0,
            source_ordinal=0,
            occurrence_ordinal=0,
            action_id=0,
            last_completed_pc=0,
            last_action_result=0,
            completed_action_id=0,
            error=0,
            controller_reject_reason=0,
            controller_fault_word=controller_fault,
            command_owner=owner,
            elapsed_run_ms=0,
            elapsed_action_ms=0,
            heartbeat_age_ms=0,
            pose_um=(0, 0, 0),
            calibration_fingerprint=calibration_crc,
            tool_fingerprint=(
                control_tool_fingerprint
                if runtime_tool_fingerprint is None
                else runtime_tool_fingerprint
            ),
            completed_source_ordinal=0,
            completed_occurrence_ordinal=0,
            flags=0,
            feedback_age_ms=0,
            uptime_ms=100000,
        )
        return LiveStatus(
            control,
            runtime,
            self.now,
            generation_changed_monotonic_s=self.now,
            control_generation_changed_monotonic_s=self.now,
        )

    def begin(self, *, snapshot=None, candidate=None, status=None, legacy_idle=True):
        return self.coordinator.start(
            self.status(42) if status is None else status,
            self.snapshot if snapshot is None else snapshot,
            self.candidate if candidate is None else candidate,
            session_id=SESSION_ID,
            transaction_id=TRANSACTION_ID,
            legacy_idle=legacy_idle,
        )

    def hello_accepted(self, *, lease_ms=1000, generation=44):
        hello = self.queued[-1]
        self.coordinator.request_published(hello, now_monotonic_s=self.now)
        return self.status(
            generation,
            latest_request_id=hello.request_id,
            result=1,
            session_id=SESSION_ID,
            lease_ms=lease_ms,
        )

    def prepare_published(self):
        if not self.queued:
            self.begin()
        status = self.hello_accepted()
        self.coordinator.status_received(status, legacy_idle=True, now_monotonic_s=self.now)
        prepare = self.queued[-1]
        assert prepare.operation == Operation.PREPARE_SETTINGS
        self.coordinator.request_published(prepare, now_monotonic_s=self.now)
        return prepare

    def prepare_accepted(self, *, generation=46):
        prepare = self.queued[-1]
        status = self.status(
            generation,
            latest_request_id=prepare.request_id,
            result=1,
            session_id=SESSION_ID,
            transaction_echo=TRANSACTION_ID,
            lease_ms=900,
            heartbeat_token=prepare.commit_token,
        )
        self.coordinator.status_received(status, legacy_idle=True, now_monotonic_s=self.now)
        return status

    def commit_published(self):
        self.prepare_published()
        self.prepare_accepted()
        commit = self.queued[-1]
        assert commit.operation == Operation.COMMIT_SETTINGS
        self.coordinator.request_published(commit, now_monotonic_s=self.now)
        return commit

    def commit_accepted(self):
        commit = self.queued[-1]
        status = self.status(
            48,
            latest_request_id=commit.request_id,
            result=1,
            session_id=SESSION_ID,
            transaction_echo=TRANSACTION_ID,
            lease_ms=900,
            heartbeat_token=commit.commit_token,
            calibration_crc=self.candidate_cal_crc,
        )
        self.coordinator.status_received(status, legacy_idle=True, now_monotonic_s=self.now)
        return status

    def readback(
        self,
        *,
        generation=50,
        received=None,
        payload=None,
        control_generation=None,
        runtime_generation=None,
        read_identity=None,
    ):
        candidate_words = self.candidate.to_words() if payload is None else tuple(payload)
        raw = (
            0,
            generation,
            BOOT_ID >> 16,
            BOOT_ID & 0xFFFF,
            self.candidate_settings_crc >> 16,
            self.candidate_settings_crc & 0xFFFF,
            *candidate_words,
            0,
            generation,
        )
        snapshot = SettingsSnapshot.from_words(
            raw,
            received_monotonic_s=self.now if received is None else received,
            control_generation=(generation + 2 if control_generation is None else control_generation),
            runtime_generation=(generation + 4 if runtime_generation is None else runtime_generation),
            control_boot_id=BOOT_ID,
            runtime_boot_id=BOOT_ID,
            read_identity=read_identity
            or SettingsReadIdentity(
                session_id=SESSION_ID,
                program_revision=0,
                program_crc32=0,
                calibration_fingerprint=self.candidate_cal_crc,
                tool_fingerprint=0,
            ),
        )
        self.readback_accepted = self.coordinator.settings_snapshot_received(
            snapshot, now_monotonic_s=self.now
        )
        return snapshot


def test_full_transaction_correlates_each_stage_and_releases_only_after_readback(fixture):
    h = Harness(fixture)
    hello = h.begin()
    assert hello.operation == Operation.HELLO
    h.coordinator.request_published(hello, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        44, latest_request_id=hello.request_id, result=1,
        session_id=SESSION_ID, lease_ms=1000, heartbeat_token=hello.commit_token,
    ), legacy_idle=True, now_monotonic_s=h.now)

    prepare = h.queued[-1]
    assert prepare.operation == Operation.PREPARE_SETTINGS
    assert prepare.settings_words == h.candidate.to_words()
    assert prepare.upload_id == TRANSACTION_ID
    assert prepare.program_revision == h.base_settings_crc
    assert prepare.total_image_words == 58
    assert prepare.image_crc32 == h.candidate_settings_crc
    assert prepare.parameter == 1
    h.coordinator.request_published(prepare, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        46, latest_request_id=prepare.request_id, result=1,
        session_id=SESSION_ID, transaction_echo=TRANSACTION_ID, lease_ms=900,
        heartbeat_token=prepare.commit_token,
    ), legacy_idle=True, now_monotonic_s=h.now)

    commit = h.queued[-1]
    assert commit.operation == Operation.COMMIT_SETTINGS
    assert commit.settings_words == ()
    assert commit.upload_id == TRANSACTION_ID
    assert commit.program_revision == h.base_settings_crc
    assert commit.total_image_words == 0
    assert commit.image_crc32 == h.candidate_settings_crc
    h.coordinator.request_published(commit, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        48, latest_request_id=commit.request_id, result=1,
        session_id=SESSION_ID, transaction_echo=TRANSACTION_ID, lease_ms=900,
        heartbeat_token=commit.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert [request.operation for request in h.queued] == [
        Operation.HELLO,
        Operation.PREPARE_SETTINGS,
        Operation.COMMIT_SETTINGS,
    ]

    readback = h.readback()
    assert readback.settings_crc32 == h.candidate_settings_crc
    release = h.queued[-1]
    assert release.operation == Operation.RELEASE_SESSION
    assert release.upload_id == release.program_revision == release.image_crc32 == 0
    assert release.settings_words == ()
    h.coordinator.request_published(release, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        52, latest_request_id=release.request_id, result=1,
        session_id=0, transaction_echo=TRANSACTION_ID, lease_ms=0,
        heartbeat_token=release.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.COMPLETE
    assert len(h.queued) == 4
    assert [request.request_id for request in h.queued] == [2, 3, 4, 5]
    assert [request.commit_token for request in h.queued] == [1, 2, 3, 4]


def test_joint_tool_drift_after_prepare_ack_rejects_before_commit_queue(fixture):
    h = Harness(fixture)
    prepare = h.prepare_published()
    changed_tool = h.snapshot.read_identity.tool_fingerprint ^ 1
    changed = h.status(
        46,
        latest_request_id=prepare.request_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=900,
        heartbeat_token=prepare.commit_token,
        control_tool_fingerprint=changed_tool,
        runtime_tool_fingerprint=changed_tool,
    )

    h.coordinator.status_received(changed, legacy_idle=True, now_monotonic_s=h.now)

    assert [request.operation for request in h.queued] == [
        Operation.HELLO,
        Operation.PREPARE_SETTINGS,
    ]
    assert h.coordinator.state == SettingsCommitState.FAILED
    assert "identity changed before retained-settings COMMIT_SETTINGS" in h.coordinator.error


@pytest.mark.parametrize(
    "failure",
    ["capability", "stale_base", "stale_snapshot", "legacy_busy", "identity", "tool_identity", "joint_tool_drift"],
)
def test_start_fails_closed_on_missing_baseline_evidence(fixture, failure):
    h = Harness(fixture)
    status = h.status(42)
    snapshot = h.snapshot
    candidate = h.candidate
    legacy_idle = True
    if failure == "capability":
        status = h.status(42, capabilities=0)
    elif failure == "stale_base":
        candidate = SettingsCandidate.from_words(
            h.candidate.to_words(), base_settings_crc32=h.base_settings_crc ^ 1
        )
    elif failure == "stale_snapshot":
        snapshot = SettingsSnapshot.from_words(fixture["snapshot_words"])
    elif failure == "legacy_busy":
        legacy_idle = False
    elif failure == "identity":
        calibration = dict(h.candidate.calibration)
        calibration["synchronized_arrival"] = False
        candidate = SettingsCandidate(
            calibration,
            h.candidate.speed_rpm,
            h.candidate.acceleration,
            base_settings_crc32=h.base_settings_crc,
        )
    elif failure == "tool_identity":
        status = h.status(
            42,
            control_tool_fingerprint=0x12345678,
            runtime_tool_fingerprint=0x87654321,
        )
    else:
        status = h.status(
            42,
            control_tool_fingerprint=0x12345678,
            runtime_tool_fingerprint=0x12345678,
        )
    with pytest.raises(Exception):
        h.begin(status=status, snapshot=snapshot, candidate=candidate, legacy_idle=legacy_idle)
    assert not h.queued
    assert h.coordinator.state == SettingsCommitState.IDLE


def test_start_accepts_distinct_locally_valid_window_generations(fixture):
    h = Harness(fixture)
    # SettingsSnapshot is generation 42, with independently guarded control
    # and runtime evidence at 44 and 46. The live control/runtime windows are
    # independently valid at 48 and 50.
    status = h.status(48, control_generation=48, runtime_generation=50)
    hello = h.begin(status=status)
    assert hello.operation == Operation.HELLO
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_HELLO_PUBLISH
    assert h.queued == [hello]

    h.coordinator.request_published(hello, now_monotonic_s=h.now)
    hello_result = h.status(
        52,
        control_generation=52,
        runtime_generation=54,
        latest_request_id=hello.request_id,
        result=1,
        session_id=SESSION_ID,
        lease_ms=1000,
    )
    h.coordinator.status_received(
        hello_result,
        legacy_idle=True,
        now_monotonic_s=h.now,
    )
    assert h.queued[-1].operation == Operation.PREPARE_SETTINGS


def test_joint_identity_drift_after_apply_rejects_before_prepare_publication(fixture):
    h = Harness(fixture)
    hello = h.begin()
    h.coordinator.request_published(hello, now_monotonic_s=h.now)
    changed = h.status(
        44,
        latest_request_id=hello.request_id,
        result=1,
        session_id=SESSION_ID,
        lease_ms=1000,
        control_tool_fingerprint=0x12345678,
        runtime_tool_fingerprint=0x12345678,
    )

    h.coordinator.status_received(
        changed,
        legacy_idle=True,
        now_monotonic_s=h.now,
    )
    assert [request.operation for request in h.queued] == [Operation.HELLO]
    assert h.coordinator.state == SettingsCommitState.FAILED


@pytest.mark.parametrize(
    ("control_generation", "runtime_generation"),
    [
        (0, 42),
        (1, 42),
        (0x1_0000_0000, 42),
        (True, 42),
        (42, 0),
        (42, 1),
        (42, 0x1_0000_0000),
        (42, True),
    ],
)
def test_start_rejects_invalid_generation_in_each_status_window(
    fixture, control_generation, runtime_generation
):
    h = Harness(fixture)
    status = h.status(
        42,
        control_generation=control_generation,
        runtime_generation=runtime_generation,
    )
    with pytest.raises(Exception):
        h.begin(status=status)
    assert not h.queued
    assert h.coordinator.state == SettingsCommitState.IDLE


def test_wrong_hello_session_and_stale_or_duplicate_results_never_advance(fixture):
    h = Harness(fixture)
    hello = h.begin()
    h.coordinator.request_published(hello, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        44, latest_request_id=hello.request_id, result=1,
        session_id=SESSION_ID + 1, lease_ms=1000,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 1

    h = Harness(fixture)
    prepare = h.prepare_published()
    old_generation = h.status(
        46, latest_request_id=prepare.request_id - 1, result=1,
        session_id=SESSION_ID, lease_ms=900,
    )
    assert not h.coordinator.status_received(old_generation, legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_PREPARE_ACK
    altered_echo = h.status(
        48, latest_request_id=prepare.request_id, result=1,
        session_id=SESSION_ID, transaction_echo=TRANSACTION_ID + 1, lease_ms=900,
    )
    h.coordinator.status_received(altered_echo, legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 2


def test_published_prepare_commit_and_release_timeouts_are_uncertain_without_replay(fixture):
    h = Harness(fixture)
    prepare = h.prepare_published()
    h.now += 1.1
    assert h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 2
    assert h.queued[-1] == prepare

    h = Harness(fixture)
    commit = h.commit_published()
    h.now += 1.1
    assert h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert len(h.queued) == 3
    h.readback(generation=50)
    assert len(h.queued) == 3  # no fresh public result has closed the COMMIT request
    h.coordinator.status_received(h.status(
        52,
        latest_request_id=commit.request_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=700,
        heartbeat_token=commit.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.queued[-1].operation == Operation.RELEASE_SESSION
    assert len(h.queued) == 4

    h = Harness(fixture)
    h.commit_published()
    h.commit_accepted()
    h.readback()
    release = h.queued[-1]
    h.coordinator.request_published(release, now_monotonic_s=h.now)
    h.now += 1.1
    assert h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 4


def test_queued_commit_has_no_publication_deadline_then_inflight_timeout_reconciles(fixture):
    h = Harness(fixture)
    h.prepare_published()
    h.prepare_accepted()
    commit = h.queued[-1]
    assert commit.operation == Operation.COMMIT_SETTINGS

    # Time spent in the worker queue cannot become a safe FAILED outcome while
    # the final-token FC16 might still begin later.
    h.now += 2.0
    assert not h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_COMMIT_PUBLISH

    assert h.coordinator.request_started(commit, now_monotonic_s=h.now)
    h.now += 1.1
    assert h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert not h.coordinator.request_published(commit, now_monotonic_s=h.now)
    assert [request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS] == [commit]

    # Exact readback is allowed to reconcile the late publication, but RELEASE
    # waits until a fresh public status has closed or superseded COMMIT.
    h.readback(generation=50)
    assert len(h.queued) == 3
    h.coordinator.status_received(h.status(
        52,
        latest_request_id=commit.request_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=700,
        heartbeat_token=commit.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.queued[-1].operation == Operation.RELEASE_SESSION
    assert len([request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS]) == 1


def test_queue_expiry_before_worker_start_is_safe_and_late_callbacks_are_ignored(fixture):
    h = Harness(fixture)
    hello = h.begin()
    h.now += 10.0
    assert not h.coordinator.tick(now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_HELLO_PUBLISH

    # The worker's TTL removes the item before reporting this known-not-started
    # rejection. Late callbacks cannot resurrect the failed transaction.
    assert h.coordinator.request_rejected(hello, "request expired before publication")
    assert h.coordinator.state == SettingsCommitState.FAILED
    assert not h.coordinator.request_started(hello, now_monotonic_s=h.now)
    assert not h.coordinator.request_published(hello, now_monotonic_s=h.now)
    assert h.queued == [hello]


def test_abort_racing_queued_start_signal_never_reports_safe_failed(fixture):
    h = Harness(fixture)
    h.prepare_published()
    h.prepare_accepted()
    commit = h.queued[-1]

    # Simulate UI abort/reconnect being handled before the worker's queued Qt
    # start signal is delivered, even though its FC16 may already be running.
    h.coordinator.abort("Extension disconnected during settings COMMIT")
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert not h.coordinator.request_started(commit, now_monotonic_s=h.now)
    assert not h.coordinator.request_published(commit, now_monotonic_s=h.now)
    assert [request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS] == [commit]


def test_started_commit_worker_rejection_is_uncertain_and_reconcilable(fixture):
    h = Harness(fixture)
    h.prepare_published()
    h.prepare_accepted()
    commit = h.queued[-1]
    assert h.coordinator.request_started(commit, now_monotonic_s=h.now)
    assert h.coordinator.request_rejected(commit, "worker endpoint changed during FC16")
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert h.coordinator.error is not None
    assert len([request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS]) == 1


def test_stop_fault_or_boot_race_after_publication_fails_uncertain(fixture):
    h = Harness(fixture)
    prepare = h.prepare_published()
    race = h.status(
        46,
        latest_request_id=prepare.request_id,
        result=3,
        session_id=SESSION_ID,
        lease_ms=900,
        program_state=ProgramState.RUNNING,
    )
    h.coordinator.status_received(race, legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 2

    h = Harness(fixture)
    prepare = h.prepare_published()
    changed_boot = h.status(
        46, latest_request_id=prepare.request_id, result=3,
        session_id=SESSION_ID, lease_ms=900,
    )
    changed_boot = replace(
        changed_boot,
        control=replace(changed_boot.control, boot_id=BOOT_ID + 1),
    )
    h.coordinator.status_received(changed_boot, legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN


def test_readback_must_be_fresh_and_exact_before_release(fixture):
    h = Harness(fixture)
    h.commit_published()
    h.commit_accepted()
    bad = list(h.candidate.to_words())
    bad[56] += 1
    # The malformed readback's CRC differs too, so it cannot be decoded as a
    # coherent snapshot and the coordinator must remain unable to release.
    payload_crc = crc32_words(bad)
    raw = (
        0, 50, BOOT_ID >> 16, BOOT_ID & 0xFFFF,
        payload_crc >> 16, payload_crc & 0xFFFF,
        *bad, 0, 50,
    )
    wrong = SettingsSnapshot.from_words(
        raw,
        received_monotonic_s=h.now,
        control_generation=50,
        runtime_generation=50,
        control_boot_id=BOOT_ID,
        runtime_boot_id=BOOT_ID,
        read_identity=SettingsReadIdentity(
            session_id=SESSION_ID,
            program_revision=0,
            program_crc32=0,
            calibration_fingerprint=h.candidate_cal_crc,
            tool_fingerprint=0,
        ),
    )
    assert not h.coordinator.settings_snapshot_received(wrong, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 3


@pytest.mark.parametrize(
    ("identity_field", "changed_value"),
    [
        ("session_id", SESSION_ID + 1),
        ("program_revision", 1),
        ("program_crc32", 1),
        ("tool_fingerprint", 1),
    ],
)
def test_readback_rejects_identity_drift_without_releasing(
    fixture, identity_field, changed_value
):
    h = Harness(fixture)
    h.commit_published()
    h.commit_accepted()
    identity = SettingsReadIdentity(
        session_id=SESSION_ID,
        program_revision=0,
        program_crc32=0,
        calibration_fingerprint=h.candidate_cal_crc,
        tool_fingerprint=0,
    )
    changed_identity = replace(identity, **{identity_field: changed_value})

    h.readback(read_identity=changed_identity)

    assert not h.readback_accepted
    assert h.coordinator.state == SettingsCommitState.UNCERTAIN
    assert len(h.queued) == 3
    assert Operation.RELEASE_SESSION not in [request.operation for request in h.queued]


def test_heartbeat_waits_until_lifecycle_request_is_correlated(fixture):
    h = Harness(fixture)
    hello = h.begin()
    h.coordinator.request_published(hello, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        44, latest_request_id=hello.request_id, result=1,
        session_id=SESSION_ID, lease_ms=500, heartbeat_token=hello.commit_token,
    ), legacy_idle=True, now_monotonic_s=h.now)
    prepare = h.queued[-1]
    assert prepare.operation == Operation.PREPARE_SETTINGS
    assert len(h.queued) == 2
    h.coordinator.request_published(prepare, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        46, latest_request_id=prepare.request_id, result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=500,
        heartbeat_token=prepare.commit_token,
    ), legacy_idle=True, now_monotonic_s=h.now)
    commit = h.queued[-1]
    assert commit.operation == Operation.COMMIT_SETTINGS
    assert commit.request_id == prepare.request_id + 1
    assert commit.commit_token == prepare.commit_token + 1
    h.coordinator.request_published(commit, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        48, latest_request_id=commit.request_id, result=1,
        session_id=SESSION_ID, transaction_echo=TRANSACTION_ID,
        lease_ms=500, heartbeat_token=commit.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    heartbeat = h.queued[-1]
    assert heartbeat.operation == Operation.HEARTBEAT
    assert heartbeat.request_id == commit.request_id + 1
    assert heartbeat.commit_token == commit.commit_token + 1
    h.coordinator.request_published(heartbeat, now_monotonic_s=h.now)
    h.coordinator.status_received(h.status(
        50, latest_request_id=commit.request_id, result=1,
        session_id=SESSION_ID, transaction_echo=TRANSACTION_ID,
        lease_ms=1000, heartbeat_token=heartbeat.commit_token,
        calibration_crc=h.candidate_cal_crc,
    ), legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert h.coordinator._heartbeat_request is None
    assert h.coordinator._last_request_id == heartbeat.request_id


def test_advanced_public_request_id_reconciles_commit_by_readback_without_opcode_identity(fixture):
    h = Harness(fixture)
    commit = h.commit_published()
    newer_public_id = commit.request_id + 1
    recovery_status = h.status(
        50,
        control_generation=50,
        runtime_generation=52,
        latest_request_id=newer_public_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=800,
        heartbeat_token=commit.commit_token + 1,
        calibration_crc=h.candidate_cal_crc,
        program_state=ProgramState.ABORTED,
    )
    # The control result format has no operation field. Treat the superseding
    # public request as uncertainty; exact coherent readback is the only path
    # that can authorize a later RELEASE.
    h.coordinator.status_received(recovery_status, legacy_idle=False, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert len(h.queued) == 3
    h.readback(generation=52)
    assert len(h.queued) == 3  # legacy STOP/command gate remains busy

    quiescent = h.status(
        54,
        control_generation=54,
        runtime_generation=56,
        latest_request_id=newer_public_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=700,
        heartbeat_token=commit.commit_token + 1,
        calibration_crc=h.candidate_cal_crc,
        program_state=ProgramState.ABORTED,
    )
    h.coordinator.status_received(quiescent, legacy_idle=True, now_monotonic_s=h.now)
    release = h.queued[-1]
    assert release.operation == Operation.RELEASE_SESSION
    assert release.request_id == newer_public_id + 1
    assert release.commit_token == commit.commit_token + 2


def test_stop_preempted_heartbeat_preserves_commit_readback_reconciliation(fixture):
    h = Harness(fixture)
    commit = h.commit_published()
    newer_public_id = commit.request_id + 1
    recovery_status = h.status(
        50,
        latest_request_id=newer_public_id,
        result=1,
        session_id=SESSION_ID,
        transaction_echo=TRANSACTION_ID,
        lease_ms=500,
        heartbeat_token=commit.commit_token + 1,
        calibration_crc=h.candidate_cal_crc,
        program_state=ProgramState.ABORTED,
    )
    h.coordinator.status_received(recovery_status, legacy_idle=True, now_monotonic_s=h.now)
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert h.coordinator._commit_reconciliation_required
    heartbeat = h.queued[-1]
    assert heartbeat.operation == Operation.HEARTBEAT

    readback_deadline = h.coordinator._readback_deadline
    identity = (
        h.coordinator._candidate,
        h.coordinator._candidate_crc32,
        h.coordinator._expected_boot_id,
        h.coordinator._session_id,
        h.coordinator._transaction_id,
        h.coordinator._last_request_id,
        h.coordinator._last_commit_token,
        h.coordinator._last_nonheartbeat_request_id,
        h.coordinator._commit_result_received_at,
    )
    assert h.coordinator.request_rejected(heartbeat, "STOP preempted queued HEARTBEAT")

    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_READBACK
    assert h.coordinator.error is not None and "STOP preempted" in h.coordinator.error
    assert h.coordinator._heartbeat_request is None
    assert not h.coordinator._heartbeat_started
    assert not h.coordinator._heartbeat_published
    assert h.coordinator._heartbeat_deadline is None
    assert h.coordinator._heartbeat_suppressed_after_preemption
    assert h.coordinator._readback_deadline == readback_deadline
    assert h.coordinator._commit_reconciliation_required
    assert identity == (
        h.coordinator._candidate,
        h.coordinator._candidate_crc32,
        h.coordinator._expected_boot_id,
        h.coordinator._session_id,
        h.coordinator._transaction_id,
        h.coordinator._last_request_id,
        h.coordinator._last_commit_token,
        h.coordinator._last_nonheartbeat_request_id,
        h.coordinator._commit_result_received_at,
    )

    # Further fresh status cannot enqueue another heartbeat. Exact settings
    # readback remains the sole path forward and then authorizes RELEASE under
    # the normal fresh quiescent status gate.
    h.coordinator.status_received(
        h.status(
            52,
            latest_request_id=newer_public_id,
            result=1,
            session_id=SESSION_ID,
            transaction_echo=TRANSACTION_ID,
            lease_ms=700,
            heartbeat_token=commit.commit_token + 1,
            calibration_crc=h.candidate_cal_crc,
            program_state=ProgramState.ABORTED,
        ),
        legacy_idle=True,
        now_monotonic_s=h.now,
    )
    assert len([request for request in h.queued if request.operation == Operation.HEARTBEAT]) == 1
    assert len([request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS]) == 1

    h.readback(generation=54)
    assert h.coordinator._readback_verified
    assert not h.coordinator._commit_reconciliation_required
    assert h.coordinator.error is None
    assert h.coordinator.state == SettingsCommitState.WAITING_FOR_RELEASE_PUBLISH
    assert h.queued[-1].operation == Operation.RELEASE_SESSION
    assert len([request for request in h.queued if request.operation == Operation.COMMIT_SETTINGS]) == 1

