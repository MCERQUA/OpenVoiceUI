"""Saving a profile keeps the keys that have no field in profiles/manager.py (#648, #655)."""

import json

import pytest

from profiles.manager import ProfileManager

STORED = {
    "id": "p1", "name": "One", "voice_persona_id": "vp-1",
    "voice": {"tts_provider": "supertonic", "voice_id": "M1", "note": "kept"},
    "conversation": {"greeting": "hi", "greeting_persona": "calm", "greeting_angles": ["a", "b"]},
    "llm": {"provider": "zai", "queue": {"mode": "collect", "extra": 1}},
    "adapter_config": {"gateway_id": "a", "old": True},
}


@pytest.fixture
def box(tmp_path):
    (tmp_path / "p1.json").write_text(json.dumps(STORED), encoding="utf-8")
    manager = ProfileManager(str(tmp_path))
    return manager, lambda: json.loads((tmp_path / "p1.json").read_text(encoding="utf-8"))


def test_a_small_change_keeps_every_unknown_key(box):
    manager, on_disk = box
    manager.apply_partial_update("p1", {"name": "Two"})
    after = on_disk()
    assert after["name"] == "Two"
    assert after["voice_persona_id"] == "vp-1"
    assert after["voice"]["note"] == "kept"
    assert after["conversation"]["greeting_persona"] == "calm"
    assert after["conversation"]["greeting_angles"] == ["a", "b"]
    assert after["llm"]["queue"]["extra"] == 1 and after["llm"]["queue"]["mode"] == "collect"


def test_an_unknown_key_can_be_changed_and_added(box):
    manager, on_disk = box
    manager.apply_partial_update("p1", {"voice_persona_id": "vp-2",
                                        "conversation": {"greeting_persona": "loud", "fallback_greetings": ["x"]}})
    after = on_disk()
    assert after["voice_persona_id"] == "vp-2"
    assert after["conversation"]["greeting_persona"] == "loud"
    assert after["conversation"]["fallback_greetings"] == ["x"]
    assert after["conversation"]["greeting"] == "hi" and after["conversation"]["greeting_angles"] == ["a", "b"]


def test_saving_the_profile_object_keeps_them_too(box):
    manager, on_disk = box
    profile = manager.get_profile("p1")
    profile.name = "Three"
    assert manager.save_profile(profile)
    assert on_disk()["name"] == "Three" and on_disk()["conversation"]["greeting_persona"] == "calm"


def test_a_key_taken_out_of_a_free_form_dict_stays_out(box):
    manager, on_disk = box
    profile = manager.get_profile("p1")
    profile.adapter_config = {"gateway_id": "b"}
    manager.save_profile(profile)
    assert on_disk()["adapter_config"] == {"gateway_id": "b"}


def test_a_broken_file_does_not_stop_the_save(box, tmp_path):
    manager, on_disk = box
    (tmp_path / "p1.json").write_text("{", encoding="utf-8")
    assert manager.apply_partial_update("p1", {"name": "Four"}).name == "Four"
    assert on_disk()["name"] == "Four"
