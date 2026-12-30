# ucp-mcp

This is an MCP server with the UCP 2026-08-25 catalog tools `search_catalog`, `lookup_catalog` and `get_product`.
- It reads the frozen catalog `base_schema_v0` from Neon through a read-only role.
- It ranks with deterministic BM25 (k1 = 1.2, b = 0.5).
- It runs in Docker only.

```bash
cp .env.example .env            # then put the ucp_mcp_ro pooled connection string in it
docker compose up --build -d    # http://127.0.0.1:8765/mcp
```


| Path | Contents |
|---|---|
| `src/ucp_mcp/catalog/` | read-only Postgres access and every SQL statement |
| `src/ucp_mcp/text/`, `src/ucp_mcp/index/` | the tok-v1 tokenizer, BM25, and the index artifact and manifest |
| `src/ucp_mcp/retrieval/` | the `Retriever` interface, filters, and BM25 with a source-neutral tie-break |
| `src/ucp_mcp/mapping/` | base_schema_v0 rows to UCP Product/Variant, option selection, the condition hook |
| `src/ucp_mcp/tools/` | the three tools, envelope, cursors, tool definitions |
| `src/ucp_mcp/server/` | startup checks, dispatch and logging, MCP streamable HTTP |
| `src/ucp_mcp/golden/` | golden record/check, review page, seeded sample, MCP client |
| `schemas/ucp-2026-08-25/` | vendored UCP JSON schemas (`scripts/vendor_schemas.py`) |
| `tests/unit/`, `tests/integration/` | tests |
| `scripts/` | schema vendoring |
