from __future__ import annotations

import re

import pytest

from Codesys_File.opcua_control_cross_layer_checks import (
    CONTROL_BRIDGE,
    assert_plc_control_source_contract,
)


def _stop_id_fallback_span(source: str) -> tuple[int, int]:
    start = re.search(
        r"IF\s*\(\s*StopId\s*<>\s*UDINT#0\s*\)\s*AND\s*"
        r"\(\s*StopId\s*<>\s*LastStopId\s*\)\s*THEN",
        source,
        flags=re.IGNORECASE,
    )
    assert start is not None
    next_priority_stop = re.search(
        r"IF\s+PriorityStopPending\s+THEN",
        source[start.end() :],
        flags=re.IGNORECASE,
    )
    assert next_priority_stop is not None
    return start.start(), start.end() + next_priority_stop.start()


def _write_mutated_bridge(tmp_path, mutation: str):
    source = CONTROL_BRIDGE.read_text(encoding="utf-8")
    start, end = _stop_id_fallback_span(source)
    fallback = source[start:end]

    if mutation == "remove_enable_knowledge_invalidation":
        fallback, replacements = re.subn(
            r"\bEnableKnownMask\s*:=\s*WORD#0\s*;",
            "",
            fallback,
            count=1,
            flags=re.IGNORECASE,
        )
        assert replacements == 1
    else:
        optimistic_write = {
            "clear_enabled_mask": "EnabledMask := WORD#0;",
            "clear_referenced_mask": "ReferencedMask := WORD#0;",
        }[mutation]
        last_stop_id = re.search(
            r"\bLastStopId\s*:=\s*StopId\s*;",
            fallback,
            flags=re.IGNORECASE,
        )
        assert last_stop_id is not None
        fallback = (
            fallback[: last_stop_id.end()]
            + f"\n    {optimistic_write}"
            + fallback[last_stop_id.end() :]
        )

    mutated = source[:start] + fallback + source[end:]
    path = tmp_path / f"{mutation}.st"
    path.write_text(mutated, encoding="utf-8")
    return path


def test_stop_id_fallback_contract_scans_the_complete_nested_if_body() -> None:
    assert_plc_control_source_contract()


@pytest.mark.parametrize(
    "mutation",
    (
        "remove_enable_knowledge_invalidation",
        "clear_enabled_mask",
        "clear_referenced_mask",
    ),
)
def test_stop_id_fallback_mutations_remain_rejected_inside_nested_if(
    tmp_path, mutation: str
) -> None:
    bridge_path = _write_mutated_bridge(tmp_path, mutation)

    with pytest.raises(
        ValueError,
        match="StopId fallback may invalidate enable knowledge but cannot claim disable or lost reference",
    ):
        assert_plc_control_source_contract(bridge_path=bridge_path)
