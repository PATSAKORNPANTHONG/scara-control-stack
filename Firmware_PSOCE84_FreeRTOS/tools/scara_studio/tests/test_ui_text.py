from __future__ import annotations

from scara_studio.ui_text import LANGUAGES, block_type_label, catalog_keys, translate


def test_ui_text_catalog_is_complete_in_both_languages():
    assert LANGUAGES == ("en", "th")
    assert len(catalog_keys()) >= 130
    for key in catalog_keys():
        assert translate(key, "en")
        assert translate(key, "th")


def test_unknown_locale_falls_back_to_english_and_unknown_key_fails():
    assert translate("button.run", "xx") == translate("button.run", "en")
    try:
        translate("missing.key", "en")
    except KeyError as exc:
        assert "missing.key" in str(exc)
    else:
        raise AssertionError("unknown presentation keys must fail visibly")


def test_translated_block_caption_does_not_change_block_type_id():
    block_type_id = "move_point"
    assert block_type_label(block_type_id, "th") == "เคลื่อนที่ไปยังจุด"
    assert block_type_id == "move_point"


def test_settings_snapshot_message_does_not_require_cross_window_generation_equality():
    english = translate("settings.gate.snapshot_incoherent", "en")
    thai = translate("settings.gate.snapshot_incoherent", "th")
    assert "generation" not in english.casefold()
    assert "publication markers" in english
    assert "snapshot" in thai
    assert "marker" in thai
