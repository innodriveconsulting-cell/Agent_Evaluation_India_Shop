"""The committed agent-contract@2 files are what the code generates (a change is visible)."""

import pytest

from agent_lc.__main__ import CONTRACT_DIR, contract_files


@pytest.mark.parametrize("name", ["openapi.json", "events.schema.json"])
def test_committed_contract_files_match_the_code(name):
    path = CONTRACT_DIR / name
    assert path.exists(), f"{path} is missing: python -m agent_lc export-contract"
    assert path.read_text(encoding="utf-8") == contract_files()[name], (
        f"{name} differs from the code: run python -m agent_lc export-contract and review"
    )


def test_events_schema_has_the_slim_trajectory():
    import json

    schema = json.loads(contract_files()["events.schema.json"])
    assert set(schema["payloads"]) == {
        "session_created",
        "user_message",
        "model_call",
        "tool_call",
        "tool_result",
        "agent_message",
        "error",
        "invocation_end",
    }
    model_call = schema["payloads"]["model_call"]["properties"]
    assert {"raw_request_ref", "raw_response_ref", "tokens", "cost_usd"} <= set(model_call)
    assert "message" not in model_call and "fingerprint" not in model_call
