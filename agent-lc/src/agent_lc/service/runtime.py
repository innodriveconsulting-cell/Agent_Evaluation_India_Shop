# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/runtime.py
"""What the API and the workers share: profiles, registry, facts, prices, adapters, MCP."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_lc.common.prices import DEFAULT_PRICES_PATH, PriceTable, load_prices
from agent_lc.common.registry import ModelRegistry, load_registry
from agent_lc.parsers import Parser, key_variable, make_parser
from agent_lc.service import BACKEND, CONTRACT_VERSION, __version__
from agent_lc.service.config import Settings
from agent_lc.service.facts import FactsTable, load_facts
from agent_lc.service.profiles import LoadedProfile, ProfileSet
from agent_lc.service.scaffold import NeutralToolLoop
from agent_lc.service.tools.mcp import McpToolProvider

ParserFactory = Callable[[LoadedProfile], Parser]


def price_table_sha256() -> str:
    """sha256 of ``prices.yaml`` (recorded with every priced call)."""
    return hashlib.sha256(DEFAULT_PRICES_PATH.read_bytes()).hexdigest()


@dataclass
class Runtime:
    """Shared, read-only state of one backend process."""

    settings: Settings
    registry: ModelRegistry
    profiles: ProfileSet
    facts: FactsTable
    prices: PriceTable
    price_sha: str
    mcp: McpToolProvider
    parser_factory: ParserFactory | None = None
    backend: str = BACKEND
    backend_version: str = __version__
    engine_class: Any = None  # agent_lc.engine.LangGraphEngine (set by agent_lc.__main__)
    _parsers: dict[str, Parser] = field(default_factory=dict)
    _scaffolds: dict[str, NeutralToolLoop] = field(default_factory=dict)

    @classmethod
    def load(cls, settings: Settings, **overrides: Any) -> Runtime:
        """Load everything from the repo files and the settings."""
        registry = overrides.pop("registry", None) or load_registry()
        profiles = overrides.pop("profiles", None) or ProfileSet.load(registry)
        return cls(
            settings=settings,
            registry=registry,
            profiles=profiles,
            facts=overrides.pop("facts", None) or load_facts(),
            prices=overrides.pop("prices", None) or load_prices(),
            price_sha=price_table_sha256(),
            mcp=overrides.pop("mcp", None)
            or McpToolProvider(settings.mcp_url, settings.mcp_token),
            **overrides,
        )

    def parser(self, loaded: LoadedProfile) -> Parser:
        """The response parser of a profile's provider (checks its key variable once)."""
        model = loaded.profile.model
        if model not in self._parsers:
            if self.parser_factory is not None:
                self._parsers[model] = self.parser_factory(loaded)
            else:
                self._parsers[model] = make_parser(loaded.entry)
        return self._parsers[model]

    def scaffold(self, loaded: LoadedProfile) -> NeutralToolLoop:
        """The scaffold of a profile (its system prompt loaded once)."""
        ref = loaded.profile.scaffold
        if ref not in self._scaffolds:
            self._scaffolds[ref] = NeutralToolLoop(ref)
        return self._scaffolds[ref]

    @staticmethod
    def key_label(loaded: LoadedProfile) -> str:
        """The API key variable the profile spends (the spend cap's key label)."""
        return key_variable(loaded.entry)

    @staticmethod
    def max_calls(loaded: LoadedProfile, run_options: Mapping[str, Any]) -> int:
        """The most model calls one turn can make (the turn's ceiling; key cap reserve basis)."""
        bounds = [loaded.profile.runaway_ceiling_per_turn]
        option = run_options.get("max_model_calls")
        if isinstance(option, int):
            bounds.append(option)
        return min(bounds)

    def manifest(self, loaded: LoadedProfile, environment: Mapping[str, Any]) -> dict[str, Any]:
        """The version manifest of a new session (design 3.10)."""
        p = loaded.profile
        entry = loaded.entry
        facts = self.facts.get(p.model)
        scaffold = self.scaffold(loaded)
        return {
            "backend": self.backend,
            "backend_version": self.backend_version,
            "contract_version": CONTRACT_VERSION,
            "profile_hash": loaded.profile_hash,
            "profile_ref": p.ref,
            "provider": p.provider,
            "model": p.model,
            "model_pinned": bool(entry.fixed_snapshot),
            "registry_hash": self.registry.registry_hash,
            "params_sent": p.params.model_dump(mode="json"),
            "reasoning_replay": p.reasoning_replay,
            "reasoning_default": facts.reasoning_default,
            "reasoning_visibility_expected": (
                facts.reasoning_kind_expected.value
                if facts.reasoning_kind_expected
                else (entry.reasoning_visibility.value if entry.reasoning_visibility else None)
            ),
            "window_tokens": facts.context_window_tokens,
            "scaffold": p.scaffold,
            "system_prompt_sha256": hashlib.sha256(
                scaffold.system_prompt.encode("utf-8")
            ).hexdigest(),
            "price_table_sha256": self.price_sha,
            **environment,
        }
