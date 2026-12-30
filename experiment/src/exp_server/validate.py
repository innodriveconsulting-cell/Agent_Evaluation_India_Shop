"""Checks before an experiment starts: refuse when anything the experiment type needs is missing.

Offline checks (files only): the spec, the request set, the turns each request has for the
mode, the backends named. Online checks (each backend's ``GET /health``): the caller key
variable is set, the backend is up and speaks a supported contract, the tool server answers
with a catalog version, and each agent's profile is the version the backend uses for new
sessions (a session always starts on the app's current version, so an older version cannot
be run). Every problem is reported, not only the first.

Not checkable without a model call: a spend cap and a verified price for each agent's key
(the backend refuses the first turn with ``409 no_key_cap`` or ``no_price``; the runner then
stops that agent).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from exp_server import SUPPORTED_CONTRACTS
from exp_server.backends import Backend, load_backends
from exp_server.client import BackendUnavailableError, fetch_health
from exp_server.requests import LoadedRequestSet, UserRequest, load_request_set
from exp_server.spec import Spec, load_spec

HealthFetcher = Callable[[str], dict[str, Any]]


@dataclass(frozen=True)
class BackendCheck:
    """What one backend reported in ``/health``."""

    name: str
    url: str
    caller_key_env: str
    records_schema: str | None
    contract_version: str
    backend_version: str
    catalog_version: str | None
    index_hash: str | None
    mcp_tools_sha256: str | None
    health: dict[str, Any]


@dataclass(frozen=True)
class AgentCheck:
    """One agent of the spec, with the profile hash its backend reports."""

    key: str
    backend: str
    app: str
    version: str
    profile_hash: str


@dataclass
class Validation:
    """The outcome of ``validate``: errors refuse the start, notes are for the reader."""

    spec_path: Path
    online: bool
    spec: Spec | None = None
    request_set: LoadedRequestSet | None = None
    requests: list[UserRequest] = field(default_factory=list)
    backends: dict[str, BackendCheck] = field(default_factory=dict)
    agents: list[AgentCheck] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """No errors."""
        return not self.errors

    @property
    def runs(self) -> int:
        """Runs the experiment expands to: agents x requests x repeats."""
        if self.spec is None:
            return 0
        return len(self.spec.agents) * len(self.requests) * self.spec.repeats

    @property
    def turns(self) -> int:
        """User messages sent in total (every run sends all turns of its request)."""
        if self.spec is None:
            return 0
        per_agent = sum(len(r.turns) for r in self.requests) * self.spec.repeats
        return per_agent * len(self.spec.agents)

    @property
    def config_id(self) -> str | None:
        """``cfg-`` + 16 hex of sha256 over the spec, request set and environment.

        Only for a valid, online check: it covers each agent's profile hash and each
        backend's versions (contract, backend, catalog, index, tools), so the same files run
        against a changed environment are a different experiment.
        """
        if not (self.ok and self.online and self.spec and self.request_set):
            return None
        material = {
            "spec": self.spec.model_dump(mode="json"),
            "request_set": {"ref": self.request_set.ref, "sha256": self.request_set.sha256},
            "agents": sorted(
                ({"key": a.key, "profile_hash": a.profile_hash} for a in self.agents),
                key=lambda a: a["key"],
            ),
            "backends": sorted(
                (
                    {
                        "name": b.name,
                        "contract_version": b.contract_version,
                        "backend_version": b.backend_version,
                        "catalog_version": b.catalog_version,
                        "index_hash": b.index_hash,
                        "mcp_tools_sha256": b.mcp_tools_sha256,
                    }
                    for b in self.backends.values()
                ),
                key=lambda b: str(b["name"]),
            ),
        }
        canonical = json.dumps(material, sort_keys=True, separators=(",", ":"))
        return "cfg-" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

    def summary(self) -> str:
        """One line: what the experiment runs."""
        if self.spec is None:
            return "no valid spec"
        s = self.spec
        return (
            f"{s.name}: {run_count(self.runs, len(self.requests), len(s.agents), s.repeats)} "
            f"({s.mode}, {s.user_source}); {plural(self.turns, 'user message')} in total"
        )


def plural(n: int, word: str) -> str:
    """``1 run``, ``2 runs``."""
    return f"{n} {word}{'' if n == 1 else 's'}"


def run_count(runs: int, requests: int, agents: int, repeats: int) -> str:
    """``8 runs = 2 requests x 2 agents x 2 repeats``."""
    return (
        f"{plural(runs, 'run')} = {plural(requests, 'request')} x {plural(agents, 'agent')} x "
        f"{plural(repeats, 'repeat')}"
    )


def _pydantic_errors(where: str, exc: ValidationError) -> list[str]:
    out = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(top level)"
        out.append(f"{where}: {loc}: {err['msg']}")
    return out


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


def _check_files(result: Validation, registry: Path) -> None:
    try:
        spec = load_spec(result.spec_path)
    except ValidationError as exc:
        result.errors.extend(_pydantic_errors(f"spec {result.spec_path.name}", exc))
        return
    except (OSError, ValueError) as exc:
        result.errors.append(f"spec: {exc}")
        return
    result.spec = spec

    if spec.user_source == "llm_simulator":
        result.errors.append(
            "user_source llm_simulator is reserved for a later build (personas, users per "
            "request); use scripted"
        )
    elif spec.personas is not None or spec.users_per_request is not None:
        result.errors.append("personas and users_per_request are for user_source llm_simulator")

    try:
        loaded = load_request_set(spec.requests, registry)
    except ValidationError as exc:
        result.errors.extend(_pydantic_errors(f"request set {spec.requests}", exc))
        return
    except (OSError, ValueError) as exc:
        result.errors.append(f"request set: {exc}")
        return
    result.request_set = loaded

    by_id = loaded.data.by_id()
    if spec.request_ids is None:
        result.requests = list(loaded.data.requests)
    else:
        unknown = [i for i in spec.request_ids if i not in by_id]
        if unknown:
            result.errors.append(f"request_ids not in {spec.requests}: {', '.join(unknown)}")
        result.requests = [by_id[i] for i in spec.request_ids if i in by_id]

    if spec.mode == "single_turn":
        wrong = [f"{r.id} ({len(r.turns)} turns)" for r in result.requests if len(r.turns) != 1]
        if wrong:
            result.errors.append(
                "single_turn sends one message per run; these requests have more: "
                + ", ".join(wrong)
                + " (use mode multi_turn, or request_ids to leave them out)"
            )
    else:
        short = [r.id for r in result.requests if len(r.turns) < 2]
        if short:
            result.errors.append(
                "multi_turn with scripted users needs at least 2 turns per request; "
                "these have 1: " + ", ".join(short)
            )


def _check_backends(
    result: Validation,
    spec: Spec,
    backends: Mapping[str, Backend],
    fetch: HealthFetcher,
    env: Mapping[str, str],
) -> None:
    used = sorted({a.backend for a in spec.agents})
    for name in used:
        backend = backends[name]
        if not env.get(backend.caller_key_env, "").strip():
            result.errors.append(
                f"backend {name}: the caller key variable {backend.caller_key_env} is not set"
            )
        try:
            health = fetch(backend.url)
        except BackendUnavailableError as exc:
            result.errors.append(f"backend {name}: not reachable ({exc})")
            continue
        status = health.get("status")
        contract = str(health.get("contract_version", ""))
        raw_mcp = health.get("mcp")
        mcp: dict[str, Any] = raw_mcp if isinstance(raw_mcp, dict) else {}
        if status != "ok":
            result.errors.append(f"backend {name}: /health status is {status!r}, not 'ok'")
        if contract not in SUPPORTED_CONTRACTS:
            result.errors.append(
                f"backend {name}: contract {contract or '(none)'} is not supported "
                f"({', '.join(sorted(SUPPORTED_CONTRACTS))})"
            )
        if not mcp.get("catalog_version"):
            result.errors.append(f"backend {name}: the tool server reported no catalog version")
        result.backends[name] = BackendCheck(
            name=name,
            url=backend.url,
            caller_key_env=backend.caller_key_env,
            records_schema=backend.records_schema,
            contract_version=contract,
            backend_version=str(health.get("backend_version", "")),
            catalog_version=mcp.get("catalog_version"),
            index_hash=mcp.get("index_hash"),
            mcp_tools_sha256=mcp.get("mcp_tools_sha256"),
            health=health,
        )

        loaded: dict[str, dict[str, str]] = {}
        for p in health.get("profiles", []):
            loaded.setdefault(str(p.get("app")), {})[str(p.get("version"))] = str(p.get("hash"))
        for agent in (a for a in spec.agents if a.backend == name):
            versions = loaded.get(agent.app)
            if not versions:
                result.errors.append(f"agent {agent.key}: the backend has no app {agent.app}")
                continue
            current = max(versions, key=_version_key)
            if agent.version not in versions:
                result.errors.append(
                    f"agent {agent.key}: version {agent.version} is not loaded "
                    f"(loaded: {', '.join(sorted(versions, key=_version_key))})"
                )
            elif agent.version != current:
                result.errors.append(
                    f"agent {agent.key}: new sessions start on {agent.app}@{current}, the "
                    f"app's current version; {agent.version} cannot be run (name {current})"
                )
            else:
                result.agents.append(
                    AgentCheck(
                        key=agent.key,
                        backend=name,
                        app=agent.app,
                        version=agent.version,
                        profile_hash=versions[agent.version],
                    )
                )

    catalogs = {b.name: b.catalog_version for b in result.backends.values()}
    if len(catalogs) > 1:
        result.notes.append(
            "catalog versions per backend: "
            + ", ".join(f"{n} {v}" for n, v in sorted(catalogs.items()))
        )


def validate(
    spec_path: Path,
    backends_path: Path,
    registry: Path,
    *,
    offline: bool = False,
    fetch: HealthFetcher = fetch_health,
    env: Mapping[str, str] | None = None,
) -> Validation:
    """Check a spec before it starts; see the module docstring for what is checked."""
    result = Validation(spec_path=spec_path, online=not offline)
    _check_files(result, registry)
    spec = result.spec
    if spec is None:
        return result

    try:
        backends = load_backends(backends_path)
    except ValidationError as exc:
        result.errors.extend(_pydantic_errors(f"backends {backends_path.name}", exc))
        return result
    except (OSError, ValueError) as exc:
        result.errors.append(f"backends: {exc}")
        return result
    missing = sorted({a.backend for a in spec.agents} - backends.keys())
    if missing:
        result.errors.append(
            f"backends not in {backends_path.name}: {', '.join(missing)} "
            f"(known: {', '.join(sorted(backends))})"
        )
        return result

    if offline:
        result.notes.append("offline: backends, profiles and the catalog were not checked")
    else:
        _check_backends(result, spec, backends, fetch, os.environ if env is None else env)
    result.notes.append(
        "spend cap and price per key are checked by the backend at the first turn "
        "(409 no_key_cap / no_price stops that agent)"
    )
    return result
