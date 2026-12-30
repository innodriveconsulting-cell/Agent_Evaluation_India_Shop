"""Rules from docs/retrieval_design.md §5 that code review alone could miss."""

import re
from pathlib import Path

import pytest

from ucp_mcp.catalog import queries
from ucp_mcp.constants import FORBIDDEN_INDEX_SQL

ROOT = Path(__file__).resolve().parents[2]
MAX_LINES = 400
CODE = sorted(p for d in ("src", "tests", "scripts") for p in (ROOT / d).rglob("*.py"))


@pytest.mark.parametrize("path", CODE, ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_file_over_400_lines(path):
    assert len(path.read_text(encoding="utf-8").splitlines()) <= MAX_LINES


@pytest.mark.parametrize("name", sorted(queries.ALL_STATEMENTS))
def test_every_statement_orders_with_c_collation(name):
    text = queries.ALL_STATEMENTS[name]
    order_by = text.upper().rsplit("ORDER BY", 1)
    assert len(order_by) == 2, f"{name} has no ORDER BY"
    assert 'COLLATE "C"' in order_by[1], f'{name}: text sort keys must use COLLATE "C"'


def test_index_sql_reads_no_experiment_data():
    text = queries.INDEX_DOCS
    for forbidden in FORBIDDEN_INDEX_SQL:
        assert forbidden not in text, forbidden


def test_responses_have_no_time_or_randomness():
    pattern = re.compile(r"^\s*(import|from)\s+(random|time|uuid|datetime|secrets)\b", re.M)
    src = ROOT / "src" / "ucp_mcp"
    paths = [p for pkg in ("tools", "mapping", "retrieval") for p in (src / pkg).rglob("*.py")]
    paths += [src / "index" / f for f in ("bm25_index.py", "manifest.py", "artifact.py")]
    paths += [src / "canonical.py", src / "text" / "tokenizer.py"]
    for path in paths:
        assert not pattern.search(path.read_text(encoding="utf-8")), path


def test_provenance_columns_never_selected():
    for column in (
        "source_dataset",
        "source_item_id",
        "source_license",
        "ingest_version",
        "is_synthetic",
        "competing_group_id",
        "crawled_at",
        "source_discount",
    ):
        for name, text in queries.ALL_STATEMENTS.items():
            if name != "ALL_IDS":  # sample stratification only, never in a response
                assert column not in text, (name, column)
