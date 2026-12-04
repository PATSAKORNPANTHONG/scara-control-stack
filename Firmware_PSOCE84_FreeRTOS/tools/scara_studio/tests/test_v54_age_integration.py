"""Offline source transformation checks; not a CODESYS/target execution test."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[3]
CODE = ROOT / "Codesys_File"
spec = importlib.util.spec_from_file_location(
    "age_v54_patch", CODE / "codesys_patch_position_age_v54.py"
)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


@pytest.fixture(scope="module")
def v53_sources():
    native = CODE / "visual_programming" / "v53_postverify_device.native"
    tree = ET.parse(native)
    texts = [node.text or "" for node in tree.iter("Single")
             if node.get("Name") == "TextBlobForSerialisation"]
    declarations = [text for text in texts if text.startswith("PROGRAM PLC_PRG\n")]
    implementations = [text for text in texts if
                       "(* The existing Modbus I/O channel maps exactly 120 words." in text]
    assert len(declarations) == len(implementations) == 1
    return declarations[0], implementations[0]


def test_patch_real_reopened_v53_sources_preserves_nonpoll_behavior(v53_sources):
    declaration, implementation = v53_sources
    new_declaration, new_implementation = patch.patch_sources(declaration, implementation)
    patch.validate_sources(new_declaration, new_implementation)
    assert "Input_Registers : ARRAY[0..119] OF WORD;" in new_declaration
    assert "PositionAgeRequest" not in new_declaration
    assert "Input_Registers[120]" not in new_implementation
    start = implementation.index("(* The existing Modbus I/O channel maps exactly 120 words.")
    end = implementation.index("\n);", implementation.index("\nPositionAgeRequest(\n", start)) + 3
    assert new_implementation == implementation[:start] + patch.CALL + implementation[end:]
    for name in ("GuiCommand", "VisualRuntimeBridge(", "fbScara("):
        assert new_implementation.count(name) == implementation.count(name)


def test_patch_refuses_duplicate_or_missing_old_source(v53_sources):
    declaration, implementation = v53_sources
    with pytest.raises(ValueError, match="declaration"):
        patch.patch_sources(declaration + patch.OLD_DECLARATIONS[0], implementation)
    with pytest.raises(ValueError, match="declaration"):
        patch.patch_sources(declaration.replace(patch.OLD_DECLARATIONS[0], ""), implementation)
    with pytest.raises(ValueError, match="exactly one"):
        patch.patch_sources(declaration, implementation.replace(
            "(* The existing Modbus I/O channel maps exactly 120 words.", "(* removed"))
    with pytest.raises(ValueError, match="Unexpected v53"):
        patch.patch_sources(declaration, implementation.replace("uiReadOffset := 120;", "uiReadOffset := 119;"))


def test_patch_normalizes_crlf_and_refuses_reapplication(v53_sources):
    declaration, implementation = v53_sources
    result = patch.patch_sources(declaration, implementation)
    assert result == patch.patch_sources(declaration.replace("\n", "\r\n"),
                                        implementation.replace("\n", "\r\n"))
    with pytest.raises(ValueError):
        patch.patch_sources(*result)


def test_patch_guard_rejects_unmapped_read_or_wrong_call_order(v53_sources):
    declaration, implementation = patch.patch_sources(*v53_sources)
    with pytest.raises(ValueError, match="unmapped"):
        patch.validate_sources(declaration, implementation + "\nX := Input_Registers[120];")
    with pytest.raises(ValueError, match="before controller"):
        patch.validate_sources(declaration, implementation.replace(patch.CALL, "") + patch.CALL)


def test_helper_sources_split_and_builder_retains_offline_evidence_gates():
    for name in ("FB_RobotPositionFeedbackAge", "FB_RobotPositionAgePoll"):
        source = (CODE / "visual_programming" / f"{name}.st").read_text(encoding="utf-8")
        declaration, implementation = patch.split_st(source)
        assert declaration.startswith(f"FUNCTION_BLOCK {name}\n")
        assert declaration.endswith("END_VAR")
        assert implementation.strip()
    builder = (CODE / "codesys_create_visual_runtime_v54.py").read_text(encoding="utf-8")
    assert '"v53_postverify_device.native"' in builder
    assert "project.primary" in builder
    assert "application.create_pou(name, PouType.FunctionBlock)" in builder
    assert '"REOPEN", lines' in builder
    assert "Capabilities := WORD#0;" in builder
    assert "Enable := FALSE," in builder and "Dispatch := FALSE," in builder
    assert "Compile complete -- 0 errors, 0 warnings" in builder
    assert "Additional code checks complete -- 0 errors" in builder
    assert "V54_BUILD_AND_REOPEN_PASS" in builder
    assert "online." not in builder
    launcher = (CODE / "codesys_run_visual_runtime_v54_guarded.ps1").read_text(encoding="utf-8")
    assert "Get-Process" in launcher and "-WindowStyle Hidden" in launcher
    assert "PROJECT_CLOSE_ERROR" in launcher
    assert "Stop-Process" not in launcher
