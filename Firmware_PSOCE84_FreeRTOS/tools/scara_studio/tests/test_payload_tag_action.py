from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from scara_studio.domain import validate_execution_mode, validate_project
from scara_studio.execution.direct_psoc_runner import DirectPsocSequenceRunner
from scara_studio.models import PayloadCapture, PayloadTagNode
from scara_studio.payload_tag import encode_payload_tag
from scara_studio.ui.sequence_editor import PropertyDialog, SequenceEditor

EXAMPLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scara_visual_programming"
    / "examples"
    / "pick_place.simulation.json"
)


def _tag_document(*, phases: tuple[str, ...] = ("picking",)) -> dict:
    document = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    document["execution_mode"] = "direct_psoc"
    document["simulation_only"] = True
    document["blocks"] = [
        {
            "id": f"tag_{index}",
            "type": "payload_tag",
            "phase": phase,
            "mass_g": 0.0 if phase == "clear" else 12.345,
            "mass_known": phase != "clear",
            "timeout_ms": 1500,
        }
        for index, phase in enumerate(phases, start=1)
    ]
    return document


def _runner(queue, *, payload_tag_context=None, precondition=None, armed_supplier=None):
    return DirectPsocSequenceRunner(
        queue_action=queue,
        snapshot_supplier=lambda: None,
        precondition=precondition or (lambda **_kwargs: None),
        stop_allowed=lambda: True,
        disarm_allowed=lambda: True,
        session_supplier=lambda: (1, 1),
        motion_identity_supplier=lambda: None,
        armed_supplier=armed_supplier or (lambda: True),
        status_changed=lambda _status: None,
        payload_tag_context=payload_tag_context,
    )


def _physical_tag_document(*, phases: tuple[str, ...] = ("picking",)) -> dict:
    document = _tag_document(phases=phases)
    document["simulation_only"] = False
    return document


def _move_z_capture_document(*, mass_g=12.345, mass_known=True) -> dict:
    document = _physical_tag_document()
    point_id = document["points"][0]["id"]
    document["points"][0].setdefault("encoder_counts", [100, -200, 300])
    document["blocks"] = [{
        "id": "move_z_capture",
        "type": "move_z_counts",
        "point_id": point_id,
        "speed_rpm": 60,
        "acceleration": 100,
        "timeout_ms": 60000,
        "payload_capture": {"mass_g": mass_g, "mass_known": mass_known},
    }]
    return document


def test_payload_tag_typed_document_round_trips_authored_fields_without_runtime_identity():
    document = _tag_document()

    typed = validate_project(document).typed

    assert isinstance(typed.blocks[0], PayloadTagNode)
    assert typed.blocks[0].phase == "picking"
    assert typed.blocks[0].mass_g == 12.345
    assert typed.blocks[0].mass_known is True
    assert typed.blocks[0].timeout_ms == 1500
    assert typed.to_mapping() == document
    assert not {"session_id", "trial_id", "revision"}.intersection(
        typed.to_mapping()["blocks"][0]
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("phase", "picked"),
        ("mass_g", -0.001),
        ("mass_g", 1_000_000.001),
        ("mass_g", 0.0001),
        ("mass_g", 1.2345),
        ("mass_known", 1),
        ("timeout_ms", 600001),
    ],
)
def test_payload_tag_rejects_malformed_authored_fields(field, value):
    document = _tag_document()
    document["blocks"][0][field] = value

    with pytest.raises(ValueError):
        validate_project(document)


def test_payload_tag_rejects_authored_runtime_identity_fields():
    document = _tag_document()
    document["blocks"][0]["session_id"] = 123

    with pytest.raises(ValueError):
        validate_project(document)


def test_payload_tag_unknown_and_clear_mass_must_remain_unavailable():
    document = _tag_document()
    document["blocks"][0]["mass_known"] = False

    with pytest.raises(ValueError, match="Unknown payload mass"):
        validate_project(document)

    clear_document = _tag_document(phases=("clear",))
    clear_document["blocks"][0]["mass_known"] = True
    with pytest.raises(ValueError, match="Clear payload tags"):
        validate_project(clear_document)


def test_payload_tag_accepts_exact_milligram_values_at_small_and_maximum_mass():
    document = _tag_document()
    document["blocks"][0]["mass_g"] = 1.001

    assert validate_project(document).typed.blocks[0].mass_g == 1.001

    max_document = _tag_document()
    max_document["blocks"][0]["mass_g"] = 1_000_000
    assert validate_project(max_document).typed.blocks[0].mass_g == 1_000_000


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_payload_tag_rejects_non_finite_mass(value):
    document = _tag_document()
    document["blocks"][0]["mass_g"] = value

    with pytest.raises(ValueError, match="finite"):
        validate_project(document)


def test_payload_tag_is_direct_only_for_both_codesys_profiles():
    document = _tag_document()
    document["simulation_only"] = False

    legacy_errors = validate_execution_mode(document, "codesys")
    assert any("payload_tag" in message and "CODESYS" in message for message in legacy_errors)

    count_document = copy.deepcopy(document)
    count_document["execution_mode"] = "codesys"
    count_document["codesys_execution"] = "encoder_counts"
    count_errors = validate_execution_mode(count_document, "codesys")
    assert any("payload_tag" in message and "CODESYS" in message for message in count_errors)


def test_direct_runner_preflights_phase_order_before_any_queued_action():
    queued = []
    runner = _runner(lambda kind, *args, token: queued.append((kind, args, token)) or True)
    document = _physical_tag_document(phases=("lifting", "picking"))

    assert not runner.start(document, confirmed_exclusive_control=True)
    assert queued == []


def test_move_z_payload_capture_is_optional_and_round_trips_exact_milligrams():
    document = _move_z_capture_document()
    typed = validate_project(document).typed

    assert isinstance(typed.blocks[0].payload_capture, PayloadCapture)
    assert typed.blocks[0].payload_capture.mass_g == 12.345
    assert typed.to_mapping() == document

    legacy = copy.deepcopy(document)
    legacy["blocks"][0].pop("payload_capture")
    legacy_typed = validate_project(legacy).typed
    assert legacy_typed.blocks[0].payload_capture is None
    assert legacy_typed.to_mapping() == legacy


@pytest.mark.parametrize("mass_g", [1.001, 1_000_000])
def test_move_z_payload_capture_accepts_exact_milligram_values_at_range_edges(mass_g):
    document = _move_z_capture_document(mass_g=mass_g)

    assert validate_project(document).typed.blocks[0].payload_capture.mass_g == mass_g


def test_move_z_payload_capture_preserves_unknown_mass_as_zero():
    document = _move_z_capture_document(mass_g=0, mass_known=False)

    capture = validate_project(document).typed.blocks[0].payload_capture

    assert capture.mass_g == 0
    assert capture.mass_known is False


@pytest.mark.parametrize("mass_g", [0.0001, 1.2345, float("nan"), float("inf"), -0.001, 1_000_000.001])
def test_move_z_payload_capture_rejects_invalid_mass_precision_or_range(mass_g):
    document = _move_z_capture_document(mass_g=mass_g)

    with pytest.raises(ValueError):
        validate_project(document)


def test_move_z_payload_capture_is_rejected_by_codesys_count_backend():
    document = _move_z_capture_document()
    document["execution_mode"] = "codesys"
    document["codesys_execution"] = "encoder_counts"

    errors = validate_execution_mode(document, "codesys")

    assert any("payload capture" in message.lower() and "CODESYS" in message for message in errors)


def test_direct_palette_hides_legacy_payload_tag_and_move_z_dialog_edits_capture(qtbot):
    document = _tag_document()
    editor = SequenceEditor(document)
    qtbot.addWidget(editor)

    from PySide6.QtCore import Qt

    kinds = [
        editor.palette.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(editor.palette.count())
    ]
    assert "payload_tag" not in kinds
    assert editor._new_node("payload_tag") is None

    capture_document = _move_z_capture_document()
    node = capture_document["blocks"][0]
    node.pop("payload_capture")
    dialog = PropertyDialog(node, editor.document)
    assert dialog.fields["_payload_capture_enabled"].isChecked() is False
    assert dialog.fields["_payload_capture_mass_g"].decimals() == 3
    assert dialog.fields["_payload_capture_mass_known"].isChecked() is True
    assert not dialog.fields["_payload_capture_mass_g"].isEnabled()

    dialog.fields["_payload_capture_enabled"].setChecked(True)
    assert dialog.fields["_payload_capture_mass_g"].isEnabled()
    dialog.fields["_payload_capture_mass_g"].setValue(8.125)
    dialog.fields["_payload_capture_mass_known"].setChecked(True)
    dialog.apply()
    assert node["payload_capture"] == {"mass_g": 8.125, "mass_known": True}
    assert validate_project(capture_document).typed.to_mapping() == capture_document

    dialog.fields["_payload_capture_enabled"].setChecked(False)
    dialog.apply()
    assert "payload_capture" not in node
    assert validate_project(capture_document).typed.to_mapping() == capture_document

    editor.mode_combo.setCurrentIndex(editor.mode_combo.findData("codesys"))
    codesys_kinds = [
        editor.palette.item(index).data(Qt.ItemDataRole.UserRole)
        for index in range(editor.palette.count())
    ]
    assert "payload_tag" not in codesys_kinds
    codesys_document = _move_z_capture_document()
    codesys_document["execution_mode"] = "codesys"
    codesys_dialog = PropertyDialog(codesys_document["blocks"][0], codesys_document)
    assert "_payload_capture_enabled" not in codesys_dialog.fields


def test_annotated_move_z_queues_hidden_capture_tag_then_original_move():
    queued = []
    context = {"session_id": 0x12345678, "trial_id": 0, "revision": 0}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )
    document = _move_z_capture_document()

    assert runner.start(document, confirmed_exclusive_control=True)
    assert runner._total == 1
    assert runner.current_block_id == "move_z_capture"
    assert queued[0][0] == "write_payload_tag"
    assert queued[0][1] == (
        encode_payload_tag(
            "clear", revision=1, session_id=0, trial_id=0,
            mass_g=0, mass_known=False,
        ),
    )
    assert context["trial_id"] == 0
    assert context["revision"] == 1
    assert "payload_capture" in document["blocks"][0]

    token = queued[0][2]
    assert runner.on_action_finished(token, True, "owner clear echoed")
    runner.tick()
    assert queued[1][0] == "write_payload_tag"
    assert queued[1][1] == (
        encode_payload_tag(
            "picking", revision=2, session_id=context["session_id"], trial_id=1,
            mass_g=12.345, mass_known=True, capture_move_z=True,
        ),
    )
    assert "payload_capture" in document["blocks"][0]

    token = queued[1][2]
    assert runner.on_action_finished(token, True, "tag write echoed")
    runner.tick()
    assert queued[2][0] == "move_counts"
    assert runner.current_block_id == "move_z_capture"
    assert runner._completed == 0


def test_initial_capture_clear_failure_never_dispatches_pick_tag_or_move():
    queued = []
    context = {"session_id": 0x12345678, "trial_id": 0, "revision": 0}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(_move_z_capture_document(), confirmed_exclusive_control=True)
    clear_action = queued[0]
    assert clear_action[0] == "write_payload_tag"
    assert clear_action[1][0][6] == 0
    assert runner.on_action_finished(clear_action[2], False, "exception 6")

    assert [action[0] for action in queued].count("write_payload_tag") == 1
    assert not any(action[0] == "move_counts" for action in queued)
    assert runner.state == "stopping"


def test_initial_capture_clear_waits_until_execution_reaches_the_capture():
    queued = []
    context = {"session_id": 0x12345678, "trial_id": 0, "revision": 0}
    document = _move_z_capture_document()
    document["blocks"].insert(0, {
        "id": "prepare_output",
        "type": "set_do",
        "channel": 1,
        "value": True,
        "timeout_ms": 1500,
    })
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(document, confirmed_exclusive_control=True)
    assert queued[0][0] == "write_do"
    assert not any(action[0] == "write_payload_tag" for action in queued)
    assert runner.on_action_finished(queued[0][2], True, "output write echoed")
    runner.tick()

    assert queued[1][0] == "write_payload_tag"
    assert queued[1][1][0][6] == 0
    assert not any(action[0] == "move_counts" for action in queued)


def test_capture_clear_obeys_start_precondition_and_armed_gate():
    precondition_actions = []
    blocked_runner = _runner(
        lambda kind, *args, token: precondition_actions.append((kind, args, token)) or True,
        precondition=lambda **_kwargs: "Direct service is busy",
    )
    assert not blocked_runner.start(
        _move_z_capture_document(), confirmed_exclusive_control=True
    )
    assert not any(
        action[0] in {"write_payload_tag", "move_counts"}
        for action in precondition_actions
    )

    armed_actions = []
    unarmed_runner = _runner(
        lambda kind, *args, token: armed_actions.append((kind, args, token)) or True,
        armed_supplier=lambda: False,
    )
    assert not unarmed_runner.start(
        _move_z_capture_document(), confirmed_exclusive_control=True
    )
    assert not any(
        action[0] in {"write_payload_tag", "move_counts"}
        for action in armed_actions
    )


def test_second_standalone_capture_clears_existing_socket_owner_before_new_session(monkeypatch):
    queued = []
    owner = {"session_id": None, "clear_seen": False}
    nonces = iter((100, 200, 300, 400))
    monkeypatch.setattr(
        "scara_studio.execution.direct_psoc_runner.secrets.randbelow",
        lambda _limit: next(nonces),
    )

    def queue(kind, *args, token):
        if kind == "write_payload_tag":
            words = args[0]
            phase = words[6]
            session_id = (words[2] << 16) | words[3]
            if phase == 0:
                owner["clear_seen"] = True
            elif phase == 1:
                if (
                    owner["session_id"] is not None
                    and session_id != owner["session_id"]
                    and not owner["clear_seen"]
                ):
                    return False  # model server exception 6 for an un-cleared owner
                owner["session_id"] = session_id
                owner["clear_seen"] = False
        queued.append((kind, args, token))
        return True

    runner = _runner(queue)
    document = _move_z_capture_document()

    assert runner.start(document, confirmed_exclusive_control=True)
    first_clear = queued[0]
    assert first_clear[0] == "write_payload_tag"
    assert first_clear[1][0][6] == 0
    assert runner.on_action_finished(first_clear[2], True, "owner clear echoed")
    runner.tick()
    first_pick = queued[-1]
    assert first_pick[0] == "write_payload_tag"
    assert first_pick[1][0][6] == 1
    assert runner.on_action_finished(first_pick[2], True, "first capture echoed")
    runner.tick()
    assert queued[-1][0] == "move_counts"
    runner._complete_current("modeled first run completion")

    assert runner.start(document, confirmed_exclusive_control=True)
    second_clear = queued[-1]
    assert second_clear[0] == "write_payload_tag"
    assert second_clear[1][0][6] == 0
    assert runner.on_action_finished(second_clear[2], True, "owner clear echoed")
    runner.tick()
    second_pick = queued[-1]
    assert second_pick[0] == "write_payload_tag"
    assert second_pick[1][0][6] == 1
    assert runner.on_action_finished(second_pick[2], True, "second capture echoed")
    runner.tick()
    assert queued[-1][0] == "move_counts"


def test_unannotated_legacy_move_z_queues_only_its_original_motion():
    queued = []
    context = {}
    document = _move_z_capture_document()
    document["blocks"][0].pop("payload_capture")
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(document, confirmed_exclusive_control=True)

    assert [action[0] for action in queued] == ["move_counts"]
    assert context == {}


def test_rejected_hidden_capture_queue_does_not_advance_trial_context():
    context = {"session_id": 0x12345678, "trial_id": 4, "revision": 10}
    runner = _runner(lambda *_args, **_kwargs: False, payload_tag_context=context)

    assert not runner.start(_move_z_capture_document(), confirmed_exclusive_control=True)

    assert context == {"session_id": 0x12345678, "trial_id": 4, "revision": 10}


def test_repeated_annotated_move_z_creates_fresh_capture_trial_each_time():
    queued = []
    document = _move_z_capture_document()
    move = document["blocks"][0]
    document["blocks"] = [{
        "id": "repeat_capture",
        "type": "repeat",
        "count": 2,
        "children": [move],
    }]
    context = {"session_id": 55, "trial_id": 0, "revision": 0}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(document, confirmed_exclusive_control=True)
    assert queued[0][1][0][6] == 0  # one initial clear before the repeated body
    assert runner.on_action_finished(queued[0][2], True, "owner clear echoed")
    runner.tick()
    first_words = queued[1][1][0]
    assert first_words[6] == 1
    assert runner.on_action_finished(queued[1][2], True, "first tag echoed")
    runner.tick()
    assert queued[2][0] == "move_counts"

    # The move result is modeled at the runner completion seam; this test is
    # about the next repeated capture getting a distinct trial identity.
    runner._complete_current("correlated move completion")
    second_words = queued[3][1][0]

    assert first_words[4:6] == (0, 1)
    assert second_words[4:6] == (0, 2)
    assert first_words[1] == 2
    assert second_words[1] == 3
    assert first_words[7] & 0x0002
    assert second_words[7] & 0x0002
    assert context["trial_id"] == 2
    assert context["revision"] == 3
    assert [
        action[1][0][6] for action in queued if action[0] == "write_payload_tag"
    ] == [0, 1, 1]


def test_capture_clear_runs_once_across_repeated_blocks_and_sequence_cycles():
    queued = []
    document = _move_z_capture_document()
    move = document["blocks"][0]
    document["blocks"] = [{
        "id": "repeat_capture",
        "type": "repeat",
        "count": 2,
        "children": [move],
    }]
    document["sequence_loop_count"] = 2
    context = {"session_id": 55, "trial_id": 0, "revision": 0}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(document, confirmed_exclusive_control=True)
    assert runner._total == 4
    assert queued[0][1][0][6] == 0
    assert runner.on_action_finished(queued[0][2], True, "owner clear echoed")
    runner.tick()

    for capture_index in range(4):
        tag_action = [action for action in queued if action[0] == "write_payload_tag"][-1]
        words = tag_action[1][0]
        assert words[6] == 1
        assert words[1] == capture_index + 2
        assert words[4:6] == (0, capture_index + 1)
        assert runner.on_action_finished(tag_action[2], True, "capture tag echoed")
        runner.tick()
        assert queued[-1][0] == "move_counts"
        if capture_index < 3:
            runner._complete_current("modeled correlated move completion")

    phases = [
        action[1][0][6]
        for action in queued
        if action[0] == "write_payload_tag"
    ]
    assert phases == [0, 1, 1, 1, 1]
    assert context["trial_id"] == 4
    assert context["revision"] == 5


def test_clear_resets_legacy_tag_phase_order_preflight():
    runner = _runner(lambda *_args, **_kwargs: True)
    document = _physical_tag_document(phases=("picking", "clear", "lifting"))

    with pytest.raises(ValueError, match="requires a preceding picking tag"):
        runner.validate_document(document)


def test_direct_runner_queues_tags_in_order_with_fresh_session_after_clear(monkeypatch):
    queued = []
    cleared_session = 0x87654320
    monkeypatch.setattr(
        "scara_studio.execution.direct_psoc_runner.secrets.randbelow",
        lambda _limit: cleared_session - 1,
    )
    context = {"session_id": 0x12345678, "trial_id": 0, "revision": 0}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    phases = ("picking", "lifting", "finished", "aborted", "clear", "picking")
    document = _physical_tag_document(phases=phases)

    assert runner.start(document, confirmed_exclusive_control=True)
    assert queued[0][0] == "write_payload_tag"
    assert queued[0][1] == (
        encode_payload_tag(
            "picking", revision=1, session_id=0x12345678, trial_id=1,
            mass_g=12.345, mass_known=True,
        ),
    )
    assert len(queued[0][1][0]) == 12
    assert context == {"session_id": 0x12345678, "trial_id": 1, "revision": 1}

    expected = [
        ("picking", 0x12345678, 1, 1, 12.345, True),
        ("lifting", 0x12345678, 1, 2, 12.345, True),
        ("finished", 0x12345678, 1, 3, 12.345, True),
        ("aborted", 0x12345678, 1, 4, 12.345, True),
        ("clear", 0, 0, 5, 0.0, False),
        ("picking", cleared_session, 1, 6, 12.345, True),
    ]
    for index, (phase, session_id, trial_id, revision, mass_g, mass_known) in enumerate(expected):
        kind, args, token = queued[index]
        assert kind == "write_payload_tag"
        expected_words = encode_payload_tag(
            phase,
            revision=revision,
            session_id=session_id,
            trial_id=trial_id,
            mass_g=mass_g,
            mass_known=mass_known,
        )
        assert args == (expected_words,)
        if phase == "clear":
            assert context == {
                "session_id": cleared_session, "trial_id": 0, "revision": revision
            }
        if index + 1 < len(expected):
            assert runner.on_action_finished(token, True, "write echoed")
            runner.tick()
            runner.tick()

    assert context == {"session_id": cleared_session, "trial_id": 1, "revision": 6}
    assert runner.state == "running"
    assert runner._motion_ticket is None


def test_tag_context_commits_only_after_the_queue_accepts_a_frame():
    context = {"session_id": 0x12345678, "trial_id": 4, "revision": 10}
    runner = _runner(lambda *_args, **_kwargs: False, payload_tag_context=context)

    assert not runner.start(
        _physical_tag_document(phases=("clear",)), confirmed_exclusive_control=True
    )

    assert context == {"session_id": 0x12345678, "trial_id": 4, "revision": 10}


def test_tag_context_wraps_trial_and_revision_without_zero_ids():
    queued = []
    context = {"session_id": 0xFFFFFFFF, "trial_id": 0xFFFFFFFF, "revision": 0xFFFF}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(_physical_tag_document(), confirmed_exclusive_control=True)

    assert context == {"session_id": 0xFFFFFFFF, "trial_id": 1, "revision": 1}
    assert queued[0][1] == (
        encode_payload_tag(
            "picking", revision=1, session_id=0xFFFFFFFF, trial_id=1,
            mass_g=12.345, mass_known=True,
        ),
    )


def test_clear_rotation_cannot_reuse_the_current_random_session_id(monkeypatch):
    queued = []
    context = {"session_id": 7, "trial_id": 3, "revision": 9}
    monkeypatch.setattr(
        "scara_studio.execution.direct_psoc_runner.secrets.randbelow",
        lambda _limit: 6,
    )
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(
        _physical_tag_document(phases=("clear",)),
        confirmed_exclusive_control=True,
    )

    assert queued[0][1] == (
        encode_payload_tag(
            "clear", revision=10, session_id=0, trial_id=0,
            mass_g=0.0, mass_known=False,
        ),
    )
    assert context == {"session_id": 8, "trial_id": 0, "revision": 10}

def test_standalone_tag_run_starts_a_new_nonzero_session_each_time(monkeypatch):
    queued = []
    session_nonces = iter((10, 20))
    monkeypatch.setattr(
        "scara_studio.execution.direct_psoc_runner.secrets.randbelow",
        lambda _limit: next(session_nonces),
    )
    runner = _runner(lambda kind, *args, token: queued.append((kind, args, token)) or True)

    assert runner.start(_physical_tag_document(), confirmed_exclusive_control=True)
    first_context = runner.payload_tag_context.copy()
    first_token = queued[-1][2]
    assert runner.on_action_finished(first_token, True, "write echoed")
    runner.tick()
    runner.tick()

    assert runner.start(_physical_tag_document(), confirmed_exclusive_control=True)
    second_context = runner.payload_tag_context
    assert first_context == {"session_id": 11, "trial_id": 1, "revision": 1}
    assert second_context == {"session_id": 21, "trial_id": 1, "revision": 1}


def test_external_tag_context_is_shared_across_child_sequence_runs(monkeypatch):
    queued = []
    new_session = 0xA1B2C3D4
    nonces = iter((0x11223344 - 1, new_session - 1))
    monkeypatch.setattr(
        "scara_studio.execution.direct_psoc_runner.secrets.randbelow",
        lambda _limit: next(nonces),
    )
    context = {}
    runner = _runner(
        lambda kind, *args, token: queued.append((kind, args, token)) or True,
        payload_tag_context=context,
    )

    assert runner.start(_physical_tag_document(phases=("picking",)), confirmed_exclusive_control=True)
    session_id = context["session_id"]
    token = queued[-1][2]
    assert runner.on_action_finished(token, True, "write echoed")
    runner.tick()
    runner.tick()

    assert runner.start(_physical_tag_document(phases=("lifting",)), confirmed_exclusive_control=True)
    assert context == {"session_id": session_id, "trial_id": 1, "revision": 2}
    assert queued[-1][1] == (
        encode_payload_tag(
            "lifting", revision=2, session_id=session_id, trial_id=1,
            mass_g=12.345, mass_known=True,
        ),
    )

    # Complete the lifting child, then clear; the shared SFC context rotates
    # only after that tag is accepted by the action queue.
    token = queued[-1][2]
    assert runner.on_action_finished(token, True, "write echoed")
    runner.tick()
    runner.tick()
    # A fresh nonzero session must follow the clear write in the shared context.
    assert runner.start(
        _physical_tag_document(phases=("clear",)),
        confirmed_exclusive_control=True,
    )
    assert context == {"session_id": new_session, "trial_id": 0, "revision": 3}
    token = queued[-1][2]
    assert runner.on_action_finished(token, True, "write echoed")
    runner.tick()
    runner.tick()

    assert runner.start(
        _physical_tag_document(phases=("picking",)),
        confirmed_exclusive_control=True,
    )
    assert context == {"session_id": new_session, "trial_id": 1, "revision": 4}
    assert queued[-1][1] == (
        encode_payload_tag(
            "picking", revision=4, session_id=new_session, trial_id=1,
            mass_g=12.345, mass_known=True,
        ),
    )

