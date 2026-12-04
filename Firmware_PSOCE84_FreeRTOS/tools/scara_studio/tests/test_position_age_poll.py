from __future__ import annotations

from pathlib import Path

from scara_studio.feedback_age_model import PositionAgePollModel, UNKNOWN_AGE_MS


def test_poll_starts_after_250ms_and_allows_only_one_outstanding_request():
    poll = PositionAgePollModel()
    assert poll.scan(now_ms=0).request_execute is False
    assert poll.scan(now_ms=249).request_execute is False
    started = poll.scan(now_ms=250)
    assert started.request_execute is True
    assert started.state == poll.WAIT

    pending = poll.scan(now_ms=400, x_busy=True)
    assert pending.request_execute is True
    assert pending.request_abort is False
    assert pending.state == poll.WAIT


def test_done_accepts_source_age_plus_full_elapsed_request_time():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    result = poll.scan(now_ms=350, x_done=True, source_age_ms=10)
    assert result.sample_accepted is True
    assert result.sample_failed is False
    assert result.age.effective_age_ms == 110
    assert result.age.fresh is True
    assert result.read_timed_out is False
    assert result.request_execute is False
    assert result.state == poll.RESET


def test_error_wins_over_simultaneous_done_and_requires_reset_before_repoll():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    result = poll.scan(now_ms=300, x_done=True, x_error=True, source_age_ms=1)
    assert result.sample_accepted is False
    assert result.sample_failed is True
    assert result.age.effective_age_ms == UNKNOWN_AGE_MS
    assert result.request_abort is False
    assert result.state == poll.RESET

    # A terminal output still present must block the next request.
    waiting_reset = poll.scan(now_ms=301, x_error=True)
    assert waiting_reset.request_execute is False
    assert waiting_reset.state == poll.RESET
    reset = poll.scan(now_ms=302)
    assert reset.request_execute is False
    assert reset.state == poll.IDLE
    assert poll.scan(now_ms=551).request_execute is False
    assert poll.scan(now_ms=552).request_execute is True


def test_deadline_wins_over_simultaneous_done_and_error_and_aborts_immediately():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    result = poll.scan(now_ms=750, x_busy=True, x_done=True, x_error=True, source_age_ms=0)
    assert result.request_abort is True
    assert result.request_execute is False
    assert result.sample_failed is True
    assert result.sample_accepted is False
    assert result.age.effective_age_ms == UNKNOWN_AGE_MS
    assert result.read_timed_out is True
    assert result.state == poll.ABORT


def test_late_done_during_abort_reset_is_discarded_then_read_can_recover():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    timeout = poll.scan(now_ms=750, x_busy=True)
    assert timeout.request_abort is True

    abort_fell = poll.scan(now_ms=751, x_done=True, source_age_ms=0)
    assert abort_fell.request_execute is False
    assert abort_fell.request_abort is False
    assert abort_fell.sample_accepted is False
    assert abort_fell.age.effective_age_ms == UNKNOWN_AGE_MS
    assert abort_fell.state == poll.RESET

    # The request outputs must clear before IDLE, then a new poll can start.
    reset = poll.scan(now_ms=752)
    assert reset.state == poll.IDLE
    assert poll.scan(now_ms=1001).request_execute is False
    assert poll.scan(now_ms=1002).request_execute is True
    recovered = poll.scan(now_ms=1102, x_done=True, source_age_ms=20)
    assert recovered.sample_accepted is True
    assert recovered.read_timed_out is False
    assert recovered.age.effective_age_ms == 120
    assert recovered.age.fresh is True


def test_abort_status_is_a_failed_read_and_not_a_success():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    result = poll.scan(now_ms=300, x_aborted=True, x_done=True, source_age_ms=0)
    assert result.sample_failed is True
    assert result.sample_accepted is False
    assert result.age.effective_age_ms == UNKNOWN_AGE_MS


def test_age_ages_during_idle_and_a_stalled_next_read_times_out():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0)
    poll.scan(now_ms=250)
    accepted = poll.scan(now_ms=300, x_done=True, source_age_ms=0)
    assert accepted.age.effective_age_ms == 50

    poll.scan(now_ms=301)  # reset outputs and enter the idle interval
    poll.scan(now_ms=551)  # next request starts
    still_fresh = poll.scan(now_ms=949, x_busy=True)
    assert still_fresh.age.effective_age_ms == 699
    assert still_fresh.age.fresh is True
    stale = poll.scan(now_ms=950, x_busy=True)
    assert stale.age.effective_age_ms == 700
    assert stale.age.fresh is False
    timeout = poll.scan(now_ms=1051, x_busy=True)
    assert timeout.request_abort is True
    assert timeout.age.effective_age_ms == UNKNOWN_AGE_MS
    assert timeout.age.fresh is False


def test_poll_elapsed_and_deadline_work_across_one_u32_wrap():
    poll = PositionAgePollModel()
    poll.scan(now_ms=0xFFFF_FF00)
    started = poll.scan(now_ms=0xFFFF_FFF9)
    assert started.request_execute is False  # 249 ms have elapsed.
    started = poll.scan(now_ms=0xFFFF_FFFA)
    assert started.request_execute is True  # 250 ms across the wrap boundary.
    timeout = poll.scan(now_ms=0x0000_01EE, x_busy=True)
    assert timeout.request_abort is True
    assert timeout.read_timed_out is True


def test_st_poll_contract_orders_deadline_error_then_done_and_guards_reset():
    st_path = (
        Path(__file__).parents[3]
        / "Codesys_File"
        / "visual_programming"
        / "FB_RobotPositionAgePoll.st"
    ).resolve()
    source = st_path.read_text(encoding="utf-8")

    assert "FUNCTION_BLOCK FB_RobotPositionAgePoll" in source
    assert "NowMs : UDINT;" in source
    assert "Slave : IoDrvModbusTCP.ModbusTCPSlave;" in source
    assert "PositionAgeRequest : IoDrvModbusTCP.ModbusRequest;" in source
    assert "PositionAgeBuffer : ARRAY[0..0] OF WORD;" in source
    assert "PositionAgeCommand.FunctionCode := 4;" in source
    assert "PositionAgeCommand.uiReadOffset := 120;" in source
    assert "PositionAgeCommand.uiReadLen := 1;" in source
    assert "usiUnitID := 100," in source
    assert "slave := Slave," in source
    assert "xAbort := PositionAgeRequestAbort," in source
    assert "PT := T#250MS" in source

    deadline = source.index("IF PositionAgeRequestElapsedMs >= UDINT#500 THEN")
    error = source.index("ELSIF PositionAgeRequest.xError OR PositionAgeRequest.xAborted THEN", deadline)
    done = source.index("ELSIF PositionAgeRequest.xDone THEN", error)
    assert deadline < error < done
    assert "PositionAgeRequestAbort := TRUE;" in source[deadline:error]
    assert "PositionAgeSampleFailed := TRUE;" in source[deadline:error]
    assert "PositionAgeSampleAccepted := TRUE;" in source[done:]
    assert "PositionAgePollState := USINT#2;" in source[deadline:error]
    assert "PositionAgePollState := USINT#3;" in source[error:done]
    assert "NOT PositionAgeRequest.xBusy AND" in source
    assert "NOT PositionAgeRequest.xDone AND" in source
    assert "NOT PositionAgeRequest.xError AND" in source
    assert "NOT PositionAgeRequest.xAborted THEN" in source
    assert "SampleFailed := PositionAgeSampleFailed," in source
    assert "RequestElapsedMs := PositionAgeRequestElapsedMs," in source
