"""Read-only presentation cache for the sixteen physical digital inputs."""

import math
from dataclasses import dataclass

_LABELS = {
    "en": {
        "fresh": "Fresh",
        "stale": "Stale",
        "unavailable": "Unavailable",
        "unknown_sample": "no confirmed input sample is available",
        "last_sample": "last confirmed value {value}; source age {age}",
    },
    "th": {
        "fresh": "ข้อมูลสด",
        "stale": "ข้อมูลเก่า",
        "unavailable": "ไม่มีข้อมูล",
        "unknown_sample": "ยังไม่มีข้อมูลอินพุตที่ยืนยันแล้ว",
        "last_sample": "ค่าที่อ่านได้ล่าสุด {value}; อายุข้อมูล {age}",
    },
}


@dataclass(frozen=True)
class DIStatusRow:
    channel: int
    value_text: str
    freshness_text: str
    age_text: str
    tooltip: str
    state: str


class DIStatusPresenter:
    """Retain only confirmed DI bits and age them between fresh samples."""

    def __init__(self) -> None:
        self._mask: int | None = None
        self._measurement_time: float | None = None
        self._source_age_ms: int | None = None

    def update(
        self,
        mask: int | None,
        fresh: bool,
        source_age_ms: int | None,
        now: float,
        connected: bool,
        language: str,
    ) -> tuple[DIStatusRow, ...]:
        if mask is not None and (type(mask) is not int or not 0 <= mask <= 0xFFFF):
            raise ValueError("DI mask must be a 16-bit unsigned integer or None")
        if type(now) not in (int, float):
            raise ValueError("clock time must be finite")
        try:
            if not math.isfinite(float(now)):
                raise ValueError("clock time must be finite")
        except OverflowError as exc:
            raise ValueError("clock time must be finite") from exc
        if type(fresh) is not bool or type(connected) is not bool:
            raise TypeError("fresh and connected must be bool values")

        age_valid = type(source_age_ms) is int and source_age_ms >= 0
        if age_valid:
            try:
                age_valid = math.isfinite(float(source_age_ms))
            except OverflowError:
                age_valid = False
        accepted = connected and fresh and mask is not None and age_valid
        now_seconds = float(now)
        if accepted:
            self._mask = mask
            self._source_age_ms = source_age_ms
            self._measurement_time = now_seconds - source_age_ms / 1000.0

        labels = (
            _LABELS["th"]
            if isinstance(language, str) and language.lower().startswith("th")
            else _LABELS["en"]
        )
        if self._mask is None or self._measurement_time is None:
            state = "unavailable"
            age_text = "—"
            values = (None,) * 16
        else:
            state = "fresh" if accepted else "stale"
            age_ms = self._source_age_ms if accepted else max(
                0, round((now_seconds - self._measurement_time) * 1000)
            )
            age_text = f"{age_ms} ms"
            values = tuple(bool(self._mask & (1 << bit)) for bit in range(16))

        rows = []
        for channel, is_on in enumerate(values, start=1):
            value_text = "—" if is_on is None else ("ON" if is_on else "OFF")
            freshness_text = labels[state]
            detail = (
                labels["unknown_sample"]
                if is_on is None
                else labels["last_sample"].format(value=value_text, age=age_text)
            )
            rows.append(
                DIStatusRow(
                    channel=channel,
                    value_text=value_text,
                    freshness_text=freshness_text,
                    age_text=age_text,
                    tooltip=f"DI{channel}: {freshness_text}; {detail}.",
                    state=state,
                )
            )
        return tuple(rows)
