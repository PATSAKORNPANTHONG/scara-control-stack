from __future__ import annotations

from test_direct_psoc_runner import (
    _Harness,
    _ack_motion,
    _publish_motion,
    _start_motion,
)


def test_stale_move_xy_feedback_reports_bounded_predicate_diagnostics():
    harness = _Harness()
    runner = _start_motion(harness)
    _ack_motion(harness, runner)
    _publish_motion(harness, source_age_ms={91: 700, 120: 700})
    harness.snapshot.position_feedback_age_ms = 700
    harness.snapshot.axis_status_age_ms = (700, 0, 0)
    harness.snapshot.actual_counts = (-54018, 187000, 649981)

    runner.tick()

    assert runner.state == "stopping"
    assert [action[0] for action in harness.actions].count("move_counts") == 1
    assert [action[0] for action in harness.actions].count("stop") == 1
    failure_message = harness.statuses[-1].message
    assert "selected_mask=0x03" in failure_message
    assert "failed=" in failure_message
    assert "position_source_age[IR120]=700.0ms" in failure_message
    assert "position_age_global_raw=700.0ms" in failure_message
    assert "status_source_age[J1]=700.0ms" in failure_message
    assert "status_source_age_ms=J1:700.0ms/raw=700,J2:0.0ms/raw=0" in failure_message
    assert "axis_status_fresh[J1]=false" in failure_message
    assert "motion_fresh[J1]=false" in failure_message
    assert "per_axis_position_age=unavailable" in failure_message
    assert "position_word_rx_ms=" in failure_message
    assert "snapshot_local_age=" in failure_message
    assert "online_mask=0x07" in failure_message
    assert "accepted=42" in failure_message
    assert "state=3,fault=0" in failure_message
    assert "counts_signed=J1:-54018,J2:187000" in failure_message
    assert "active_command=1" in failure_message
    assert "ticket=(seq=42,cmd=1,mask=0x03,session=1)" in failure_message
    assert "current_identity=(seq=42,cmd=1,mask=0x03,session=1)" in failure_message
    assert len(failure_message) <= 1200
