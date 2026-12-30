# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/facts.py
"""Per-model facts the backend needs beyond the registry (``registry/model_facts.yaml``)."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Final

from pydantic import Field, ValidationError

from agent_lc.common.paths import registry_root
from agent_lc.common.schemas.messages import Frozen
from agent_lc.common.yaml_io import SpecError, format_validation_error, load_mapping


class ReasoningKind(StrEnum):
    """The reasoning a model is known to return (recorded in the manifest only)."""

    FULL = "full"  # the model's own reasoning text
    SUMMARY = "summary"  # the provider's rewrite of it
    OPAQUE = "opaque"  # only an encrypted or signed blob
    NONE = "none"


FACTS_PATH: Final = registry_root() / "model_facts.yaml"


class ModelFacts(Frozen):
    """What is known about one model. None means not checked yet."""

    context_window_tokens: int | None = Field(default=None, ge=1)
    reasoning_default: str | None = None
    reasoning_kind_expected: ReasoningKind | None = None
    source: str = ""


class FactsTable(Frozen):
    """Facts by model id."""

    models: dict[str, ModelFacts] = Field(default_factory=dict)

    def get(self, model_id: str) -> ModelFacts:
        """The facts of a model; an empty record for an unlisted one."""
        return self.models.get(model_id, ModelFacts())


def load_facts(path: Path = FACTS_PATH) -> FactsTable:
    """Load and validate the facts file."""
    data = load_mapping(path)
    try:
        return FactsTable.model_validate(data)
    except ValidationError as exc:
        raise SpecError(format_validation_error(str(path), exc)) from exc
