"""Deterministic BM25 index (bm25s backend), ported from retrieval/catalog_search/index.py.

What makes it deterministic:
  - documents are sorted by product id (code-point order) before indexing
  - the vocabulary is built here and sorted (bm25s would build it from a Python set)
  - scores are float64; query token ids are sorted before scoring, so the float summation
    order is fixed and "red kurta" scores exactly like "kurta red"
  - ordering (score desc, then a total tie-break) is applied by the retriever, never by
    array order
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

import bm25s
import numpy as np
import numpy.typing as npt
from bm25s.tokenization import Tokenized

from ..canonical import dumps, sha256_bytes
from ..constants import BM25_DTYPE, BM25_INT_DTYPE, BM25_METHOD, INDEX_FIELD_NAMES
from ..text.tokenizer import TOKENIZER_VERSION, stemmer_version, tokenize

SCORE_ARRAYS = ("data", "indices", "indptr")
FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True)
class BM25Params:
    """BM25 parameters; part of the index hash."""

    k1: float
    b: float
    method: str = BM25_METHOD
    dtype: str = BM25_DTYPE

    def as_dict(self) -> dict[str, Any]:
        """Plain dict for the manifest and the hash."""
        return {"b": self.b, "dtype": self.dtype, "k1": self.k1, "method": self.method}


def library_versions() -> dict[str, str]:
    """Versions that can change scores; recorded in the manifest and the hash."""
    return {
        "bm25s": version("bm25s"),
        "numpy": version("numpy"),
        "PyStemmer": version("PyStemmer"),
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "scipy": version("scipy"),
    }


class BM25Index:
    """A built or loaded BM25 index over one document per product."""

    def __init__(
        self, ids: Sequence[str], vocab: dict[str, int], retriever: Any, params: BM25Params
    ) -> None:
        self.ids: tuple[str, ...] = tuple(ids)
        self.vocab = vocab
        self.retriever = retriever
        self.params = params
        self.index_hash = self.compute_hash()

    @classmethod
    def build(cls, docs: Sequence[tuple[str, str]], params: BM25Params) -> BM25Index:
        """Index ``(product_id, text)`` pairs. Input order does not matter."""
        ordered = sorted(docs, key=lambda doc: doc[0])
        ids = [doc_id for doc_id, _ in ordered]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate product id in index documents")
        tokens = [tokenize(text) for _, text in ordered]
        vocab = {term: i for i, term in enumerate(sorted({t for doc in tokens for t in doc}))}
        corpus_ids = [[vocab[t] for t in doc] for doc in tokens]
        retriever = bm25s.BM25(
            method=params.method,
            k1=params.k1,
            b=params.b,
            dtype=params.dtype,
            int_dtype=BM25_INT_DTYPE,
            backend="numpy",
            csc_backend="numpy",
        )
        retriever.index(Tokenized(ids=corpus_ids, vocab=dict(vocab)), show_progress=False)
        return cls(ids, vocab, retriever, params)

    def config(self) -> dict[str, Any]:
        """Everything that defines the scores, for the manifest and the hash."""
        return {
            "bm25": self.params.as_dict(),
            "fields": list(INDEX_FIELD_NAMES),
            "libraries": library_versions(),
            "num_docs": len(self.ids),
            "stemmer": stemmer_version(),
            "tokenizer": TOKENIZER_VERSION,
            "vocab_size": len(self.vocab),
        }

    def compute_hash(self) -> str:
        """sha256 over config, ids, sorted vocabulary and the precomputed score matrix."""
        parts = [
            dumps(self.config()).encode(),
            "\n".join(self.ids).encode(),
            dumps(sorted(self.vocab.items())).encode(),
        ]
        for key in SCORE_ARRAYS:
            parts.append(np.ascontiguousarray(self.retriever.scores[key]).tobytes())
        return sha256_bytes(b"\x00".join(parts))

    def query_token_ids(self, query: str) -> list[int]:
        """Sorted ids of the query tokens that exist in the vocabulary (duplicates kept)."""
        return sorted(self.vocab[t] for t in tokenize(query) if t in self.vocab)

    def scores(self, token_ids: Sequence[int]) -> FloatArray:
        """BM25 score per document, in id order; zeros when there are no token ids."""
        if not token_ids:
            return np.zeros(len(self.ids), dtype=np.float64)
        result: FloatArray = self.retriever.get_scores_from_ids(list(token_ids))
        return result

    def save(self, directory: Path) -> None:
        """Write the bm25s arrays and params, plus ids.json and our vocab.json."""
        directory.mkdir(parents=True, exist_ok=True)
        self.retriever.save(str(directory / "bm25"), show_progress=False)
        (directory / "ids.json").write_text(dumps(list(self.ids)) + "\n", encoding="utf-8")
        # bm25s adds its own "" token to vocab_dict while indexing; ours is the source of truth.
        vocab = sorted(self.vocab.items(), key=lambda item: item[1])
        (directory / "vocab.json").write_text(dumps(vocab) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, directory: Path, params: BM25Params) -> BM25Index:
        """Load an index written by :meth:`save`; the hash is recomputed from the arrays."""
        retriever = bm25s.BM25.load(str(directory / "bm25"), mmap=False, load_corpus=False)
        saved = (retriever.k1, retriever.b, retriever.method, retriever.dtype)
        if saved != (params.k1, params.b, params.method, params.dtype):
            raise ValueError(f"index was built with k1/b/method/dtype {saved}, expected {params}")
        ids = json.loads((directory / "ids.json").read_text(encoding="utf-8"))
        pairs = json.loads((directory / "vocab.json").read_text(encoding="utf-8"))
        vocab = {str(term): int(i) for term, i in pairs}
        return cls(ids, vocab, retriever, params)
