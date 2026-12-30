# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/registry.py
"""The approved model registry (``registry/models.yaml``) and its schema.

An experiment may only use model ids listed here. Each entry records where the id was
checked and whether it names a fixed snapshot. Entries are added only after the id has been
verified against the provider's own documentation.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import Field, StringConstraints, ValidationError, model_validator

from agent_lc.common.canonical import sha256_json
from agent_lc.common.paths import registry_root
from agent_lc.common.schemas.messages import Frozen, NonEmptyStr
from agent_lc.common.yaml_io import SpecError, format_validation_error, load_mapping

DEFAULT_REGISTRY_PATH: Final = registry_root() / "models.yaml"

# Fields that change what model actually answers. They are part of an experiment's
# config_id. Every other field is governance (whether and why the entry may be used) and
# is left out, so re-checking or annotating an entry does not change config ids.
BEHAVIOUR_FIELDS: Final = (
    "provider",
    "model_id",
    "served_model_id",
    "adapter",
    "base_url",
    "hosting",
    "weights_source",
    "weights_revision",
    "serving_stack",
    "serving_flags",
    "max_model_len",
    "max_output_tokens",
)
# Governance fields (not hashed): fixed_snapshot, allow_unpinned, source_url, checked_on,
# notes, reasoning_visibility, api_key_env.

ProviderName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]*$")]


class AdapterKind(StrEnum):
    """Which adapter implementation talks to the model."""

    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    GOOGLE = "google"
    OPENAI_COMPATIBLE = "openai_compatible"


class Hosting(StrEnum):
    """Where the model runs."""

    PROVIDER_API = "provider_api"
    SELF_HOSTED = "self_hosted"


class ReasoningVisibility(StrEnum):
    """How much of the model's reasoning the API returns."""

    SUMMARY = "summary"
    FULL = "full"
    NONE = "none"
    UNKNOWN = "unknown"


class ModelEntry(Frozen):
    """One approved model.

    Attributes:
        provider: Provider name, as written in experiment specs (``agents[].provider``).
        model_id: The registered id, used in specs, prices and records. It is also the id
            sent to the API unless ``served_model_id`` is set.
        served_model_id: The id sent to the API when it differs from ``model_id``, so one
            served model can have two entries (for example two API versions).
        adapter: Adapter that serves it.
        base_url: API base URL. Required for ``openai_compatible``.
        fixed_snapshot: True when the id is documented to always name the same model.
        allow_unpinned: Allow use although the id is not a fixed snapshot. Runs are then
            marked ``model_pinned: false`` so reports can flag them.
        source_url: The provider documentation the entry was checked against.
        checked_on: When it was checked.
        notes: What the documentation says about the id.
        hosting: ``provider_api`` or ``self_hosted``.
        weights_source: Self-hosted: where the weights come from (for example a Hugging
            Face repo id).
        weights_revision: Self-hosted: the exact weights revision (commit hash).
        serving_stack: Self-hosted: the server and its version (for example ``vllm==x``).
        serving_flags: Self-hosted: flags the server is started with.
        max_model_len: Self-hosted: context length the server is started with.
        reasoning_visibility: How much reasoning the API returns.
        max_output_tokens: Most output tokens the account may request (reasoning included);
            adapters never ask for more.
        api_key_env: Environment variable with the API key, when it is not
            ``<PROVIDER>_API_KEY``.

    Validation: ``openai_compatible`` needs ``base_url``. A ``self_hosted`` entry may set
    ``fixed_snapshot`` only when ``weights_revision`` and ``serving_stack`` are both set.
    """

    provider: ProviderName
    model_id: NonEmptyStr
    served_model_id: NonEmptyStr | None = None
    adapter: AdapterKind
    base_url: str | None = None
    fixed_snapshot: bool
    allow_unpinned: bool = False
    source_url: NonEmptyStr
    checked_on: date
    notes: str
    hosting: Hosting | None = None
    weights_source: str | None = None
    weights_revision: str | None = None
    serving_stack: str | None = None
    serving_flags: tuple[str, ...] | None = None
    max_model_len: int | None = Field(default=None, ge=1)
    reasoning_visibility: ReasoningVisibility | None = None
    api_key_env: str | None = None
    max_output_tokens: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.adapter is AdapterKind.OPENAI_COMPATIBLE and not self.base_url:
            raise ValueError(f"{self.model_id}: openai_compatible entries need a base_url")
        if (
            self.hosting is Hosting.SELF_HOSTED
            and self.fixed_snapshot
            and not (self.weights_revision and self.serving_stack)
        ):
            raise ValueError(
                f"{self.model_id}: a self_hosted entry can be a fixed_snapshot only when "
                "weights_revision and serving_stack are both set"
            )
        return self

    def behaviour_fields(self) -> dict[str, object]:
        """The entry's behaviour-relevant fields as JSON values (see BEHAVIOUR_FIELDS).

        ``served_model_id`` is left out when unset, so entries without it keep the config
        ids they had before the field existed.
        """
        fields = self.model_dump(mode="json", include=set(BEHAVIOUR_FIELDS))
        if fields.get("served_model_id") is None:
            fields.pop("served_model_id", None)
        return fields

    @property
    def api_model_id(self) -> str:
        """The id sent to the API: ``served_model_id`` if set, else ``model_id``."""
        return self.served_model_id or self.model_id

    @property
    def usable(self) -> bool:
        """True when experiments may use it: a fixed snapshot, or unpinned use allowed."""
        return self.fixed_snapshot or self.allow_unpinned


class ModelRegistry(Frozen):
    """All approved models. Model ids are unique."""

    models: tuple[ModelEntry, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [entry.model_id for entry in self.models]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"model ids must be unique: {', '.join(dupes)}")
        return self

    @property
    def registry_hash(self) -> str:
        """Hex sha256 of the canonical JSON of the whole validated registry, for auditing."""
        return sha256_json(self.model_dump(mode="json"))

    def get(self, model_id: str) -> ModelEntry | None:
        """Return the entry for a model id, or None if it is not registered."""
        return next((entry for entry in self.models if entry.model_id == model_id), None)


def load_registry(path: str | Path = DEFAULT_REGISTRY_PATH) -> ModelRegistry:
    """Load and validate a model registry YAML file.

    Raises:
        SpecError: The file cannot be read, is not valid YAML, or fails validation.
    """
    data = load_mapping(path)
    if data.get("models") is None:
        data = {**data, "models": []}
    try:
        return ModelRegistry.model_validate(data)
    except ValidationError as exc:
        raise SpecError(format_validation_error(str(path), exc)) from exc
