# First copied on 2026-11-02 from agent/src/agent_server/profiles.py (commit 68cdd32); reduced
# on 2026-11-04 to the fields this backend uses. agent-lc owns this file.
"""Agent profiles: versioned, hashed agent configurations.

A profile is ``registry/profiles/<app>/<version>.yaml``: one model with its settings. Its hash
is ``prof-`` + 16 hex of sha256 over the canonical JSON of the validated profile (defaults
filled in) and the behaviour fields of the model's registry entry. A file is never edited after
first use: the API refuses to start when a stored hash differs.

Reasoning effort is the provider's default: a profile that sets an effort key is refused.
Settings that only make reasoning visible are sent by the engine (``engine.VISIBILITY``).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import Field, JsonValue, StringConstraints, ValidationError, model_validator

from agent_lc.common.canonical import sha256_json
from agent_lc.common.paths import registry_root
from agent_lc.common.registry import ModelEntry, ModelRegistry
from agent_lc.common.schemas.messages import Frozen, NonEmptyStr
from agent_lc.common.yaml_io import SpecError, format_validation_error, load_mapping
from agent_lc.service.settings import SettingsPolicy

PROFILES_DIR: Final = registry_root() / "profiles"
SCAFFOLD_NAME: Final = "neutral-tool-loop"
SCAFFOLD_VERSIONS: Final = ("0.1.1", "0.2.0")
RUNAWAY_DEFAULT: Final = 50

# Fields the native backend's profiles had and this backend never used (a step limit, a
# per-session ceiling, context thresholds, tool selection, parallel tool calls). Their values
# were part of every profile hash, so they stay in the hash input at the values every profile
# had: no hash changes. They are not fields of a profile any more.
LEGACY_HASH_FIELDS: Final[dict[str, Any]] = {
    "mcp_tools": "all",
    "agent_tools": [],
    "step_limit": {"value": None, "scope": None},
    "runaway_ceiling_per_session": RUNAWAY_DEFAULT,
    "context": {"window_tokens": None, "warn_share": 0.7, "stop_share": 0.9},
}
LEGACY_HASH_PARAMS: Final[dict[str, Any]] = {"parallel_tool_calls": True}

AppName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]
Version = Annotated[str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")]

# Provider parameters that set how much a model reasons. Refused until effort becomes an
# experimental factor; every model runs at its provider's default.
_EFFORT_KEYS: Final = {
    "reasoning_effort": None,
    "reasoning": "effort",
    "output_config": "effort",
    "thinkingConfig": ("thinkingLevel", "thinkingBudget"),
    "thinking": "budget_tokens",
    "enable_thinking": None,
}


class ProfileError(SpecError):
    """A profile file is invalid, unknown or changed after use."""


class ModelParams(Frozen):
    """What the profile sends to the model.

    Attributes:
        temperature: None means the provider default (nothing is sent).
        max_output_tokens: The output budget (capped by the registry entry's limit).
        extra: Provider parameters passed through unchanged (for example ``top_p``).
    """

    temperature: float | None = Field(default=None, ge=0)
    max_output_tokens: int | None = Field(default=None, ge=1)
    extra: dict[str, JsonValue] = Field(default_factory=dict)


def effort_keys(params: ModelParams) -> list[str]:
    """The effort settings in ``params.extra`` (empty when none)."""
    found: list[str] = []
    for key, inner in _EFFORT_KEYS.items():
        if key not in params.extra:
            continue
        value = params.extra[key]
        if inner is None:
            found.append(key)
            continue
        names = (inner,) if isinstance(inner, str) else inner
        if isinstance(value, dict):
            found += [f"{key}.{n}" for n in names if n in value]
    return found


class Profile(Frozen):
    """One agent profile."""

    profile_version: Literal[1] = 1
    app: AppName
    version: Version
    provider: NonEmptyStr
    model: NonEmptyStr
    params: ModelParams = Field(default_factory=ModelParams)
    scaffold: NonEmptyStr = f"{SCAFFOLD_NAME}@0.1.1"
    # The per-turn model call ceiling (a cost guard; run_options.max_model_calls may lower it).
    runaway_ceiling_per_turn: int = Field(default=RUNAWAY_DEFAULT, ge=1)
    # How the tools are handed to the model class: ``langchain`` (LangChain's own conversion,
    # as it ships) or ``json_schema`` (the served schema passed through as JSON Schema; Gemini
    # only, docs/agent_closed_check_3a.md section 5).
    tool_schema: Literal["langchain", "json_schema"] = "langchain"
    # Chat Completions only: send each response's ``reasoning_content`` back with that
    # assistant message in later requests, as LangChain's Anthropic and Gemini classes do with
    # their reasoning (ChatOpenAI drops it). Profiles from 2026-11-04 on; older ones run without.
    reasoning_replay: bool = False
    # Older files only: the native backend's setting. Not used by this backend; read so those
    # files load and keep their hashes (``omit`` was part of the hash).
    history_reasoning: Literal["replay", "omit"] | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        efforts = effort_keys(self.params)
        if efforts:
            raise ValueError(
                f"reasoning effort is the provider default; remove {', '.join(efforts)}"
            )
        name, _, version = self.scaffold.partition("@")
        if name != SCAFFOLD_NAME or version not in SCAFFOLD_VERSIONS:
            raise ValueError(f"unknown scaffold {self.scaffold!r}")
        if self.tool_schema == "json_schema" and self.provider != "google":
            raise ValueError("tool_schema json_schema is a Gemini variant (provider google)")
        if self.reasoning_replay and self.history_reasoning is not None:
            raise ValueError("history_reasoning is the old setting; use reasoning_replay only")
        return self

    @property
    def ref(self) -> str:
        """``app@version``."""
        return f"{self.app}@{self.version}"


@dataclass(frozen=True)
class LoadedProfile:
    """A validated profile, its registry entry and its hash."""

    profile: Profile
    entry: ModelEntry
    profile_hash: str

    @property
    def registry_fields(self) -> dict[str, object]:
        """The behaviour fields of the registry entry."""
        return self.entry.behaviour_fields()


def profile_hash(profile: Profile, entry: ModelEntry) -> str:
    """``prof-`` + 16 hex of sha256 over the profile and the entry's behaviour fields.

    The hash input is the profile as profiles were hashed before 2026-11-04: the legacy
    fields at their fixed values (``LEGACY_HASH_FIELDS``), and ``history_reasoning``,
    ``tool_schema`` and ``reasoning_replay`` only when they differ from their defaults, so
    every profile written before keeps its hash.
    """
    fields = profile.model_dump(mode="json", exclude={"history_reasoning", "reasoning_replay"})
    fields["params"] = {**fields["params"], **LEGACY_HASH_PARAMS}
    fields.update(LEGACY_HASH_FIELDS)
    if profile.history_reasoning == "omit":
        fields["history_reasoning"] = "omit"
    if profile.reasoning_replay:
        fields["reasoning_replay"] = True
    if fields.get("tool_schema") == "langchain":
        del fields["tool_schema"]
    digest = sha256_json({"profile": fields, "registry": entry.behaviour_fields()})
    return f"prof-{digest[:16]}"


def check_model(profile: Profile, registry: ModelRegistry) -> ModelEntry:
    """The model's registry entry (it must exist, match the provider and be usable)."""
    entry = registry.get(profile.model)
    if entry is None:
        raise ProfileError(f"{profile.ref}: model {profile.model!r} is not in models.yaml")
    if entry.provider != profile.provider:
        raise ProfileError(
            f"{profile.ref}: model {profile.model!r} is registered for {entry.provider!r}"
        )
    if not entry.usable:
        raise ProfileError(f"{profile.ref}: model {profile.model!r} is neither pinned nor allowed")
    return entry


def load_profile_file(path: Path, registry: ModelRegistry) -> LoadedProfile:
    """Load, validate and hash one profile file."""
    data = load_mapping(path)
    try:
        profile = Profile.model_validate(data)
    except ValidationError as exc:
        raise ProfileError(format_validation_error(str(path), exc)) from exc
    if path.parent.name != profile.app or path.stem != profile.version:
        raise ProfileError(f"{path}: must be profiles/{profile.app}/{profile.version}.yaml")
    entry = check_model(profile, registry)
    return LoadedProfile(profile, entry, profile_hash(profile, entry))


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


class ProfileSet:
    """Every profile on disk. An app's current version is its highest version."""

    def __init__(self, loaded: list[LoadedProfile]) -> None:
        self.by_hash = {p.profile_hash: p for p in loaded}
        self.by_app: dict[str, list[LoadedProfile]] = {}
        for p in loaded:
            self.by_app.setdefault(p.profile.app, []).append(p)
        for versions in self.by_app.values():
            versions.sort(key=lambda p: _version_key(p.profile.version))

    @classmethod
    def load(
        cls,
        registry: ModelRegistry,
        *,
        root: Path = PROFILES_DIR,
        policy: SettingsPolicy | None = None,
    ) -> ProfileSet:
        """Load every ``<root>/<app>/<version>.yaml``.

        Every app's current version must follow the model settings policy
        (``registry/model_settings.yaml``); older versions load for their existing sessions.
        """
        loaded = [load_profile_file(path, registry) for path in sorted(root.glob("*/*.yaml"))]
        profiles = cls(loaded)
        rules = policy or SettingsPolicy.load()
        for app in sorted(profiles.by_app):
            current = profiles.by_app[app][-1]
            problems = rules.problems(current)
            if problems:
                raise ProfileError(
                    f"{current.profile.ref} breaks model_settings.yaml: " + "; ".join(problems)
                )
        return profiles

    def current(self, app: str) -> LoadedProfile | None:
        """The app's current (highest) version, or None for an unknown app."""
        versions = self.by_app.get(app)
        return versions[-1] if versions else None

    def all(self) -> list[LoadedProfile]:
        """Every profile, by app then version."""
        return [p for app in sorted(self.by_app) for p in self.by_app[app]]
