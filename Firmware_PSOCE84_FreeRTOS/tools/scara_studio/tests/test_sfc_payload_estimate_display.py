from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from scara_studio.payload_inference import PayloadInferenceResult
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sfc_editor import SFCEditor


def _valid_result() -> PayloadInferenceResult:
    return PayloadInferenceResult(
        state=3,
        reason=0,
        model_version=1,
        sample_count=150,
        tag_revision=6,
        motion_sequence=23,
        producer_boot=17,
        session_id=14,
        trial_id=8,
        mass_mg=99_750,
        first_sequence=1,
        last_sequence=150,
        timestamp_ms=1_000,
        duration_us=750_000,
        generation=2,
    )


def _render_diagnostics(qtbot, result, *, connected=True, backend="direct_psoc"):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = connected
    panel._backend_mode = backend
    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))
    return panel


def test_sfc_payload_display_starts_with_explicit_codesys_unavailable_state(qtbot):
    editor = SFCEditor()
    qtbot.addWidget(editor)

    assert "CODESYS" in editor.payload_estimate_label.text()
    assert editor.payload_estimate_details_label.text() == ""


def test_codesys_estimate_displays_compensated_and_raw_weight(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._backend_mode = "codesys"
    result = replace(_valid_result(), mass_mg=200_000)
    snapshot = SimpleNamespace(
        payload_inference=result, payload_inference_supported=True, payload_offset_mg=-60_000
    )
    decisions = []
    panel.payload_decision_changed.connect(lambda decision, _: decisions.append(decision))
    panel._render_payload_estimate(snapshot)

    assert "Estimated weight: 140.000 g" in panel.payload_estimate_label.text()
    assert "Raw: 200.000 g" in panel.payload_estimate_label.text()
    assert "-60.000 g" in panel.payload_estimate_label.text()
    assert decisions[-1]["mass_g"] == 140.0
    assert decisions[-1]["raw_mass_g"] == 200.0
    assert decisions[-1]["offset_g"] == -60.0
    assert decisions[-1]["status_code"] == 2
    assert "Good" in panel.payload_estimate_label.text()

    panel._render_payload_estimate(SimpleNamespace(
        payload_inference=None, payload_inference_supported=True, payload_offset_mg=-60_000
    ))
    assert "Last completed estimate: 140.000 g" in panel.payload_estimate_label.text()
    assert decisions[-1] == {}
    panel.shutdown()


def test_direct_debug_offset_updates_classification_and_next_telemetry_decision(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._last_snapshot = SimpleNamespace(payload_inference=replace(_valid_result(), mass_mg=200_000))
    decisions = []
    panel.payload_decision_changed.connect(lambda decision, _: decisions.append(decision))
    panel._render_payload_estimate(panel._last_snapshot)

    assert "Estimated weight: 200.000 g" in panel.payload_estimate_label.text()
    assert panel.direct_payload_offset_g.value() == -60.0
    panel.direct_payload_offset_enabled.setChecked(True)
    assert "Estimated weight: 140.000 g" in panel.payload_estimate_label.text()
    assert "Raw: 200.000 g" in panel.payload_estimate_label.text()
    assert len(decisions) == 1
    assert decisions[0]["mass_g"] == 200.0
    assert panel._payload_estimate_is_good(panel._last_snapshot.payload_inference)
    panel._render_payload_estimate(panel._last_snapshot)
    assert decisions[-1]["mass_g"] == 140.0
    assert decisions[-1]["raw_mass_g"] == 200.0
    assert decisions[-1]["offset_g"] == -60.0
    assert decisions[-1]["status_code"] == 2

    panel.direct_payload_offset_g.setValue(12.125)
    assert "Estimated weight: 212.125 g" in panel.payload_estimate_label.text()
    assert len(decisions) == 2
    panel.direct_payload_offset_enabled.setChecked(False)
    assert "Estimated weight: 200.000 g" in panel.payload_estimate_label.text()
    panel.direct_payload_offset_enabled.setChecked(True)
    panel._backend_mode = "codesys"
    panel._last_snapshot = SimpleNamespace(
        payload_inference=replace(_valid_result(), mass_mg=200_000),
        payload_inference_supported=True, payload_offset_mg=-60_000,
    )
    panel._render_payload_estimate(panel._last_snapshot)
    assert "Estimated weight: 140.000 g" in panel.payload_estimate_label.text()
    assert panel.direct_payload_offset_enabled.isHidden()
    panel.shutdown()


def test_required_plc_offset_loss_does_not_classify_raw_weight(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._backend_mode = "codesys"
    result = _valid_result()
    panel._last_snapshot = SimpleNamespace(
        payload_inference=result, payload_inference_supported=True,
        payload_offset_expected=True, payload_offset_mg=None,
    )
    decisions = []
    panel.payload_decision_changed.connect(lambda decision, _: decisions.append(decision))
    panel._render_payload_estimate(panel._last_snapshot)

    assert not panel._payload_estimate_is_good(result)
    assert decisions[-1]["status_code"] == 0
    assert decisions[-1]["mass_g"] is None
    assert decisions[-1]["offset_g"] is None
    assert decisions[-1]["raw_mass_g"] == 99.75
    panel.shutdown()


def test_codesys_offset_requires_apply_and_uses_signed_milligrams(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._backend_mode = "codesys"
    actions = []

    def queue_action(kind, offset, *, token):
        actions.append((kind, offset, token))
        return True

    panel._worker = SimpleNamespace(queue_action=queue_action)
    try:
        panel._last_snapshot = SimpleNamespace(payload_offset_mg=-60_000)
        panel._render_payload_offset(panel._last_snapshot)
        assert panel.payload_offset_g.value() == -60
        panel.payload_offset_g.setValue(-32.125)
        assert actions == []
        panel.payload_offset_apply.click()
        assert actions == [("write_payload_offset", -32_125, "payload-offset")]
        assert not panel.payload_offset_apply.isEnabled()
        panel._on_action_finished("payload-offset", True, "")
        assert "confirmed" in panel.payload_offset_message.text()
        panel._last_snapshot = SimpleNamespace(payload_offset_mg=-32_125)
        panel._render_payload_offset(panel._last_snapshot)
        assert "-32.125 g" in panel.payload_offset_status.text()
        panel._armed = True
        panel._render_payload_offset(panel._last_snapshot)
        assert not panel.payload_offset_apply.isEnabled()
    finally:
        panel._worker = None
        panel.shutdown()


def test_sfc_mirrors_the_current_valid_diagnostics_estimate(qtbot):
    result = _valid_result()
    panel = _render_diagnostics(qtbot, result)
    editor = SFCEditor()
    qtbot.addWidget(editor)

    editor.set_payload_estimate_text(
        panel.payload_estimate_label.text(),
        panel.payload_estimate_details_label.text(),
    )

    assert editor.payload_estimate_label.text() == panel.payload_estimate_label.text()
    assert editor.payload_estimate_details_label.text() == panel.payload_estimate_details_label.text()
    assert "99.750 g" in editor.payload_estimate_label.text()
    assert "run 8" in editor.payload_estimate_details_label.text().lower()
    panel.shutdown()


def test_sfc_mirrors_last_completed_mass_alongside_unavailable_state(qtbot):
    result = _valid_result()
    panel = _render_diagnostics(qtbot, result)
    panel._payload_estimate_superseded_identity = panel._payload_estimate_identity(result)
    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))
    editor = SFCEditor()
    qtbot.addWidget(editor)

    editor.set_payload_estimate_text(
        panel.payload_estimate_label.text(),
        panel.payload_estimate_details_label.text(),
    )

    assert "unavailable" in editor.payload_estimate_label.text().lower()
    assert "Last completed estimate: 99.750 g" in editor.payload_estimate_label.text()
    assert editor.payload_estimate_details_label.text() == ""
    panel.shutdown()


def test_sfc_mirrors_diagnostics_error_reason_without_exposing_mass(qtbot):
    error = PayloadInferenceResult(
        state=5,
        reason=2,
        model_version=1,
        sample_count=92,
        tag_revision=6,
        motion_sequence=23,
        producer_boot=17,
        session_id=14,
        trial_id=8,
        mass_mg=99_750,
        first_sequence=1,
        last_sequence=92,
        timestamp_ms=1_000,
        duration_us=460_000,
        generation=4,
    )
    panel = _render_diagnostics(qtbot, error)
    editor = SFCEditor()
    qtbot.addWidget(editor)

    editor.set_payload_estimate_text(
        panel.payload_estimate_label.text(),
        panel.payload_estimate_details_label.text(),
    )

    assert "could not be completed" in editor.payload_estimate_label.text().lower()
    assert "sample gap" in editor.payload_estimate_details_label.text().lower()
    assert "99.750" not in editor.payload_estimate_label.text()
    assert "99.750" not in editor.payload_estimate_details_label.text()
    panel.shutdown()


def test_sfc_mirrors_codesys_unavailable_state(qtbot):
    panel = _render_diagnostics(qtbot, _valid_result(), backend="codesys")
    editor = SFCEditor()
    qtbot.addWidget(editor)

    editor.set_payload_estimate_text(
        panel.payload_estimate_label.text(),
        panel.payload_estimate_details_label.text(),
    )

    assert "unavailable" in editor.payload_estimate_label.text().lower()
    assert "codesys" in editor.payload_estimate_label.text().lower()
    assert "99.750" not in editor.payload_estimate_label.text()
    panel.shutdown()
