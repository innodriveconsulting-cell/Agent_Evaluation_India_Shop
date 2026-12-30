import hashlib

from fixtures import CV, catalog_rows, make_index
from ucp_mcp.retrieval.base import Filters
from ucp_mcp.retrieval.bm25 import BM25Retriever, tie_ranks
from ucp_mcp.retrieval.filters import (
    FilterTable,
    category_keys,
    normalize_category,
    parse_filters,
    valid_category_values,
)


def retriever(b: float = 0.75) -> BM25Retriever:
    return BM25Retriever(make_index(b), FilterTable(catalog_rows()), CV)


def tie_order(ids):
    return sorted(ids, key=lambda p: (hashlib.sha256(f"{CV}:{p}".encode()).hexdigest(), p))


def test_ties_use_source_neutral_hash_not_id_prefix():
    ranked = retriever().rank("men cotton t-shirt", Filters())
    tied = [pid for pid, s in ranked if s == ranked[0][1]]
    assert sorted(tied) == ["AZ-1", "AZ-2", "FK-1"]
    assert tied == tie_order(tied)


def test_score_desc_then_tie_rank():
    r = retriever()
    ranks = dict(zip(r._index.ids, tie_ranks(r._index.ids, CV), strict=True))  # noqa: SLF001
    ranked = r.rank("black", Filters())
    keys = [(-s, ranks[p]) for p, s in ranked]
    assert keys == sorted(keys)


def test_browse_orders_by_tie_rank_and_returns_all_matches():
    ranked = retriever().rank("", Filters(categories=("topwear",)))
    assert [p for p, _ in ranked] == tie_order(["AZ-1", "AZ-2", "FK-1"])
    assert all(s == 0.0 for _, s in ranked)


def test_unknown_words_return_nothing_even_with_filters():
    assert retriever().rank("zara", Filters(categories=("t-shirt",))) == []
    assert retriever().rank("the with", Filters(categories=("t-shirt",))) == []


def test_category_filter_accepts_path_type_and_top_level_case_insensitive():
    r = retriever()
    for value in ("Topwear > T-Shirt", "t-shirt", "TOPWEAR", "topwear>t-shirt"):
        ids = {p for p, _ in r.rank("men", Filters(categories=(normalize_category(value),)))}
        assert ids == {"AZ-1", "AZ-2", "FK-1"}, value


def test_price_filter_is_inclusive_on_any_variant():
    r = retriever()
    assert {p for p, _ in r.rank("men", Filters(price_max=99900))} == {"AZ-1", "AZ-2"}
    assert {p for p, _ in r.rank("men", Filters(price_min=99900, price_max=100000))} == {
        "AZ-2",
        "FK-1",
    }
    assert {p for p, _ in r.rank("jeans", Filters(price_min=170000))} == {"FK-2"}


def test_filters_never_reorder():
    r = retriever()
    full = [p for p, _ in r.rank("men", Filters())]
    filtered = [p for p, _ in r.rank("men", Filters(price_max=100000))]
    assert filtered == [p for p in full if p in set(filtered)]


def test_parse_filters_notes():
    f, notes = parse_filters({"price": {"max": 100}, "color": "blue"}, {"currency": "USD"})
    assert not f.has_price
    assert [n.code for n in notes] == ["filter_ignored", "price_filter_ignored"]
    f, notes = parse_filters({"price": {"max": 100}, "categories": [" Saree ", "saree"]}, None)
    assert f.price_max == 100 and f.categories == ("saree",) and notes == []


def test_category_keys_and_valid_values():
    assert category_keys("Topwear > T-Shirt", "T-Shirt") == {
        "topwear > t-shirt",
        "t-shirt",
        "topwear",
    }
    values = valid_category_values(["Topwear > T-Shirt", "Fabric > Fabric"])
    assert values == ["Fabric", "Topwear", "Fabric > Fabric", "Topwear > T-Shirt", "T-Shirt"]
