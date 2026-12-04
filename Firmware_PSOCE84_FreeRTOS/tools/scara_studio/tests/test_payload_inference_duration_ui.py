from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from scara_studio.payload_inference import PayloadInferenceResult
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sfc_editor import SFCEditor


def _valid_result(*, duration_us: int = 750_000) -> PayloadInferenceResult:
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
        duration_us=duration_us,
        generation=2,
    )


def _panel(qtbot) -> DirectPsocPanel:
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel._backend_mode = "direct_psoc"
    return panel


def test_diagnostics_and_sfc_mirror_show_inference_runtime_in_ms(qtbot):
    panel = _panel(qtbot)
    editor = SFCEditor()
    qtbot.addWidget(editor)
    panel.payload_estimate_display_changed.connect(editor.set_payload_estimate_text)

    panel._render_payload_estimate(
        SimpleNamespace(payload_inference=_valid_result(duration_us=876_543))
    )

    details = panel.payload_estimate_details_label.text()
    assert "Inference runtime: 876.543 ms" in details
    assert editor.payload_estimate_details_label.text() == details
    assert "99.750 g" in panel.payload_estimate_label.text()
    panel.shutdown()


def test_zero_inference_duration_is_reported_as_unavailable(qtbot):
    panel = _panel(qtbot)

    panel._render_payload_estimate(
        SimpleNamespace(payload_inference=_valid_result(duration_us=0))
    )

    details = panel.payload_estimate_details_label.text()
    assert "Inference runtime: unavailable" in details
    assert "0.000 ms" not in details
    panel.shutdown()


def test_inference_runtime_is_cleared_when_the_current_result_disappears(qtbot):
    panel = _panel(qtbot)
    panel._render_payload_estimate(
        SimpleNamespace(payload_inference=_valid_result(duration_us=876_543))
    )
    assert "876.543 ms" in panel.payload_estimate_details_label.text()

    panel._render_payload_estimate(SimpleNamespace(payload_inference=None))

    assert "876.543" not in panel.payload_estimate_details_label.text()
    assert panel.payload_estimate_details_label.text() == ""
    panel.shutdown()


def test_superseded_result_does_not_keep_its_inference_runtime(qtbot):
    panel = _panel(qtbot)
    result = _valid_result(duration_us=876_543)
    snapshot = SimpleNamespace(payload_inference=result)
    panel._render_payload_estimate(snapshot)
    panel._payload_estimate_superseded_identity = panel._payload_estimate_identity(result)

    panel._render_payload_estimate(snapshot)

    assert "unavailable" in panel.payload_estimate_label.text().lower()
    assert "876.543" not in panel.payload_estimate_details_label.text()
    assert panel.payload_estimate_details_label.text() == ""
    panel.shutdown()


def test_nonvalid_inference_result_does_not_show_its_runtime(qtbot):
    panel = _panel(qtbot)
    result = replace(_valid_result(duration_us=876_543), state=5, reason=2)

    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))

    assert "could not be completed" in panel.payload_estimate_label.text().lower()
    assert "876.543" not in panel.payload_estimate_details_label.text()
    panel.shutdown()


def test_inference_runtime_label_is_localized_in_thai(qtbot):
    panel = _panel(qtbot)
    panel.set_language("th")

    panel._render_payload_estimate(
        SimpleNamespace(payload_inference=_valid_result(duration_us=750_000))
    )

    assert "ระยะเวลาประมวลผลโมเดล: 750.000 ms" in panel.payload_estimate_details_label.text()
    panel.shutdown()
