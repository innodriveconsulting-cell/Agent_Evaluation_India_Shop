"""Secret redaction in every log path, generic tool errors, TLS mode check, bearer token."""

import json
import logging

import mcp_types as types
import pytest
from mcp.shared.exceptions import MCPError
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from fixtures import args, catalog_rows, make_context
from ucp_mcp import logging_setup
from ucp_mcp.config import Settings, tls_mode
from ucp_mcp.logging_setup import RedactingFormatter, redact, set_secret
from ucp_mcp.retrieval.filters import FilterTable, valid_category_values
from ucp_mcp.server import runtime as runtime_module
from ucp_mcp.server.app import INTERNAL_ERROR_MESSAGE, BearerTokenMiddleware, build_server
from ucp_mcp.server.runtime import Runtime
from ucp_mcp.tools.definitions import all_definitions

NEON = (
    "postgresql://ucp_mcp_ro:npg_AbC123xyz@ep-x-pooler.eu-central-1.aws.neon.tech/neondb"
    "?sslmode=require&channel_binding=require"
)


@pytest.mark.parametrize(
    ("secret", "text"),
    [
        (NEON, "FATAL: password npg_AbC123xyz rejected"),
        (NEON, f"could not connect: {NEON}"),
        ("postgresql://u:p%40ss%2Fw0rd@h/db", "libpq saw p@ss/w0rd and p%40ss%2Fw0rd"),
        ("postgresql://u:pa@ss@h/db", "leak pa@ss here"),
        ("host=h user=u password=s3cretPW dbname=d", "conninfo password=s3cretPW failed"),
        ("host=h password='se cret' dbname=d", "conninfo password='se cret' failed"),
        ("postgresql://u@h/db?password=s3cretPW&sslmode=require", "leak s3cretPW"),
    ],
)
def test_redact_masks_every_password_form(secret, text):
    out = redact(text, secret)
    for password in (
        "npg_AbC123xyz",
        "p@ss/w0rd",
        "p%40ss%2Fw0rd",
        "pa@ss",
        "s3cretPW",
        "se cret",
    ):
        assert password not in out, out
    assert secret not in out


def test_redact_masks_urls_and_keywords_without_a_known_secret():
    text = "tried postgres://alice:hunter2@db.example/x then password=hunter3 and PASSWORD='h 4'"
    out = redact(text)
    assert "hunter2" not in out and "hunter3" not in out and "h 4" not in out
    assert "alice" in out and "db.example" in out


def test_redact_keeps_text_without_secrets():
    assert redact("nothing to see", NEON) == "nothing to see"
    assert redact("x", "") == "x"


def test_formatter_redacts_library_records_and_tracebacks():
    set_secret(NEON)
    try:
        formatter = RedactingFormatter()
        record = logging.LogRecord(
            "mcp.server", logging.ERROR, __file__, 1, "boom %s", (NEON,), None
        )
        try:
            raise RuntimeError(f"connect failed: {NEON}")
        except RuntimeError:
            import sys

            record.exc_info = sys.exc_info()
        line = formatter.format(record)
        payload = json.loads(line)
        assert payload["event"] == "log" and payload["logger"] == "mcp.server"
        assert "npg_AbC123xyz" not in line and NEON not in line
        assert "<password>" in line or "<DATABASE_URL>" in line
        own = logging.LogRecord(
            logging_setup.LOGGER_NAME, logging.INFO, __file__, 1, '{"event": "x"}', None, None
        )
        assert formatter.format(own) == '{"event": "x"}'
    finally:
        set_secret("")


def make_runtime():
    table = FilterTable(catalog_rows())
    definitions = all_definitions(valid_category_values(table.research_values))
    return Runtime(Settings(database_url=NEON), None, make_context(), definitions, {})


async def _call(server, name, arguments):
    entry = server.get_request_handler("tools/call")
    return await entry.handler(None, types.CallToolRequestParams(name=name, arguments=arguments))


def test_tool_error_reaches_the_client_as_a_fixed_message(monkeypatch):
    """An unexpected failure must never carry driver text, host or role to the model."""
    import anyio

    runtime = make_runtime()
    logged = []
    monkeypatch.setattr(runtime_module, "log_event", lambda e, **f: logged.append((e, f)))
    monkeypatch.setattr(
        "ucp_mcp.server.app.log_event", lambda e, **f: logged.append((e, f)), raising=True
    )

    def boom(*_a, **_k):
        raise RuntimeError(f"connection to server at ep-x-pooler failed for {NEON}")

    monkeypatch.setattr("ucp_mcp.server.app.execute", boom)

    class FakeDb:
        def redact(self, text):
            return redact(text, NEON)

    runtime = Runtime(runtime.settings, FakeDb(), runtime.context, runtime.definitions, {})
    server = build_server(runtime)
    with pytest.raises(MCPError) as info:
        anyio.run(_call, server, "search_catalog", args({"query": "shirt"}))
    assert info.value.error.code == types.INTERNAL_ERROR
    assert info.value.error.message == INTERNAL_ERROR_MESSAGE
    assert "ep-x-pooler" not in str(info.value.error) and "npg_" not in str(info.value.error)
    event, fields = next(x for x in logged if x[0] == "tool_error")
    assert "npg_AbC123xyz" not in fields["error"] and "<DATABASE_URL>" in fields["error"]


def test_invalid_params_still_reach_the_client_with_detail():
    import anyio

    server = build_server(make_runtime())
    with pytest.raises(MCPError) as info:
        anyio.run(_call, server, "search_catalog", {"meta": {}, "catalog": {}})
    assert info.value.error.code == types.INVALID_PARAMS


def test_misplaced_top_level_argument_is_rejected():
    """``filters`` next to ``catalog`` (seen from Sarvam in P7) is an error, not ignored."""
    import anyio

    server = build_server(make_runtime())
    arguments = args({"query": "shirt"})
    arguments["filters"] = {"categories": ["T-Shirt"]}
    with pytest.raises(MCPError) as info:
        anyio.run(_call, server, "search_catalog", arguments)
    assert info.value.error.code == types.INVALID_PARAMS
    assert "filters" in info.value.error.message


@pytest.mark.parametrize(
    ("url", "mode"),
    [
        (NEON, "require"),
        ("postgresql://u:p@h/db?sslmode=verify-full&sslrootcert=system", "verify-full"),
        ("postgresql://u:p@h/db", "prefer"),
        ("host=h sslmode=verify-ca", "verify-ca"),
        ("host=h", "prefer"),
    ],
)
def test_tls_mode(url, mode):
    assert tls_mode(url) == mode
    assert Settings(database_url=url).tls_mode == mode


def test_settings_never_print_secrets():
    text = repr(Settings(database_url=NEON, token="tok-123"))
    assert NEON not in text and "tok-123" not in text


def test_bearer_token_middleware():
    async def app(scope, receive, send):
        await JSONResponse({"ok": True})(scope, receive, send)

    client = TestClient(BearerTokenMiddleware(app, token="s3cret"))
    assert client.get("/healthz").status_code == 200
    assert client.post("/mcp").status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_settings_read_token_and_cues_file():
    env = {"DATABASE_URL": NEON, "UCP_MCP_TOKEN": " tok ", "UCP_CUES_FILE": "c.json"}
    settings = Settings.from_env(env)
    assert settings.token == "tok" and str(settings.cues_file) == "c.json"
    assert Settings.from_env({"DATABASE_URL": NEON}).cues_file is None
