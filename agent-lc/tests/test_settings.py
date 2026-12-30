import pytest

from agent_lc.common.registry import load_registry
from agent_lc.service.profiles import LoadedProfile, Profile, ProfileSet, profile_hash
from agent_lc.service.settings import SettingsPolicy

REGISTRY = load_registry()
POLICY = SettingsPolicy.load()
OPEN = {
    "app": "glm-5-3",
    "version": "9.0.0",
    "provider": "sarvam",
    "model": "glm5.3-chat",
    "params": {"temperature": 1.0, "max_output_tokens": 16384, "extra": {"top_p": 0.95}},
    "reasoning_replay": True,
}


def _loaded(**changes):
    data = {**OPEN, **changes}
    profile = Profile.model_validate(data)
    entry = REGISTRY.get(profile.model)
    return LoadedProfile(profile, entry, profile_hash(profile, entry))


def test_every_current_profile_on_disk_follows_the_policy():
    profiles = ProfileSet.load(REGISTRY)
    for app in profiles.by_app:
        assert POLICY.problems(profiles.current(app)) == [], app


def test_open_profile_that_follows_the_policy():
    assert POLICY.problems(_loaded()) == []


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"params": {"max_output_tokens": 16384, "extra": {"top_p": 0.95}}}, "temperature"),
        ({"params": {"temperature": 1.0, "max_output_tokens": 16384}}, "top_p"),
        (
            {"params": {"temperature": 1.0, "max_output_tokens": 4096, "extra": {"top_p": 0.95}}},
            "max_output_tokens",
        ),
        ({"reasoning_replay": False}, "reasoning_replay must be true"),
        ({"model": "glm5.3"}, "Chat Completions"),
        (
            {
                "params": {
                    "temperature": 1.0,
                    "max_output_tokens": 16384,
                    "extra": {"top_p": 0.95, "top_k": 40},
                }
            },
            "top_k",
        ),
    ],
)
def test_open_profile_breaking_the_policy(changes, expected):
    problems = POLICY.problems(_loaded(**changes))
    assert any(expected in p for p in problems), problems


def test_closed_profile_must_not_set_sampling():
    closed = {
        "app": "luna",
        "version": "9.0.0",
        "provider": "openai",
        "model": "gpt-6-luna",
        "reasoning_replay": False,
    }
    assert POLICY.problems(_loaded(**closed, params={"max_output_tokens": 16384})) == []
    problems = POLICY.problems(
        _loaded(**closed, params={"temperature": 0.2, "max_output_tokens": 16384})
    )
    assert problems and "provider default" in problems[0]
    missing = POLICY.problems(_loaded(**closed, params={}))
    assert any("max_output_tokens must be 16384" in p for p in missing)
    replay = POLICY.problems(
        _loaded(**{**closed, "reasoning_replay": True}, params={"max_output_tokens": 16384})
    )
    assert any("reasoning_replay is for Chat Completions" in p for p in replay)


def test_registry_cap_below_the_budget_is_refused():
    profile = Profile.model_validate({**OPEN, "model": "deepseekv4.1-flash-chat"})
    entry = REGISTRY.get("deepseekv4.1-flash-chat").model_copy(update={"max_output_tokens": 4096})
    problems = POLICY.problems(LoadedProfile(profile, entry, profile_hash(profile, entry)))
    assert any("caps output at 4096" in p for p in problems)
