"""What a tool call can use: retriever, repository and fixed catalog facts."""

from __future__ import annotations

from dataclasses import dataclass

from ..catalog.repository import Repository
from ..mapping.conditions import BASELINE_CONDITION, Condition, CueSet
from ..retrieval.base import Retriever


@dataclass(frozen=True)
class ToolContext:
    """Dependencies of the tool functions (injected; fakes in unit tests)."""

    retriever: Retriever
    repository: Repository
    index_hash: str
    catalog_version: str
    condition: Condition = BASELINE_CONDITION
    cues: CueSet | None = None
