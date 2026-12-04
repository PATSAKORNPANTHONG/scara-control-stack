from types import SimpleNamespace

from scara_studio.payload_inference import PayloadInferenceResult
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sfc_workbench import SFCWorkbench


def test_workbench_mirrors_live_estimate_and_clears_on_disconnect(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    workbench = SFCWorkbench(host_panel=panel, embedded=True)
    qtbot.addWidget(workbench)
    panel._connected = True
    panel.payload_target_g.setValue(130)
    panel.payload_tolerance_g.setValue(50)
    panel.payload_range_enabled.setChecked(True)
    result = PayloadInferenceResult(
        state=3, reason=0, model_version=1, sample_count=150,
        tag_revision=6, motion_sequence=23, producer_boot=17,
        session_id=14, trial_id=8, mass_mg=99750,
        first_sequence=1, last_sequence=150, timestamp_ms=1000,
        duration_us=1, generation=2,
    )
    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))
    assert '99.750 g' in workbench.editor.payload_estimate_label.text()
    assert 'Good' in workbench.editor.payload_estimate_label.text()
    assert workbench.editor.payload_estimate_details_label.text() == panel.payload_estimate_details_label.text()
    panel._connected = False
    panel._render_payload_estimate(None)
    assert '99.750' not in workbench.editor.payload_estimate_label.text()
    assert workbench.editor.payload_estimate_details_label.text() == ''
    panel.shutdown()
