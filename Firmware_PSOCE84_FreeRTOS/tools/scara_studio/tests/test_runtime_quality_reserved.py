from __future__ import annotations

from dataclasses import replace

import pytest
from scara_studio.protocol import (
    DI_QUALITY_VALID,
    RUNTIME_FLAG_DI_FRESH,
    RuntimeSnapshot,
)


def _runtime_words(*, flags: int = 0, quality: int = 0) -> list[int]:
    words = [0] * 64
    words[0:2] = [0x5254, 1]
    words[2:4] = [0, 2]
    words[52] = flags
    words[58] = quality
    words[62:64] = [0, 2]
    return words


@pytest.mark.parametrize(
    ("index", "value", "message"),
    [
        (52, 0x0040, "unknown flag bits"),
        (58, 0x0010, "unknown DI quality bits"),
        (60, 1, "reserved words must be zero"),
        (61, 1, "reserved words must be zero"),
    ],
)
def test_runtime_snapshot_rejects_unknown_quality_flags_and_reserved_words(
    index: int, value: int, message: str
):
    words = _runtime_words()
    words[index] = value

    with pytest.raises(ValueError, match=message):
        RuntimeSnapshot.from_words(words)


def test_runtime_snapshot_accepts_all_documented_flag_and_quality_bits():
    snapshot = RuntimeSnapshot.from_words(_runtime_words(flags=0x003F, quality=0x000F))

    assert snapshot.flags == 0x003F
    assert snapshot.di_quality == 0x000F
    assert snapshot.di_state == "STALE"
    assert not snapshot.di_fresh


def test_direct_runtime_snapshot_with_unknown_di_quality_is_never_fresh():
    valid = RuntimeSnapshot.from_words(
        _runtime_words(flags=RUNTIME_FLAG_DI_FRESH, quality=DI_QUALITY_VALID)
    )
    constructed = replace(valid, di_quality=0x0011)

    assert not constructed.di_fresh
    assert constructed.di_state == "INVALID"

