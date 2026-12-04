from __future__ import annotations

from types import SimpleNamespace

import pytest
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel


@pytest.mark.parametrize(
    ("state", "reason", "reason_label", "expected_status"),
    [
        (4, 3, "lift window was too short", "before enough samples were collected"),
        (4, 4, "motion correlation failed", "estimation was aborted"),
        (5, 2, "sample gap", "could not be completed"),
    ],
)
def test_failure_diagnostics_show_exact_reason_samples_and_identity(
    qtbot, state: int, reason: int, reason_label: str, expected_status: str
):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    result = SimpleNamespace(
        state=state,
        valid=False,
        mass_g=99.75,
        reason=reason,
        reason_label=reason_label,
        sample_count=92,
        producer_boot=17,
        session_id=14,
        trial_id=8,
        tag_revision=6,
        motion_sequence=23,
        model_version=1,
    )

    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))

    status = panel.payload_estimate_label.text().lower()
    details = panel.payload_estimate_details_label.text().lower()
    assert expected_status in status
    assert reason_label in details
    assert "92" in details
    for identity_detail in (
        "boot 17",
        "session 14",
        "run 8",
        "tag 6",
        "motion 23",
        "model 1",
    ):
        assert identity_detail in details
    assert "99.75" not in status + details
    assert "99.75 g" not in status + details
    panel.shutdown()


def test_failure_diagnostics_omit_unavailable_sample_and_identity_fields(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    result = SimpleNamespace(
        state=5,
        valid=False,
        mass_g=None,
        reason_label="model output was nonfinite",
        sample_count=None,
    )

    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))

    details = panel.payload_estimate_details_label.text().lower()
    assert "model output was nonfinite" in details
    assert "samples" not in details
    assert "session" not in details
    assert "run" not in details
    panel.shutdown()


def test_failure_diagnostic_labels_follow_panel_language(qtbot):
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel._connected = True
    panel.set_language("th")
    result = SimpleNamespace(
        state=5,
        valid=False,
        mass_g=None,
        reason_label="sample gap",
        sample_count=7,
    )

    panel._render_payload_estimate(SimpleNamespace(payload_inference=result))

    details = panel.payload_estimate_details_label.text()
    assert "สาเหตุ: sample gap" in details
    assert "จำนวนตัวอย่าง: 7" in details
    panel.shutdown()
