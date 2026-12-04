"""Pure formatting for runtime freshness, deadlines, and predicate evidence."""

from __future__ import annotations


def _read(value, name, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _has(value, name):
    if isinstance(value, dict):
        return name in value
    return hasattr(value, name)


def _display(value, unavailable="unavailable"):
    return unavailable if value is None else str(value)


def _remaining_ms(deadline_ms, evaluated_at_ms):
    if deadline_ms is None or evaluated_at_ms is None:
        return "unavailable"
    return f"{max(0, deadline_ms - evaluated_at_ms)} ms"


def _enum_value(value):
    return getattr(value, "value", value)


def _predicate_lines(predicate, indent="  "):
    kind = _read(predicate, "kind", "condition").replace("_", " ")
    channel = _read(predicate, "channel")
    label = f"DI{channel} {kind}" if channel is not None else kind
    state = _enum_value(_read(predicate, "state", "unknown"))
    message = _read(predicate, "message", "")
    parts = [f"{indent}{label}: {state}"]
    if message:
        parts.append(str(message))

    actual = _read(predicate, "actual")
    expected = _read(predicate, "expected")
    if actual is not None:
        parts.append(f"actual={actual}")
    if expected is not None:
        parts.append(f"expected={expected}")

    elapsed_ms = _read(predicate, "elapsed_ms")
    required_ms = _read(predicate, "required_ms")
    if elapsed_ms is not None:
        parts.append(f"elapsed={elapsed_ms} ms")
    if required_ms is not None:
        parts.append(f"required={required_ms} ms")
    lines = [" · ".join(parts)]

    for child in (_read(predicate, "children", ()) or ()):
        lines.extend(_predicate_lines(child, indent + "  "))
    return lines


def runtime_diagnostic_lines(snapshot) -> tuple[str, ...]:
    """Format available snapshot evidence without consulting a clock or state."""
    if snapshot is None:
        return ()

    lines = []
    if any(_has(snapshot, name) for name in ("input_age_ms", "input_valid", "input_sample_sequence")):
        input_status = _enum_value(_read(snapshot, "input_status"))
        age = _read(snapshot, "input_age_ms")
        quality_value = _read(snapshot, "input_valid")
        if quality_value is True:
            quality = "valid"
        elif quality_value is False:
            quality = "unavailable"
        else:
            quality = "unknown"
        sequence = _read(snapshot, "input_sample_sequence")
        age_text = "unavailable" if age is None else f"{age} ms"
        lines.append(
            f"DI status: {_display(input_status)} · age: {age_text} · "
            f"quality: {quality} · sample sequence: {_display(sequence)}"
        )

    if any(_has(snapshot, name) for name in ("evaluated_at_ms", "step_deadline_ms", "limiting_deadline_ms")):
        evaluated_at_ms = _read(snapshot, "evaluated_at_ms")
        lines.append(
            "Step remaining: "
            f"{_remaining_ms(_read(snapshot, 'step_deadline_ms'), evaluated_at_ms)} · "
            "limiting remaining: "
            f"{_remaining_ms(_read(snapshot, 'limiting_deadline_ms'), evaluated_at_ms)}"
        )

    evaluated_at_ms = _read(snapshot, "evaluated_at_ms")
    for transition in (_read(snapshot, "transitions", ()) or ()):
        transition_id = _read(transition, "transition_id", "unknown")
        state = _enum_value(_read(transition, "state", "unknown"))
        remaining = _remaining_ms(_read(transition, "deadline_ms"), evaluated_at_ms)
        lines.append(f"Transition {transition_id}: {state} · remaining: {remaining}")
        predicate = _read(transition, "predicate")
        if predicate is not None:
            lines.extend(_predicate_lines(predicate))

    return tuple(lines)
