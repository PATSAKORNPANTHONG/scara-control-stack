"""Transport recovery must remain distinct from resolving a lost SFC run."""
from types import SimpleNamespace

from scara_studio.app import MainWindow
from scara_studio.sfc.hosted_adapter import HostedSfcState


def test_topbar_reconnect_preserves_existing_backend_and_unresolved_run(qtbot, tmp_path, monkeypatch):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    host = SimpleNamespace(active=True, state=HostedSfcState.UNRESOLVED)
    panel._hosted_sfc = host
    panel._update_safety_buttons()
    window._refresh_program_controls()
    assert window.program_connect_button.isEnabled()
    assert not window.program_arm_button.isEnabled()
    assert not window.program_reset_fault_button.isEnabled()

    calls = []
    monkeypatch.setattr(panel, "connect_direct", lambda: calls.append("transport reconnect"))
    monkeypatch.setattr(panel, "configure_backend", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("recovery must not replace backend factories")))
    window.program_connect_button.click()
    assert calls == ["transport reconnect"]
    assert panel._hosted_sfc is host
    assert host.state is HostedSfcState.UNRESOLVED
    panel._hosted_sfc = None
    window.close()


def test_active_nonterminal_sfc_does_not_enable_recovery_connect(qtbot, tmp_path):
    window = MainWindow(settings_path=tmp_path / "preferences.json")
    qtbot.addWidget(window)
    panel = window.direct_psoc_panel
    panel._hosted_sfc = SimpleNamespace(active=True, state=HostedSfcState.RUNNING)
    window._refresh_program_controls()
    assert not window.program_connect_button.isEnabled()
    panel._hosted_sfc = None
    window.close()
