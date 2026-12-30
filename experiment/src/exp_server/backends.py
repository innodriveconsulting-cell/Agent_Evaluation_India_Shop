"""Backends: where each agent stack answers, and which variable holds its caller key.

``backends.yaml`` belongs to the experiment layer, not to a spec, so a spec stays portable.
One backend is one stack (agent-lc plus the ucp-mcp it talks to, over one catalog version);
comparing two catalog versions means two backends in one spec.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from exp_server.spec import NAME_RE


class Backend(BaseModel):
    """One agent stack."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(description="base URL of the agent API, no trailing slash")
    caller_key_env: str = Field(description="environment variable that holds the caller key")
    records_schema: str | None = Field(
        None, description="the backend's database schema, named in reports (e.g. agent_lc_v1)"
    )
    note: str = ""

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"url must start with http:// or https://, got {value!r}")
        return value.rstrip("/")


class BackendsFile(BaseModel):
    """``backends.yaml``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    backends: dict[str, Backend] = Field(min_length=1)

    @field_validator("backends")
    @classmethod
    def _names(cls, value: dict[str, Backend]) -> dict[str, Backend]:
        for name in value:
            if not NAME_RE.match(name):
                raise ValueError(f"backend name must be a lower-case name, got {name!r}")
        return value


def load_backends(path: Path) -> dict[str, Backend]:
    """Read ``backends.yaml`` (raises ``FileNotFoundError``, ``ValueError``)."""
    if not path.is_file():
        raise FileNotFoundError(f"backends file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a backends file is a YAML mapping")
    return BackendsFile.model_validate(data).backends
