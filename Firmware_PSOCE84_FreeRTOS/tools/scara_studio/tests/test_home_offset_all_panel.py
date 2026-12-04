from __future__ import annotations

from PySide6.QtWidgets import QMessageBox

from test_psoc_direct_panel import _axis_ready_snapshot, _offline_panel


def _config(axis: int, sequence: int, session: int = 7, *, valid: int = 0b111,
            no_limit: int = 0):
    return ((0, valid, 0b111, no_limit), axis, sequence, session)


def _cache_with(state):
    cache = [None, None, None]
    cache[state[1]] = state
    return tuple(cache)


def _complete_config_read(panel, worker, axis: int, sequence: int):
    token = worker.actions[-1][2]
    assert worker.actions[-1][1][:2] == ("read_home_config", axis)
    panel._on_drive_state(True, True, "reading_home_config")
    panel._on_action_finished(
        token, True,
        f"Home Config command accepted; waiting for matching DONE (sequence {sequence})",
    )
    panel._on_home_config_state(_config(axis, sequence))
    panel._on_drive_state(True, False, "done")
    cache = list(panel._home_config_cache_state)
    cache[axis] = _config(axis, sequence)
    panel._on_home_config_cache_state(tuple(cache))


def _confirm_all_axes_held(panel, worker):
    panel._on_drive_state(
        True, False, "done", service_session=worker._client_session,
    )
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)


def _complete_home_all_auto_hold(panel, worker):
    hold_action = worker.actions[-1]
    assert hold_action[:2] == ("teach_drive_state", (True, 0x0007))
    assert hold_action[2].startswith("home-auto-hold:")
    assert panel._home_offset_flow["stage"] == "waiting_hold"

    panel._on_action_finished(
        hold_action[2], True, "Enable command accepted; awaiting correlated DONE",
    )
    assert panel._home_offset_flow["hold_ack"]
    assert worker.actions[-1] == hold_action
    panel._on_drive_state(
        True, True, "executing", service_session=worker._client_session,
    )
    assert worker.actions[-1] == hold_action
    panel._on_drive_state(
        True, False, "done", service_session=worker._client_session,
    )
    panel._on_drive_enable_state(0b111, 0b111)
    panel._on_teach_hold_required_changed(False)
    panel._check_home_auto_hold_safety()


def _set_all_targets(panel):
    targets = (-54_000, 186_658, 650_011)
    for axis, target in enumerate(targets):
        panel.axis_combo.setCurrentIndex(axis)
        panel.home_target_spin.setValue(target)
    return targets


def test_home_offset_all_reads_missing_configs_then_confirms_and_dispatches_once(
    qtbot, monkeypatch,
):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    targets = _set_all_targets(panel)
    # Starting from J3 must not narrow the group to J3; the first needed
    # config read remains J1 and the final action still carries mask 7 targets.
    panel.home_speed_spin.setValue(73)
    panel.acceleration_spin.setValue(14)
    panel._on_drive_state(
        True, False, "idle", service_session=worker._client_session,
    )
    panel._on_home_config_cache_state((None, None, None))

    prompts = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, title, body, *_args: prompts.append((title, body))
        or QMessageBox.StandardButton.Yes,
    )

    assert panel.home_offset_all_button.isEnabled()
    panel.home_offset_all_button.click()
    assert worker.actions[0][:2] == ("teach_drive_state", (True, 0x0007))
    _complete_home_all_auto_hold(panel, worker)
    assert [action[0] for action in worker.actions] == ["teach_drive_state", "submit"]
    assert worker.actions[-1][1][:2] == ("read_home_config", 0)

    _complete_config_read(panel, worker, 0, 101)
    assert [action[1][1] for action in worker.actions if action[1][0] == "read_home_config"] == [0, 1]
    assert prompts == []

    _complete_config_read(panel, worker, 1, 102)
    assert [action[1][1] for action in worker.actions if action[1][0] == "read_home_config"] == [0, 1, 2]
    assert prompts == []

    _complete_config_read(panel, worker, 2, 103)

    assert len(prompts) == 1
    title, body = prompts[0]
    assert "ALL" in title
    assert all(str(target) in body for target in targets)
    assert "73 RPM" in body
    group_actions = [action for action in worker.actions if action[0] == "home_offset_all"]
    assert len(group_actions) == 1
    kind, args, _token = group_actions[0]
    assert kind == "home_offset_all"
    assert args == (targets, 73, 14, 60_000)
    assert panel._home_offset_flow is None
    assert panel.shutdown()


def test_home_offset_all_reuses_only_fresh_current_session_cache(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    targets = _set_all_targets(panel)
    panel.axis_combo.setCurrentIndex(0)
    panel.home_speed_spin.setValue(47)
    _confirm_all_axes_held(panel, worker)
    fresh = tuple(_config(axis, 200 + axis) for axis in range(3))
    panel._on_home_config_cache_state(fresh)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes,
    )

    panel.home_offset_all_button.click()

    assert not any(action[1][0] == "read_home_config" for action in worker.actions)
    assert len([action for action in worker.actions if action[0] == "home_offset_all"]) == 1
    assert worker.actions[-1][1] == (targets, 47, panel.acceleration_spin.value(), 60_000)
    assert panel.shutdown()


def test_home_offset_all_reads_again_instead_of_using_old_session_cache(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 8
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state(tuple(_config(axis, 300 + axis, 7) for axis in range(3)))

    panel.home_offset_all_button.click()

    assert len(worker.actions) == 1
    assert worker.actions[0][1][:2] == ("read_home_config", 0)
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_offset_all_blocks_fresh_invalid_or_no_limit_cache_without_dispatch(
    qtbot, monkeypatch,
):
    for state in (_config(1, 401, valid=0b101), _config(2, 402, no_limit=0b100)):
        panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
        worker._client_session = 7
        _confirm_all_axes_held(panel, worker)
        cache = [_config(axis, 410 + axis) for axis in range(3)]
        cache[state[1]] = state
        panel._on_home_config_cache_state(tuple(cache))
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes,
        )

        panel.home_offset_all_button.click()

        assert not any(action[0] == "home_offset_all" for action in worker.actions)
        assert not any(action[1][0] == "read_home_config" for action in worker.actions)
        assert panel._home_offset_flow is None
        assert panel.shutdown()


def test_home_offset_all_keeps_flow_across_axis_selection_but_cancels_target_change(
    qtbot,
):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state((None, None, None))

    panel.home_offset_all_button.click()
    flow = panel._home_offset_flow
    assert flow is not None
    panel.axis_combo.setCurrentIndex(2)
    assert panel._home_offset_flow is flow

    panel.home_target_spin.setValue(panel.home_target_spin.value() + 1)
    assert panel._home_offset_flow is None
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_offset_all_cancels_on_fault_during_config_reads(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state((None, None, None))

    panel.home_offset_all_button.click()
    flow = panel._home_offset_flow
    assert flow is not None
    fault = _axis_ready_snapshot()
    words = list(fault.words)
    words[98] = 0x0002
    fault.words = tuple(words)
    panel._on_snapshot(fault)

    assert panel._home_offset_flow is None
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_offset_all_cancels_if_shared_rpm_changes_in_confirmation(qtbot, monkeypatch):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    panel.home_speed_spin.setValue(53)
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state(tuple(_config(axis, 600 + axis) for axis in range(3)))

    def change_rpm_during_prompt(*_args):
        panel.home_speed_spin.setValue(54)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", change_rpm_during_prompt)
    panel.home_offset_all_button.click()

    assert panel._home_offset_flow is None
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_offset_all_rereads_when_worker_reports_expired_config_cache(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state((_config(0, 700), _config(1, 701), None))

    panel.home_offset_all_button.click()
    assert panel._home_offset_flow is not None
    assert worker.actions[0][1][:2] == ("read_home_config", 2)

    # J2 expires while the UI is reading J3. After the matching J3 DONE and
    # cache update, the flow must reread J2 before it can confirm the group.
    panel._on_home_config_cache_state((_config(0, 700), None, None))
    _complete_config_read(panel, worker, 2, 702)

    assert worker.actions[-1][1][:2] == ("read_home_config", 1)
    assert panel._home_offset_flow is not None
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_offset_all_cancels_on_session_change_while_reading(qtbot):
    panel, worker = _offline_panel(qtbot, _axis_ready_snapshot())
    worker._client_session = 7
    _confirm_all_axes_held(panel, worker)
    panel._on_home_config_cache_state((None, None, None))
    panel.home_offset_all_button.click()
    assert panel._home_offset_flow is not None

    worker._client_session = 8
    panel._on_home_config_cache_state((None, None, None))

    assert panel._home_offset_flow is None
    assert not any(action[0] == "home_offset_all" for action in worker.actions)
    assert panel.shutdown()


def test_home_config_cache_worker_reader_publishes_three_axis_snapshot():
    from scara_studio.ui.psoc_direct_panel import _DirectPsocWorker

    class Service:
        def __init__(self):
            self.read_axes = []

        def home_config_for_axis(self, axis):
            self.read_axes.append(axis)
            return _config(axis, 500 + axis)

    service = Service()

    assert _DirectPsocWorker._service_home_config_cache_state(service) == tuple(
        _config(axis, 500 + axis) for axis in range(3)
    )
    assert service.read_axes == [0, 1, 2]
