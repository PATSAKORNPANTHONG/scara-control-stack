from PySide6.QtWidgets import QPushButton
from scara_studio.ui.legacy_telemetry_view import LegacyTelemetryView


def test_shared_opcua_telemetry_constructs_no_separate_connection_buttons(qtbot):
    view = LegacyTelemetryView(external_connection=True)
    qtbot.addWidget(view)
    assert view.connect_button is None
    assert view.disconnect_button is None
    assert view.findChildren(QPushButton) == []
    view.begin_session()
    assert "OPC UA" in view.status_label.text()
    assert "FC04" not in view.status_label.text()
    view.set_connection_state("connected · OPC UA · read-only")
    view.set_error("simulated error")
    view.set_connection_state("disconnected")
    view.set_language("th")
    assert view.findChildren(QPushButton) == []
