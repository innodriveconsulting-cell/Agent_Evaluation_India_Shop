import random

import numpy as np
import pytest

from fixtures import index_rows, make_index
from ucp_mcp.index.bm25_index import BM25Index, BM25Params
from ucp_mcp.text.tokenizer import STOPWORDS, TOKENIZER_VERSION, stemmer_version, tokenize


def test_tokenizer_pinned_and_unchanged_from_retrieval():
    # Same golden cases as retrieval/tests/test_determinism.py::test_tokenizer_pinned
    assert TOKENIZER_VERSION == "tok-v1"
    assert stemmer_version() == "PyStemmer==3.1.0:english"
    assert tokenize("Men's Slim-Fit T-Shirts, Printed (XXL) — Kurtas & Sarees") == [
        "men",
        "s",
        "slim",
        "fit",
        "t",
        "shirt",
        "print",
        "xxl",
        "kurta",
        "sare",
    ]
    assert tokenize("ＫＵＲＴＡ") == ["kurta"]
    assert "men" not in STOPWORDS and "s" not in STOPWORDS and "xl" not in STOPWORDS
    assert len(STOPWORDS) == 31


def test_tshirt_one_word_is_a_known_limit():
    assert tokenize("tshirt") == ["tshirt"]
    assert tokenize("t-shirt") == ["t", "shirt"]


def test_build_ignores_input_order():
    docs = [(r.id, r.text()) for r in index_rows()]
    base = BM25Index.build(docs, BM25Params(1.2, 0.75))
    for seed in range(5):
        shuffled = list(docs)
        random.Random(seed).shuffle(shuffled)
        again = BM25Index.build(shuffled, BM25Params(1.2, 0.75))
        assert again.index_hash == base.index_hash
        assert again.vocab == base.vocab


def test_word_order_and_repeats_give_identical_scores():
    index = make_index()
    a = index.scores(index.query_token_ids("blue cotton jeans"))
    b = index.scores(index.query_token_ids("jeans blue cotton"))
    assert np.array_equal(a, b)
    assert a.dtype == np.float64


def test_save_load_round_trip_keeps_hash(tmp_path):
    index = make_index()
    index.save(tmp_path / "idx")
    loaded = BM25Index.load(tmp_path / "idx", BM25Params(1.2, 0.75))
    assert loaded.index_hash == index.index_hash
    assert loaded.vocab == index.vocab
    q = index.query_token_ids("silk saree")
    assert np.array_equal(loaded.scores(q), index.scores(q))


def test_load_refuses_other_parameters(tmp_path):
    make_index().save(tmp_path / "idx")
    with pytest.raises(ValueError, match="k1/b"):
        BM25Index.load(tmp_path / "idx", BM25Params(1.2, 0.0))


def test_parameters_change_the_hash():
    assert make_index(0.75).index_hash != make_index(0.0).index_hash


def test_duplicate_ids_rejected():
    with pytest.raises(ValueError, match="duplicate"):
        BM25Index.build([("A", "x"), ("A", "y")], BM25Params(1.2, 0.75))
