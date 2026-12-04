from __future__ import annotations

from pathlib import Path

import pytest

from scara_studio.feedback_age_model import (
    PositionFeedbackAgeTracker,
    UNKNOWN_AGE_MS,
)


def test_initial_state_is_unavailable_and_stays_so_without_sample_events():
    tracker = PositionFeedbackAgeTracker()
    assert tracker.update(now_ms=0).effective_age_ms == UNKNOWN_AGE_MS
    assert tracker.update(now_ms=10_000).fresh is False
    assert tracker.update(now_ms=20_000).effective_age_ms == UNKNOWN_AGE_MS


def test_accepted_sample_includes_conservative_request_elapsed_time():
    tracker = PositionFeedbackAgeTracker()
    snapshot = tracker.update(
        now_ms=100,
        sample_accepted=True,
        source_age_ms=20,
        request_elapsed_ms=30,
    )
    assert snapshot.effective_age_ms == 50
    assert snapshot.fresh is True


@pytest.mark.parametrize(
    ("source_age_ms", "request_elapsed_ms", "expected_age_ms", "expected_fresh"),
    ((698, 1, 699, True), (699, 1, 700, False)),
)
def test_freshness_boundary_includes_source_age_and_request_elapsed_time(
    source_age_ms, request_elapsed_ms, expected_age_ms, expected_fresh
):
    tracker = PositionFeedbackAgeTracker()
    result = tracker.update(
        now_ms=100,
        sample_accepted=True,
        source_age_ms=source_age_ms,
        request_elapsed_ms=request_elapsed_ms,
    )
    assert result.effective_age_ms == expected_age_ms
    assert result.fresh is expected_fresh


@pytest.mark.parametrize(("elapsed_ms", "expected_fresh"), ((699, True), (700, False), (701, False)))
def test_freshness_boundary_is_strict_at_700_ms(elapsed_ms, expected_fresh):
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=0, sample_accepted=True, source_age_ms=0)
    result = tracker.update(now_ms=elapsed_ms)
    assert result.effective_age_ms == elapsed_ms
    assert result.fresh is expected_fresh


def test_failure_wins_when_accept_and_failure_arrive_together():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=10, sample_accepted=True, source_age_ms=0)
    result = tracker.update(
        now_ms=11,
        sample_accepted=True,
        sample_failed=True,
        source_age_ms=0,
    )
    assert result.effective_age_ms == UNKNOWN_AGE_MS
    assert result.fresh is False


@pytest.mark.parametrize(
    ("source_age_ms", "request_elapsed_ms"),
    ((UNKNOWN_AGE_MS, 0), (65_000, 535), (0, UNKNOWN_AGE_MS), (0, 0xFFFF_FFFF)),
)
def test_unknown_or_unrepresentable_accepted_age_fails_closed(source_age_ms, request_elapsed_ms):
    tracker = PositionFeedbackAgeTracker()
    result = tracker.update(
        now_ms=0,
        sample_accepted=True,
        source_age_ms=source_age_ms,
        request_elapsed_ms=request_elapsed_ms,
    )
    assert result.effective_age_ms == UNKNOWN_AGE_MS
    assert result.fresh is False


def test_age_ages_without_new_events_and_saturates_instead_of_resurrecting():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=100, sample_accepted=True, source_age_ms=0)
    stale = tracker.update(now_ms=800)
    assert stale.effective_age_ms == 700
    assert stale.fresh is False

    boundary = tracker.update(now_ms=65_634)
    assert boundary.effective_age_ms == 65_534
    assert boundary.fresh is False

    expired = tracker.update(now_ms=65_635)
    assert expired.effective_age_ms == UNKNOWN_AGE_MS
    assert expired.fresh is False
    later = tracker.update(now_ms=100_000)
    assert later.effective_age_ms == UNKNOWN_AGE_MS
    assert later.fresh is False


def test_new_valid_sample_recovers_after_failure_or_saturation():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=0, sample_accepted=True, source_age_ms=0)
    tracker.update(now_ms=1, sample_failed=True)
    recovered = tracker.update(now_ms=2, sample_accepted=True, source_age_ms=4)
    assert recovered.effective_age_ms == 4
    assert recovered.fresh is True


def test_one_u32_tick_wrap_is_computed_without_overflow():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=0xFFFF_FFF0, sample_accepted=True, source_age_ms=10)
    wrapped = tracker.update(now_ms=0x20)
    assert wrapped.effective_age_ms == 58
    assert wrapped.fresh is True


def test_large_clock_discontinuity_after_wrap_expires_old_sample():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=0xFFFF_FFF0, sample_accepted=True, source_age_ms=0)
    tracker.update(now_ms=0x20)
    expired = tracker.update(now_ms=0xFFFF_FFF0)
    assert expired.effective_age_ms == UNKNOWN_AGE_MS
    assert expired.fresh is False


def test_long_scan_gap_and_clock_reset_fail_closed():
    tracker = PositionFeedbackAgeTracker()
    tracker.update(now_ms=10_000, sample_accepted=True, source_age_ms=0)
    gap = tracker.update(now_ms=90_000)
    assert gap.effective_age_ms == UNKNOWN_AGE_MS
    assert gap.fresh is False

    reset = tracker.update(now_ms=0)
    assert reset.effective_age_ms == UNKNOWN_AGE_MS
    assert reset.fresh is False


def test_model_rejects_out_of_range_tick_values():
    tracker = PositionFeedbackAgeTracker()
    with pytest.raises(ValueError, match="unsigned 32-bit"):
        tracker.update(now_ms=0x1_0000_0000)


def test_st_contract_has_failure_priority_safe_wrap_and_saturating_age():
    st_path = (
        Path(__file__).parents[3]
        / "Codesys_File"
        / "visual_programming"
        / "FB_RobotPositionFeedbackAge.st"
    ).resolve()
    source = st_path.read_text(encoding="utf-8")

    assert "NowMs : UDINT;" in source
    assert "SampleAccepted : BOOL;" in source
    assert "SampleFailed : BOOL;" in source
    assert "SourceAgeMs : WORD;" in source
    assert "RequestElapsedMs : UDINT;" in source
    assert "EffectiveAgeMs : WORD := WORD#16#FFFF;" in source
    assert "Fresh : BOOL := FALSE;" in source

    failure = source.index("IF SampleFailed THEN")
    accepted = source.index("ELSIF SampleAccepted THEN", failure)
    assert failure < accepted  # A failure must dominate a simultaneous sample.
    assert "IF SourceAgeMs = WORD#16#FFFF THEN" in source
    assert "RequestElapsedMs > (UDINT#65534 - SourceAgeValue)" in source
    assert "TickDeltaMs := (UDINT#16#FFFFFFFF - LastNowMs) + NowMs + UDINT#1;" in source
    assert "IF TickWrapped THEN" in source
    assert "IF SampleWrapCount >= USINT#1 THEN" in source
    assert "TickDeltaMs > (UDINT#65534 - EffectiveAgeAccumulatorMs)" in source
    assert "EffectiveAgeAccumulatorMs := EffectiveAgeAccumulatorMs + TickDeltaMs;" in source
    assert "Fresh := EffectiveAgeAccumulatorMs < UDINT#700;" in source
