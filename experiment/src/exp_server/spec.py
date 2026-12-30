"""The experiment spec (version 1): what to run, written by the researcher.

A spec names the agents (an agent profile ``app@version`` on a backend from
``backends.yaml``), the request set (``name@version`` in ``registry/requests/``), the mode
and the user source, and how many runs per (agent, request). Unknown fields are refused, so
a typo never silently changes an experiment. Checks that need the request set or a backend
(does every request have the turns the mode needs, is the profile loaded) are in
``validate.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NAME_RE: Final = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PROFILE_RE: Final = re.compile(r"^([a-z0-9][a-z0-9_.-]{0,63})@(\d+\.\d+\.\d+)$")
REF_RE: Final = re.compile(r"^([a-z0-9][a-z0-9._-]{0,63})@(\d+\.\d+\.\d+)$")

Mode = Literal["single_turn", "multi_turn"]
UserSource = Literal["scripted", "llm_simulator"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentRef(_Strict):
    """One agent: an agent profile served by one backend (one stack)."""

    profile: str = Field(description="app@version, as /health lists it")
    backend: str = Field(description="a backend name from backends.yaml")

    @field_validator("profile")
    @classmethod
    def _profile(cls, value: str) -> str:
        if not PROFILE_RE.match(value):
            raise ValueError(f"profile must be app@x.y.z, got {value!r}")
        return value

    @field_validator("backend")
    @classmethod
    def _backend(cls, value: str) -> str:
        if not NAME_RE.match(value):
            raise ValueError(f"backend must be a lower-case name, got {value!r}")
        return value

    @property
    def app(self) -> str:
        """The app (agent profile name)."""
        return self.profile.split("@", 1)[0]

    @property
    def version(self) -> str:
        """The profile version."""
        return self.profile.split("@", 1)[1]

    @property
    def key(self) -> str:
        """``<backend>:<app>@<version>``, the agent's key in the registry."""
        return f"{self.backend}:{self.profile}"


class StopRules(_Strict):
    """When the runner gives up."""

    max_infra_failures: int = Field(10, ge=0, description="infra_error attempts in total")
    max_attempts_per_run: int = Field(3, ge=1, le=10, description="sessions tried per run")


class RunOptions(_Strict):
    """Sent with every turn as ``run_options`` (agent-contract@2)."""

    max_model_calls: int | None = Field(None, ge=1, le=100)
    seed: int | None = None


class Spec(_Strict):
    """Experiment spec, version 1."""

    spec_version: Literal[1]
    name: str
    description: str = ""
    mode: Mode
    user_source: UserSource
    requests: str = Field(description="request set name@version in registry/requests/")
    request_ids: list[str] | None = Field(
        None, description="run only these requests of the set (default: all, in file order)"
    )
    agents: list[AgentRef] = Field(min_length=1)
    repeats: int = Field(ge=1, le=1000, description="runs per (agent, request)")
    seed: int = Field(description="seeds the run order")
    concurrency: int = Field(4, ge=1, le=64, description="conversations in flight at once")
    budget_usd: float = Field(gt=0)
    stop_rules: StopRules = StopRules()
    run_options: RunOptions = RunOptions()
    # Reserved for the LLM simulator (later build): persona set and users per request.
    personas: str | None = None
    users_per_request: int | None = Field(None, ge=1, le=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not NAME_RE.match(value):
            raise ValueError(
                f"name must be lower-case letters, digits, '.', '_' or '-': {value!r}"
            )
        return value

    @field_validator("requests", "personas")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        if value is not None and not REF_RE.match(value):
            raise ValueError(f"must be name@x.y.z, got {value!r}")
        return value

    @model_validator(mode="after")
    def _agents_unique(self) -> Spec:
        keys = [a.key for a in self.agents]
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        if dupes:
            raise ValueError(f"agents listed twice: {', '.join(dupes)}")
        if self.request_ids is not None:
            if not self.request_ids:
                raise ValueError("request_ids is empty; leave it out to run every request")
            if len(set(self.request_ids)) != len(self.request_ids):
                raise ValueError("request_ids lists a request twice")
        return self


def load_spec(path: Path) -> Spec:
    """Read and check a spec file (raises ``ValueError`` or pydantic's ``ValidationError``)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a spec is a YAML mapping")
    return Spec.model_validate(data)
