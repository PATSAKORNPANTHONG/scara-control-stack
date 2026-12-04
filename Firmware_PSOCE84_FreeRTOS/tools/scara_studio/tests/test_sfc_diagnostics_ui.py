from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QScrollArea
from shiboken6 import isValid

from scara_studio.sfc.events import RuntimeEventKind, RuntimeState
from scara_studio.sfc.hosted_adapter import HostedSfcState, HostedSfcStatus
from scara_studio.sfc.inputs import ObservationStatus
from scara_studio.sfc.predicates import PredicateExplanation, PredicateState
from scara_studio.ui.industrial_theme import build_stylesheet, configure_light_palette
from scara_studio.ui.sfc_workbench import SFCWorkbench


class _Panel(QObject):
    sfc_status_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.sfc_active = False
        self.requests = []

    def start_sfc(self, *args, **kwargs):
        self.requests.append(("start", args, kwargs))
        return False

    def stop_sfc(self, reason):
        self.requests.append(("stop", reason))
        return False


@pytest.fixture
def workbench(qtbot):
    panel = _Panel()
    widget = SFCWorkbench(host_panel=panel)
    qtbot.addWidget(widget)
    yield widget, panel
    panel.sfc_active = False
    if isValid(widget):
        widget._dirty = False
        if isValid(widget.editor) and isValid(widget.editor.inspector):
            widget.editor.inspector._set_dirty(False)


@pytest.fixture
def themed_workbench(qtbot):
    app = QApplication.instance()
    assert app is not None
    previous_font = app.font()
    previous_palette = app.palette()
    font_path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf"
    if not font_path.is_file():
        pytest.skip("Segoe UI font is unavailable for the layout geometry check")
    font_id = QFontDatabase.addApplicationFont(str(font_path))
    if font_id < 0:
        pytest.skip("Segoe UI font could not be registered for the layout geometry check")
    if "Segoe UI" not in QFontDatabase.applicationFontFamilies(font_id):
        QFontDatabase.removeApplicationFont(font_id)
        pytest.skip("Segoe UI font family did not resolve for the layout geometry check")

    widget = None
    panel = None
    try:
        app.setFont(QFont("Segoe UI", 10))
        configure_light_palette(app)
        panel = _Panel()
        widget = SFCWorkbench(host_panel=panel)
        widget.setStyleSheet(build_stylesheet("Segoe UI"))
        qtbot.addWidget(widget)
        yield widget, panel
    finally:
        if panel is not None:
            panel.sfc_active = False
        if widget is not None and isValid(widget):
            widget._dirty = False
            if isValid(widget.editor) and isValid(widget.editor.inspector):
                widget.editor.inspector._set_dirty(False)
            widget.close()
            if isValid(widget):
                QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
        app.setFont(previous_font)
        app.setPalette(previous_palette)
        QFontDatabase.removeApplicationFont(font_id)


def _nested_predicate() -> PredicateExplanation:
    return PredicateExplanation(
        kind="and",
        state=PredicateState.PENDING,
        message="AND predicate pending",
        # Composite predicates have no single actual or expected value.
        actual=None,
        expected=None,
        children=(
            PredicateExplanation(
                kind="level",
                state=PredicateState.FALSE,
                message="DI level does not match",
                actual=False,
                expected=True,
                channel=2,
                elapsed_ms=0,
                required_ms=50,
            ),
            PredicateExplanation(
                kind="or",
                state=PredicateState.PENDING,
                message="OR predicate pending",
                actual=None,
                expected=None,
                children=(
                    PredicateExplanation(
                        kind="timer",
                        state=PredicateState.PENDING,
                        message="Waiting for monotonic timer",
                        actual=25,
                        expected=50,
                        elapsed_ms=25,
                        required_ms=50,
                    ),
                    PredicateExplanation(
                        kind="falling",
                        state=PredicateState.PENDING,
                        message="Waiting for a falling edge",
                        actual=False,
                        expected=True,
                        channel=3,
                        elapsed_ms=0,
                        required_ms=50,
                    ),
                ),
            ),
        ),
    )


def _runtime_snapshot(
    *,
    evaluated_at_ms=75,
    input_age_ms=7,
    input_valid=True,
    input_sample_sequence=42,
    step_deadline_ms=100,
    limiting_deadline_ms=70,
    transition_deadline_ms=125,
    transitions=None,
):
    if transitions is None:
        transitions = (
            SimpleNamespace(
                transition_id="vacuumConfirmed",
                priority=0,
                state=PredicateState.PENDING,
                deadline_ms=transition_deadline_ms,
                predicate=_nested_predicate(),
            ),
        )
    return SimpleNamespace(
        state=RuntimeState.WAITING_TRANSITION,
        run_id="run-1",
        session_id="session-1",
        boot_epoch="boot-1",
        active_step_id="grip",
        step_visit_id=3,
        active_action_id=None,
        active_action_ticket=None,
        action_phase=None,
        actions_done=True,
        eligible_transition_ids=("vacuumConfirmed",),
        transitions=transitions,
        step_deadline_ms=step_deadline_ms,
        limiting_deadline_ms=limiting_deadline_ms,
        input_status=ObservationStatus.NEW,
        input_reason=None,
        reason=None,
        events=(),
        evaluated_at_ms=evaluated_at_ms,
        input_age_ms=input_age_ms,
        input_valid=input_valid,
        input_sample_sequence=input_sample_sequence,
    )


def _render_both_views(workbench, runtime):
    widget, _panel = workbench
    widget._render(SimpleNamespace(
        runtime=runtime,
        digital_outputs=(False, False, True, False),
        analog_outputs=(0, 0, 0, 0),
    ))
    widget.host_controller._on_status(
        HostedSfcStatus(HostedSfcState.RUNNING, runtime, None, "Hosted SFC running")
    )
    return (
        widget.status.text(),
        widget.editor.inspector.runtime.text(),
        widget.host_controller.status.text(),
    )


def _line_with(text: str, label: str, value: str) -> str:
    for line in text.splitlines():
        if label.lower() in line.lower() and value.lower() in line.lower():
            return line
    pytest.fail(f"No line contains {label!r} and {value!r}: {text!r}")


def _scroll_area_ancestor(widget):
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            return parent
        parent = parent.parentWidget()
    return None


def test_simulation_and_host_views_render_freshness_deadlines_and_nested_predicates(workbench):
    runtime = _runtime_snapshot()

    simulation_status, inspector_status, host_status = _render_both_views(workbench, runtime)

    for text in (simulation_status, inspector_status, host_status):
        _line_with(text, "age", "7 ms")
        _line_with(text, "quality", "valid")
        _line_with(text, "sequence", "42")
        _line_with(text, "step", "25 ms")
        _line_with(text, "limiting", "0 ms")
        _line_with(text, "vacuumConfirmed", "50 ms")
        assert "actual=False" in text and "expected=True" in text
        assert "actual=25" in text and "expected=50" in text
        assert "actual=None" not in text and "expected=None" not in text

    for text in (inspector_status, host_status):
        predicate_lines = [line for line in text.splitlines() if "actual=" in line]
        assert len(predicate_lines) >= 3
        assert any(line.startswith("  ") for line in predicate_lines)
        assert any(line.startswith("    ") for line in predicate_lines)


@pytest.mark.parametrize(
    ("input_valid", "expected_quality"),
    [(False, "unavailable"), (None, "unknown")],
)
def test_missing_snapshot_evidence_and_evaluation_time_render_unavailable_not_zero(
    workbench, input_valid, expected_quality
):
    runtime = _runtime_snapshot(
        evaluated_at_ms=None,
        input_age_ms=None,
        input_valid=input_valid,
        input_sample_sequence=None,
        # Absolute deadlines are present, but no monotonic evaluation instant
        # exists from which the UI can calculate a remaining duration.
        step_deadline_ms=100,
        limiting_deadline_ms=70,
        transition_deadline_ms=125,
        transitions=(SimpleNamespace(
            transition_id="vacuumConfirmed",
            priority=0,
            state=PredicateState.PENDING,
            deadline_ms=125,
            predicate=PredicateExplanation(
                kind="level",
                state=PredicateState.PENDING,
                message="Awaiting a fresh DI sample",
                actual=None,
                expected=True,
                channel=2,
            ),
        ),),
    )

    simulation_status, inspector_status, host_status = _render_both_views(workbench, runtime)

    for text in (simulation_status, inspector_status, host_status):
        _line_with(text, "age", "unavailable")
        _line_with(text, "quality", expected_quality)
        _line_with(text, "sequence", "unavailable")
        _line_with(text, "step", "unavailable")
        _line_with(text, "limiting", "unavailable")
        _line_with(text, "vacuumConfirmed", "unavailable")
        assert "0 ms" not in text


def test_diagnostics_stay_scrollable_without_squeezing_chart_or_inspector(themed_workbench, qtbot):
    widget, _panel = themed_workbench
    transitions = tuple(
        SimpleNamespace(
            transition_id=f"diagnostic-{index:02d}",
            priority=index,
            state=PredicateState.PENDING,
            deadline_ms=125,
            predicate=_nested_predicate(),
        )
        for index in range(18)
    )
    runtime = _runtime_snapshot(transitions=transitions)
    widget._render(SimpleNamespace(
        runtime=runtime,
        digital_outputs=(False, False, True, False),
        analog_outputs=(0, 0, 0, 0),
    ))
    widget.host_controller._on_status(
        HostedSfcStatus(HostedSfcState.RUNNING, runtime, None, "Hosted SFC running")
    )
    widget.resize(1280, 900)
    widget.show()
    qtbot.wait(20)

    assert widget.minimumSizeHint().height() <= 900
    assert widget.height() <= 900
    assert widget.editor.chart_scroll.viewport().width() >= 300
    inspector = widget.editor.inspector
    assert inspector.form_scroll.viewport().height() > 0
    assert inspector.step_name.isVisible()

    for label in (widget.status, inspector.runtime, widget.host_controller.status):
        scroll_area = _scroll_area_ancestor(label)
        assert scroll_area is not None
        scrollbar = scroll_area.verticalScrollBar()
        assert scrollbar.maximum() > 0
        scrollbar.setValue(scrollbar.maximum())
        assert scrollbar.value() == scrollbar.maximum()
        assert "diagnostic-17" in label.text()
