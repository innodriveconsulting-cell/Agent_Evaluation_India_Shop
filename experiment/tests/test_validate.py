from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from exp_server.client import BackendUnavailableError
from exp_server.paths import registry_root
from exp_server.validate import validate

REPO = Path(__file__).resolve().parents[2]

REQUESTS = {
    "request_set_version": 1,
    "name": "t-set",
    "version": "0.1.0",
    "requests": [
        {"id": "q01", "turns": ["one"]},
        {"id": "q02", "turns": ["two"]},
        {"id": "m01", "turns": ["first", "second"]},
    ],
}
SPEC: dict[str, Any] = {
    "spec_version": 1,
    "name": "t-exp",
    "mode": "single_turn",
    "user_source": "scripted",
    "requests": "t-set@0.1.0",
    "request_ids": ["q01", "q02"],
    "agents": [
        {"profile": "haiku@0.2.0", "backend": "env-v0"},
        {"profile": "gpt-5-4@0.1.0", "backend": "env-v0"},
    ],
    "repeats": 5,
    "seed": 1,
    "budget_usd": 2,
}
BACKENDS = {"backends": {"env-v0": {"url": "http://agent:8000", "caller_key_env": "KEY_V0"}}}
HEALTH: dict[str, Any] = {
    "status": "ok",
    "backend": "langchain",
    "backend_version": "agent-lc 0.3.0",
    "contract_version": "agent-contract@2",
    "mcp": {
        "catalog_version": "cv-e414031f1dda",
        "index_hash": "326b",
        "mcp_tools_sha256": "ec26",
    },
    "profiles": [
        {"app": "haiku", "version": "0.1.0", "hash": "prof-h1"},
        {"app": "haiku", "version": "0.2.0", "hash": "prof-h2"},
        {"app": "gpt-5-4", "version": "0.1.0", "hash": "prof-g1"},
    ],
    "queue": {},
}
ENV = {"KEY_V0": "secret"}


def write(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture
def setup(tmp_path: Path) -> dict[str, Path]:
    registry = tmp_path / "registry"
    write(registry / "requests" / "t-set" / "0.1.0.yaml", REQUESTS)
    return {
        "registry": registry,
        "spec": write(tmp_path / "spec.yaml", SPEC),
        "backends": write(tmp_path / "backends.yaml", BACKENDS),
        "tmp": tmp_path,
    }


def run(
    setup: dict[str, Path],
    spec: dict[str, Any] | None = None,
    health: Any = None,
    env: dict[str, str] | None = None,
    offline: bool = False,
):  # noqa: ANN201
    if spec is not None:
        write(setup["spec"], spec)

    def fetch(url: str) -> dict[str, Any]:
        if isinstance(health, Exception):
            raise health
        return HEALTH if health is None else health

    return validate(
        setup["spec"],
        setup["backends"],
        setup["registry"],
        offline=offline,
        fetch=fetch,
        env=ENV if env is None else env,
    )


def test_valid_spec_counts_and_config_id(setup: dict[str, Path]) -> None:
    result = run(setup)
    assert result.ok, result.errors
    assert result.runs == 2 * 2 * 5
    assert result.turns == 20
    assert result.summary().startswith("t-exp: 20 runs = 2 requests x 2 agents x 5 repeats")
    assert [a.profile_hash for a in result.agents] == ["prof-h2", "prof-g1"]
    assert result.config_id is not None and result.config_id.startswith("cfg-")
    assert len(result.config_id) == 20
    assert run(setup).config_id == result.config_id


def test_config_id_changes_with_environment(setup: dict[str, Path]) -> None:
    other = {**HEALTH, "mcp": {**HEALTH["mcp"], "catalog_version": "cv-other"}}
    assert run(setup).config_id != run(setup, health=other).config_id


def test_config_id_changes_with_request_set_bytes(setup: dict[str, Path]) -> None:
    before = run(setup).config_id
    path = setup["registry"] / "requests" / "t-set" / "0.1.0.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    assert run(setup).config_id != before


def test_request_set_hash_ignores_line_endings(setup: dict[str, Path]) -> None:
    path = setup["registry"] / "requests" / "t-set" / "0.1.0.yaml"
    text = yaml.safe_dump(REQUESTS, sort_keys=False).encode("utf-8")
    path.write_bytes(text)
    lf = run(setup).config_id
    path.write_bytes(text.replace(b"\n", b"\r\n"))
    assert b"\r\n" in path.read_bytes()
    assert run(setup).config_id == lf


def test_offline_skips_backends_and_has_no_config_id(setup: dict[str, Path]) -> None:
    result = run(setup, health=BackendUnavailableError("down"), offline=True)
    assert result.ok, result.errors
    assert result.config_id is None
    assert any("offline" in n for n in result.notes)


def test_unknown_field_is_refused(setup: dict[str, Path]) -> None:
    result = run(setup, spec={**SPEC, "repeat": 3})
    assert not result.ok
    assert any("repeat" in e for e in result.errors)


def test_bad_profile_form(setup: dict[str, Path]) -> None:
    spec = {**SPEC, "agents": [{"profile": "haiku", "backend": "env-v0"}]}
    assert any("app@x.y.z" in e for e in run(setup, spec=spec).errors)


def test_duplicate_agent(setup: dict[str, Path]) -> None:
    spec = {**SPEC, "agents": [SPEC["agents"][0], SPEC["agents"][0]]}
    assert any("listed twice" in e for e in run(setup, spec=spec).errors)


def test_single_turn_refuses_multi_turn_requests(setup: dict[str, Path]) -> None:
    result = run(setup, spec={**SPEC, "request_ids": None})
    assert any("m01 (2 turns)" in e for e in result.errors)


def test_multi_turn_needs_two_turns(setup: dict[str, Path]) -> None:
    result = run(setup, spec={**SPEC, "mode": "multi_turn", "request_ids": None})
    assert any("these have 1: q01, q02" in e for e in result.errors)
    ok = run(setup, spec={**SPEC, "mode": "multi_turn", "request_ids": ["m01"]})
    assert ok.ok, ok.errors
    assert ok.turns == 2 * 5 * 2


def test_unknown_request_id(setup: dict[str, Path]) -> None:
    result = run(setup, spec={**SPEC, "request_ids": ["q01", "zz"]})
    assert any("request_ids not in t-set@0.1.0: zz" in e for e in result.errors)


def test_missing_request_set(setup: dict[str, Path]) -> None:
    result = run(setup, spec={**SPEC, "requests": "nope@0.1.0"})
    assert any("nope@0.1.0 not found" in e for e in result.errors)


def test_request_set_name_must_match_file(setup: dict[str, Path]) -> None:
    write(setup["registry"] / "requests" / "t-set" / "0.2.0.yaml", REQUESTS)
    result = run(setup, spec={**SPEC, "requests": "t-set@0.2.0"})
    assert any("the file says t-set@0.1.0" in e for e in result.errors)


def test_request_set_checks(setup: dict[str, Path]) -> None:
    bad = {**REQUESTS, "requests": [{"id": "q01", "turns": ["a"]}, {"id": "q01", "turns": [" "]}]}
    write(setup["registry"] / "requests" / "t-set" / "0.1.0.yaml", bad)
    errors = run(setup).errors
    assert any("turn 1 is empty" in e for e in errors)


def test_llm_simulator_is_reserved(setup: dict[str, Path]) -> None:
    spec = {**SPEC, "user_source": "llm_simulator", "personas": "p@0.1.0", "users_per_request": 3}
    assert any("reserved for a later build" in e for e in run(setup, spec=spec).errors)
    spec = {**SPEC, "users_per_request": 3}
    assert any("for user_source llm_simulator" in e for e in run(setup, spec=spec).errors)


def test_unknown_backend(setup: dict[str, Path]) -> None:
    spec = {**SPEC, "agents": [{"profile": "haiku@0.2.0", "backend": "env-v9"}]}
    assert any("backends not in backends.yaml: env-v9" in e for e in run(setup, spec=spec).errors)


def test_caller_key_variable_missing(setup: dict[str, Path]) -> None:
    errors = run(setup, env={}).errors
    assert any("KEY_V0 is not set" in e for e in errors)
    assert not any("secret" in e for e in errors)


def test_backend_down(setup: dict[str, Path]) -> None:
    errors = run(setup, health=BackendUnavailableError("connection refused")).errors
    assert any("not reachable" in e for e in errors)


def test_backend_not_ok_or_wrong_contract(setup: dict[str, Path]) -> None:
    sick = {**HEALTH, "status": "degraded", "contract_version": "agent-contract@1", "mcp": {}}
    errors = run(setup, health=sick).errors
    assert any("status is 'degraded'" in e for e in errors)
    assert any("agent-contract@1 is not supported" in e for e in errors)
    assert any("no catalog version" in e for e in errors)


def test_profile_must_be_current_version(setup: dict[str, Path]) -> None:
    spec = {**SPEC, "agents": [{"profile": "haiku@0.1.0", "backend": "env-v0"}]}
    errors = run(setup, spec=spec).errors
    assert any("new sessions start on haiku@0.2.0" in e for e in errors)


def test_profile_not_loaded(setup: dict[str, Path]) -> None:
    spec = {
        **SPEC,
        "agents": [
            {"profile": "haiku@0.9.0", "backend": "env-v0"},
            {"profile": "kimi-k3@0.2.0", "backend": "env-v0"},
        ],
    }
    errors = run(setup, spec=spec).errors
    assert any("version 0.9.0 is not loaded (loaded: 0.1.0, 0.2.0)" in e for e in errors)
    assert any("no app kimi-k3" in e for e in errors)


def test_two_backends_note_catalog_versions(setup: dict[str, Path]) -> None:
    write(
        setup["backends"],
        {
            "backends": {
                "env-v0": {"url": "http://a:8000", "caller_key_env": "KEY_V0"},
                "env-v1": {"url": "http://b:8000", "caller_key_env": "KEY_V0"},
            }
        },
    )
    spec = {
        **SPEC,
        "agents": [
            {"profile": "haiku@0.2.0", "backend": "env-v0"},
            {"profile": "haiku@0.2.0", "backend": "env-v1"},
        ],
    }
    v1 = {**HEALTH, "mcp": {**HEALTH["mcp"], "catalog_version": "cv-v1"}}

    def fetch(url: str) -> dict[str, Any]:
        return v1 if url == "http://b:8000" else HEALTH

    write(setup["spec"], spec)
    result = validate(setup["spec"], setup["backends"], setup["registry"], fetch=fetch, env=ENV)
    assert result.ok, result.errors
    assert any("env-v0 cv-e414031f1dda, env-v1 cv-v1" in n for n in result.notes)


def test_shipped_examples_validate_offline() -> None:
    result = validate(
        REPO / "experiments" / "format-example.yaml",
        REPO / "experiment" / "backends.yaml",
        registry_root(),
        offline=True,
    )
    assert result.ok, result.errors
    assert result.runs == 2 * 2 * 2
