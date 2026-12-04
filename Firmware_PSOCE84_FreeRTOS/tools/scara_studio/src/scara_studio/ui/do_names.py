"""Presentation-only names for physical digital outputs."""

from __future__ import annotations

from collections.abc import Mapping


DEFAULT_DO_DISPLAY_NAMES = {
    "1": "Conveyor",
    "2": "Vacuum pump",
    "3": "Sucking solenoid",
    "4": "Release solenoid",
}


def format_do_channel(channel: int, names: Mapping[str, str]) -> str:
    name = names.get(str(channel))
    return f"DO{channel} · {name}" if name else f"DO{channel}"


def do_names_for_display(document: Mapping[str, object]) -> dict[str, str]:
    """Return default output labels with valid project aliases taking priority.

    The returned mapping is detached from the project document so callers can
    use these labels for UI only without persisting defaults into the project.
    """
    names = dict(DEFAULT_DO_DISPLAY_NAMES)
    custom = document.get("do_names", {})
    if not isinstance(custom, Mapping):
        return names

    for channel, name in custom.items():
        key = str(channel)
        if (
            key.isdecimal()
            and str(int(key)) == key
            and 1 <= int(key) <= 16
            and isinstance(name, str)
            and name.strip()
        ):
            names[key] = name.strip()
    return names
