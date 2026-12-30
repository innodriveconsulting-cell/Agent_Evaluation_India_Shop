import json
from pathlib import Path

import pytest

from agent_lc.common.canonical import sha256_json
from agent_lc.common.registry import load_registry
from agent_lc.service.facts import load_facts
from agent_lc.service.profiles import (
    LEGACY_HASH_FIELDS,
    Profile,
    ProfileError,
    ProfileSet,
    load_profile_file,
    profile_hash,
)

REGISTRY = load_registry()
BASELINE = Path(__file__).resolve().parent / "golden" / "baseline.json"


def test_every_profile_on_disk_loads_and_has_facts():
    profiles = ProfileSet.load(REGISTRY)
    facts = load_facts()
    assert {"gpt-5-4", "haiku", "glm-5-3"} <= set(profiles.by_app)
    for loaded in profiles.all():
        assert loaded.profile_hash.startswith("prof-")
        assert loaded.profile.model in facts.models, loaded.profile.ref


def test_every_recorded_profile_keeps_its_hash():
    """The 2026-11-04 cleanup removed unused fields; no profile's hash may change."""
    recorded = json.loads(BASELINE.read_text(encoding="utf-8"))["profile_hashes"]
    actual = {p.profile.ref: p.profile_hash for p in ProfileSet.load(REGISTRY).all()}
    for ref, digest in recorded.items():
        assert actual.get(ref) == digest, ref


def test_hash_input_is_the_former_full_profile():
    p = Profile(app="glm-5-3", version="0.1.0", provider="sarvam", model="glm5.3")
    entry = REGISTRY.get("glm5.3")
    former = {
        "profile_version": 1,
        "app": "glm-5-3",
        "version": "0.1.0",
        "provider": "sarvam",
        "model": "glm5.3",
        "params": {
            "temperature": None,
            "parallel_tool_calls": True,
            "max_output_tokens": None,
            "extra": {},
        },
        "scaffold": "neutral-tool-loop@0.1.1",
        "runaway_ceiling_per_turn": 50,
        **LEGACY_HASH_FIELDS,
    }
    digest = sha256_json({"profile": former, "registry": entry.behaviour_fields()})
    expected = f"prof-{digest[:16]}"
    assert profile_hash(p, entry) == expected
    omit = p.model_copy(update={"history_reasoning": "omit"})
    assert profile_hash(omit, entry) != expected
    assert profile_hash(p.model_copy(update={"history_reasoning": "replay"}), entry) == expected


def test_reasoning_replay_enters_the_hash_only_when_on():
    p = Profile(app="glm-5-3", version="0.1.0", provider="sarvam", model="glm5.3")
    entry = REGISTRY.get("glm5.3")
    on = p.model_copy(update={"reasoning_replay": True})
    assert profile_hash(on, entry) != profile_hash(p, entry)
    with pytest.raises(ValueError, match="reasoning_replay only"):
        Profile(
            app="x",
            version="0.1.0",
            provider="sarvam",
            model="m",
            reasoning_replay=True,
            history_reasoning="replay",
        )


def test_hash_is_stable_and_changes_with_content():
    p = Profile(app="luna", version="0.1.0", provider="openai", model="gpt-6-luna")
    entry = REGISTRY.get("gpt-6-luna")
    same = Profile.model_validate(p.model_dump())
    assert profile_hash(p, entry) == profile_hash(same, entry)
    other = p.model_copy(update={"runaway_ceiling_per_turn": 40})
    assert profile_hash(other, entry) != profile_hash(p, entry)


@pytest.mark.parametrize(
    "extra",
    [
        {"reasoning": {"effort": "low"}},
        {"output_config": {"effort": "low"}},
        {"thinkingConfig": {"thinkingLevel": "low"}},
        {"reasoning_effort": "low"},
    ],
)
def test_effort_settings_are_refused(extra):
    with pytest.raises(ValueError, match="provider default"):
        Profile(
            app="x",
            version="0.1.0",
            provider="openai",
            model="gpt-6-luna",
            params={"extra": extra},
        )


def test_removed_fields_are_refused_in_new_files():
    with pytest.raises(ValueError, match="step_limit"):
        Profile.model_validate(
            {"app": "x", "version": "0.1.0", "provider": "openai", "model": "m", "step_limit": {}}
        )


def test_unknown_model_and_wrong_place_are_refused(tmp_path):
    (tmp_path / "x").mkdir()
    path = tmp_path / "x" / "0.1.0.yaml"
    path.write_text("app: x\nversion: 0.1.0\nprovider: openai\nmodel: no-such-model\n")
    with pytest.raises(ProfileError, match="not in models.yaml"):
        load_profile_file(path, REGISTRY)
    wrong = tmp_path / "x" / "0.2.0.yaml"
    wrong.write_text("app: x\nversion: 0.1.0\nprovider: openai\nmodel: gpt-6-luna\n")
    with pytest.raises(ProfileError, match="must be profiles"):
        load_profile_file(wrong, REGISTRY)


def test_unknown_scaffold_is_refused():
    with pytest.raises(ValueError, match="scaffold"):
        Profile(app="x", version="0.1.0", provider="openai", model="m", scaffold="other@1.0.0")
