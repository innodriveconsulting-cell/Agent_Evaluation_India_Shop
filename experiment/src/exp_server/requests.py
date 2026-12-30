"""Request sets (version 1): the user requests an experiment sends, written by the researcher.

A request set is ``registry/requests/<name>/<version>.yaml``. Each request has an id and the
user's messages in order (``turns``): one for a single-turn experiment, two or more for a
scripted multi-turn one, where turn n is sent after the agent's reply to turn n-1. ``meta``
is free data the researcher wants carried into the run list (for example a product type);
the layer never reads it. A file is never edited once an experiment has used it: a change is
a new version. Its sha256 (of the bytes with LF line endings) is recorded with the experiment.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from exp_server.spec import REF_RE

REQUEST_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")


class UserRequest(BaseModel):
    """One user request: its messages in the order they are sent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    turns: list[str] = Field(min_length=1)
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not REQUEST_ID_RE.match(value):
            raise ValueError(f"request id must be letters, digits, '.', '_' or '-': {value!r}")
        return value

    @field_validator("turns")
    @classmethod
    def _turns(cls, value: list[str]) -> list[str]:
        for n, text in enumerate(value, start=1):
            if not text.strip():
                raise ValueError(f"turn {n} is empty")
        return value


class RequestSet(BaseModel):
    """A request set file, version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_set_version: Literal[1]
    name: str
    version: str
    description: str = ""
    requests: list[UserRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique(self) -> RequestSet:
        ids = [r.id for r in self.requests]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"request ids used twice: {', '.join(dupes)}")
        return self

    def by_id(self) -> dict[str, UserRequest]:
        """The requests by id."""
        return {r.id: r for r in self.requests}


@dataclass(frozen=True)
class LoadedRequestSet:
    """A request set with where it came from and the sha256 of its bytes."""

    ref: str
    path: Path
    sha256: str
    data: RequestSet


def request_set_path(ref: str, registry: Path) -> Path:
    """``registry/requests/<name>/<version>.yaml`` for ``name@version``."""
    match = REF_RE.match(ref)
    if not match:
        raise ValueError(f"request set must be name@x.y.z, got {ref!r}")
    name, version = match.groups()
    return registry / "requests" / name / f"{version}.yaml"


def load_request_set(ref: str, registry: Path) -> LoadedRequestSet:
    """Read and check a request set (raises ``FileNotFoundError``, ``ValueError``)."""
    path = request_set_path(ref, registry)
    if not path.is_file():
        raise FileNotFoundError(f"request set {ref} not found at {path}")
    # LF line endings before hashing: a Windows checkout (CRLF) gives the same sha256.
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    data = yaml.safe_load(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: a request set is a YAML mapping")
    parsed = RequestSet.model_validate(data)
    if f"{parsed.name}@{parsed.version}" != ref:
        raise ValueError(
            f"{path}: the file says {parsed.name}@{parsed.version}, the spec asks for {ref}"
        )
    return LoadedRequestSet(
        ref=ref, path=path, sha256=hashlib.sha256(raw).hexdigest(), data=parsed
    )
