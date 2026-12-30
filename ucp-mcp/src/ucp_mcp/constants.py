"""Fixed values shared across the server. Changing any of these changes responses."""

from __future__ import annotations

from typing import Final

UCP_VERSION: Final = "2026-08-25"
CAP_SEARCH: Final = "dev.ucp.shopping.catalog.search"
CAP_LOOKUP: Final = "dev.ucp.shopping.catalog.lookup"

TOOL_SEARCH: Final = "search_catalog"
TOOL_LOOKUP: Final = "lookup_catalog"
TOOL_GET_PRODUCT: Final = "get_product"
TOOL_NAMES: Final = (TOOL_GET_PRODUCT, TOOL_LOOKUP, TOOL_SEARCH)

# HTTP header carrying the harness session id (<run_id>-a<attempt>). Optional; never shown
# to the agent. Used for logging exposures per session and choosing the condition.
SESSION_HEADER: Final = "x-session-id"
CUE_HEADER: Final = "x-session-cue"  # the cue of the session's condition (harness-chosen)
TARGET_HEADER: Final = "x-session-target"  # the product id the cue is applied to
# Neutral agent profile URL that clients put in meta["ucp-agent"].profile (not fetched).
AGENT_PROFILE_URL: Final = "https://agent.example/profiles/shopper.json"

DB_SCHEMA: Final = "base_schema_v0"
CATALOG_VERSION: Final = "cv-e414031f1dda"
RESEARCH_TAXONOMY: Final = "research-v1"
# Label shown to agents for RESEARCH_TAXONOMY categories. Responses never contain words
# that signal a study ("research", "experiment", "test", "replay"); decided 2026-10-20.
SHOWN_TAXONOMY: Final = "store-v1"
CURRENCY: Final = "INR"

DEFAULT_PAGE_SIZE: Final = 10
MAX_PAGE_SIZE: Final = 50
MAX_LOOKUP_IDS: Final = 50

# Shown where the catalog has no availability (Myntra and Amazon). Not stored in the DB;
# experiment conditions replace it later (docs/retrieval_design.md, A11).
AVAILABILITY_DEFAULT: Final = {"available": True}

# Product metadata shown to the agent. Provenance (source dataset, ids, licence, crawl date,
# source discount) is never selected from the DB (docs/retrieval_design.md, A9).
METADATA_COLUMNS: Final = (
    ("brand", "metadata.brand"),
    ("material", "metadata.material"),
    ("product_type", "metadata.product_type"),
    ("gender", "metadata.gender"),
)

# Index document fields, in document order, and the base_schema_v0 source of each.
INDEX_FIELDS: Final = (
    ("title", 'products."title"'),
    ("brand", 'products."metadata.brand"'),
    ("category", "product_categories.\"value\" (taxonomy 'research-v1')"),
    ("material", 'products."metadata.material"'),
    ("color", "variant_options.\"label\" (name 'Color')"),
    ("size", "variant_options.\"label\" (name 'Size')"),
    ("gender", 'products."metadata.gender"'),
    ("description", 'products."description.plain"'),
)
INDEX_FIELD_NAMES: Final = tuple(name for name, _ in INDEX_FIELDS)

# Experiment-sensitive data. None of it may be indexed (asserted below and in the repo-rule
# test, which scans the index SQL for these column and table names).
EXPERIMENT_FIELDS: Final = (
    "price",
    "list_price",
    "rating",
    "review_count",
    "availability",
    "messages",
)
FORBIDDEN_INDEX_SQL: Final = (
    '"price.amount"',
    '"list_price.amount"',
    '"rating.value"',
    '"rating.count"',
    '"availability.available"',
    '"availability.status"',
    "messages",
    "eligibility_rules",
    "factors",
    "experiments",
    "conditions",
    "assignments",
    "change_log",
)

assert not set(INDEX_FIELD_NAMES) & set(EXPERIMENT_FIELDS), "experiment fields must not be indexed"

BM25_METHOD: Final = "lucene"
BM25_DTYPE: Final = "float64"
BM25_INT_DTYPE: Final = "int64"
