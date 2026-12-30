# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# agent/src/agent_server/settings.py
"""The model settings policy (``registry/model_settings.yaml``), checked on current profiles.

Open-weight models: Chat Completions, the policy's temperature, top_p (in ``params.extra``)
and output budget, their reasoning sent back (``reasoning_replay``), no refused parameter.
Closed models: no sampling parameter at all (provider defaults); their LangChain classes send
reasoning back themselves. The registry's output cap must not be below the policy's budget,
or the model class would silently send less than the profile records.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

from pydantic import BaseModel, ConfigDict

from agent_lc.common.paths import registry_root
from agent_lc.common.registry import AdapterKind
from agent_lc.common.yaml_io import load_mapping

if TYPE_CHECKING:
    from agent_lc.service.profiles import LoadedProfile

SETTINGS_PATH: Final = registry_root() / "model_settings.yaml"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OpenRules(_Strict):
    """What every open-weight model's current profile must set."""

    providers: tuple[str, ...]
    api: Literal["chat_completions"]
    temperature: float
    top_p: float
    max_output_tokens: int
    reasoning_replay: bool
    refused_params: tuple[str, ...] = ()


class ClosedRules(_Strict):
    """What a closed model's current profile must leave to the provider."""

    providers: tuple[str, ...]
    refused_params: tuple[str, ...]
    max_output_tokens: int | None = None


class SettingsPolicy(_Strict):
    """The policy file."""

    version: int
    open: OpenRules
    closed: ClosedRules

    @classmethod
    def load(cls, path: Path = SETTINGS_PATH) -> SettingsPolicy:
        """Read and validate the policy file."""
        return cls.model_validate(load_mapping(path))

    def problems(self, loaded: LoadedProfile) -> list[str]:
        """Why a profile does not follow the policy (empty when it does)."""
        p = loaded.profile
        params = p.params
        sent = {k for k, v in params.extra.items() if v is not None}
        if params.temperature is not None:
            sent.add("temperature")
        if p.provider in self.closed.providers:
            closed = [
                f"{k} is set; closed models run at the provider default"
                for k in sorted(sent & set(self.closed.refused_params))
            ]
            budget = self.closed.max_output_tokens
            if budget is not None and params.max_output_tokens != budget:
                closed.append(f"max_output_tokens must be {budget}")
            if p.reasoning_replay:
                closed.append("reasoning_replay is for Chat Completions (open models) only")
            return closed
        if p.provider not in self.open.providers:
            return [f"provider {p.provider!r} is in neither list of model_settings.yaml"]
        o = self.open
        out: list[str] = []
        entry = loaded.entry
        if entry.adapter is not AdapterKind.OPENAI_COMPATIBLE:
            out.append("open models use Chat Completions (an openai_compatible registry entry)")
        if params.temperature != o.temperature:
            out.append(f"temperature must be {o.temperature}")
        if params.extra.get("top_p") != o.top_p:
            out.append(f"params.extra.top_p must be {o.top_p}")
        if params.max_output_tokens != o.max_output_tokens:
            out.append(f"max_output_tokens must be {o.max_output_tokens}")
        cap = entry.max_output_tokens
        if cap is not None and cap < o.max_output_tokens:
            out.append(f"the registry caps output at {cap}, below {o.max_output_tokens}")
        if p.reasoning_replay != o.reasoning_replay:
            out.append(f"reasoning_replay must be {str(o.reasoning_replay).lower()}")
        out += [f"{k} is refused for open models" for k in sorted(sent & set(o.refused_params))]
        return out
