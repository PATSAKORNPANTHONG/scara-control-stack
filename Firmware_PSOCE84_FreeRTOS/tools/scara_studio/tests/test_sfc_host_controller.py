from scara_studio.sfc.contract import SFCChart
from scara_studio.ui import sfc_host_controller as controller_module
from scara_studio.ui.psoc_direct_panel import DirectPsocPanel
from scara_studio.ui.sfc_host_controller import SFCHostController


def _chart() -> SFCChart:
    return SFCChart.from_mapping(
        {
            "schema_version": 2,
            "program_kind": "sfc",
            "chart_id": "controllerChart",
            "name": "Controller chart",
            "revision": 1,
            "execution_owner": "studio_hosted",
            "initial_step_id": "stepA",
            "points": [],
            "tools": [],
            "steps": [
                {
                    "id": "stepA",
                    "name": "Step A",
                    "entry_actions": [],
                    "step_timeout_ms": 1000,
                }
            ],
            "transitions": [],
        }
    )


def test_run_passes_live_chart_supplier_for_pending_start_revalidation(qtbot, monkeypatch) -> None:
    panel = DirectPsocPanel()
    qtbot.addWidget(panel)
    panel.configure_backend(
        "codesys",
        client_factory=lambda: None,
        service_factory=lambda: None,
        endpoint="opc.tcp://localhost:4840",
    )
    chart = _chart()
    supplier = lambda: chart
    controller = SFCHostController(
        panel,
        supplier,
        physical_dispatch_authorized=True,
        authorized_backend="codesys",
    )
    qtbot.addWidget(controller)
    observed = {}

    def start_sfc(_chart, **kwargs):
        observed.update(kwargs)
        return True

    panel.start_sfc = start_sfc
    monkeypatch.setattr(
        controller_module.QMessageBox,
        "question",
        lambda *_args, **_kwargs: controller_module.QMessageBox.StandardButton.Yes,
    )

    controller._run()

    assert observed["draft_chart_supplier"] is supplier
