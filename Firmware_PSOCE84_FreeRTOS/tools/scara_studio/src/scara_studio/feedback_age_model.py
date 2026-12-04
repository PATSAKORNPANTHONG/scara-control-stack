"""Offline reference for the PLC position-feedback age helper.

This model is for deterministic tests only; it is not PLC execution or target
verification. Keep its acceptance, failure, saturation, and tick-wrap rules in
sync with ``FB_RobotPositionFeedbackAge.st``.
"""

from __future__ import annotations

from dataclasses import dataclass

U32_MASK = 0xFFFF_FFFF
UNKNOWN_AGE_MS = 0xFFFF
MAX_REPRESENTABLE_AGE_MS = 0xFFFE
FRESHNESS_LIMIT_MS = 700


@dataclass(frozen=True)
class PositionFeedbackAge:
    effective_age_ms: int = UNKNOWN_AGE_MS
    fresh: bool = False


class PositionFeedbackAgeTracker:
    """Accumulate source age safely across scans and one modulo-U32 wrap."""

    def __init__(self) -> None:
        self._initialized = False
        self._last_now_ms = 0
        self._have_sample = False
        self._age_ms = UNKNOWN_AGE_MS
        self._sample_wrap_count = 0

    @staticmethod
    def _u32(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= U32_MASK:
            raise ValueError("NowMs must be an unsigned 32-bit integer")
        return value

    @staticmethod
    def _modulo_delta(now_ms: int, last_now_ms: int) -> tuple[int, bool]:
        if now_ms >= last_now_ms:
            return now_ms - last_now_ms, False
        return (U32_MASK - last_now_ms) + now_ms + 1, True

    def update(
        self,
        *,
        now_ms: int,
        sample_accepted: bool = False,
        sample_failed: bool = False,
        source_age_ms: int = UNKNOWN_AGE_MS,
        request_elapsed_ms: int = 0,
    ) -> PositionFeedbackAge:
        """Apply one PLC scan's inputs and return the current age assessment."""
        now_ms = self._u32(now_ms)
        if not isinstance(sample_accepted, bool) or not isinstance(sample_failed, bool):
            raise ValueError("sample event inputs must be bools")

        if not self._initialized:
            tick_delta_ms, tick_wrapped = 0, False
            self._initialized = True
        else:
            tick_delta_ms, tick_wrapped = self._modulo_delta(now_ms, self._last_now_ms)
        self._last_now_ms = now_ms

        if sample_failed:
            self._invalidate()
        elif sample_accepted:
            if (
                isinstance(source_age_ms, bool)
                or not isinstance(source_age_ms, int)
                or not 0 <= source_age_ms <= UNKNOWN_AGE_MS
                or isinstance(request_elapsed_ms, bool)
                or not isinstance(request_elapsed_ms, int)
                or not 0 <= request_elapsed_ms <= U32_MASK
                or source_age_ms == UNKNOWN_AGE_MS
                or source_age_ms > MAX_REPRESENTABLE_AGE_MS
                or request_elapsed_ms > MAX_REPRESENTABLE_AGE_MS - source_age_ms
            ):
                self._invalidate()
            else:
                self._age_ms = source_age_ms + request_elapsed_ms
                self._have_sample = True
                self._sample_wrap_count = 0
        elif self._have_sample:
            if tick_wrapped:
                if self._sample_wrap_count >= 1:
                    self._invalidate()
                else:
                    self._sample_wrap_count += 1

            if self._have_sample:
                if (
                    tick_delta_ms > MAX_REPRESENTABLE_AGE_MS
                    or tick_delta_ms > MAX_REPRESENTABLE_AGE_MS - self._age_ms
                ):
                    self._invalidate()
                else:
                    self._age_ms += tick_delta_ms

        if not self._have_sample:
            return PositionFeedbackAge()
        return PositionFeedbackAge(
            effective_age_ms=self._age_ms,
            fresh=self._age_ms < FRESHNESS_LIMIT_MS,
        )

    def _invalidate(self) -> None:
        self._have_sample = False
        self._age_ms = UNKNOWN_AGE_MS
        self._sample_wrap_count = 0


@dataclass(frozen=True)
class PositionAgePollScan:
    """One deterministic poll-FB scan result; offline reference only."""

    request_execute: bool
    request_abort: bool
    sample_accepted: bool
    sample_failed: bool
    age: PositionFeedbackAge
    read_timed_out: bool
    state: str


class PositionAgePollModel:
    """Offline model of the bounded IR120 request/abort/reset state machine."""

    IDLE = "idle"
    WAIT = "wait"
    ABORT = "abort"
    RESET = "reset"

    def __init__(self, *, poll_interval_ms: int = 250, deadline_ms: int = 500) -> None:
        if poll_interval_ms <= 0 or deadline_ms <= 0:
            raise ValueError("poll interval and deadline must be positive")
        self.poll_interval_ms = poll_interval_ms
        self.deadline_ms = deadline_ms
        self.state = self.IDLE
        self._idle_started_at: int | None = None
        self._request_started_at: int | None = None
        self._read_timed_out = False
        self._age_tracker = PositionFeedbackAgeTracker()

    @staticmethod
    def _u32_elapsed(now_ms: int, start_ms: int) -> int:
        return PositionFeedbackAgeTracker._modulo_delta(now_ms, start_ms)[0]

    def scan(
        self,
        *,
        now_ms: int,
        x_busy: bool = False,
        x_done: bool = False,
        x_error: bool = False,
        x_aborted: bool = False,
        source_age_ms: int = UNKNOWN_AGE_MS,
    ) -> PositionAgePollScan:
        """Consume prior Modbus FB outputs and return commands for this scan."""
        now_ms = PositionFeedbackAgeTracker._u32(now_ms)
        if not all(isinstance(value, bool) for value in (x_busy, x_done, x_error, x_aborted)):
            raise ValueError("Modbus request status inputs must be bools")

        all_outputs_clear = not (x_busy or x_done or x_error or x_aborted)
        execute = False
        abort = False
        accepted = False
        failed = False
        elapsed_ms = 0
        state_at_scan_start = self.state

        if state_at_scan_start == self.IDLE:
            if self._idle_started_at is None:
                self._idle_started_at = now_ms
            if (
                all_outputs_clear
                and self._u32_elapsed(now_ms, self._idle_started_at) >= self.poll_interval_ms
            ):
                self._request_started_at = now_ms
                self._idle_started_at = None
                self.state = self.WAIT
                execute = True

        elif state_at_scan_start == self.WAIT:
            assert self._request_started_at is not None
            elapsed_ms = self._u32_elapsed(now_ms, self._request_started_at)
            if elapsed_ms >= self.deadline_ms:
                self._read_timed_out = True
                failed = True
                abort = True
                self.state = self.ABORT
            elif x_error or x_aborted:
                failed = True
                self.state = self.RESET
            elif x_done:
                accepted = True
                self._read_timed_out = False
                self.state = self.RESET
            else:
                execute = True

        elif state_at_scan_start == self.ABORT:
            # Drop xAbort after its one-scan pulse and ignore all late outputs.
            self.state = self.RESET

        elif state_at_scan_start == self.RESET:
            # The request FB has received a falling xExecute/xAbort scan. Do
            # not restart until its busy and terminal outputs are all clear.
            if all_outputs_clear:
                self.state = self.IDLE
                self._idle_started_at = now_ms

        else:
            failed = True
            self.state = self.RESET

        age = self._age_tracker.update(
            now_ms=now_ms,
            sample_accepted=accepted,
            sample_failed=failed,
            source_age_ms=source_age_ms,
            request_elapsed_ms=elapsed_ms if accepted else 0,
        )
        return PositionAgePollScan(
            request_execute=execute,
            request_abort=abort,
            sample_accepted=accepted,
            sample_failed=failed,
            age=age,
            read_timed_out=self._read_timed_out,
            state=self.state,
        )
