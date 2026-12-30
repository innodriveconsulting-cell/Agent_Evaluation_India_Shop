"""Pinned tokenizer (tok-v1), ported unchanged from retrieval/catalog_search/tokenizer.py.

Everything that can change a token is fixed here, so the index never depends on a library's
default stopwords or regex:

  1. Unicode NFKC normalisation, then lower-case
  2. split on anything that is not a letter or digit ("t-shirt" -> "t", "shirt")
  3. drop the fixed stopwords below
  4. Snowball English stemmer from PyStemmer (version pinned in requirements.lock)

Changing any of these changes the index: bump TOKENIZER_VERSION when you do.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from importlib.metadata import version

import Stemmer

TOKENIZER_VERSION = "tok-v1"
STEMMER_ALGORITHM = "english"

_SPLIT = re.compile(r"[^\W_]+", re.UNICODE)

# Short on purpose: size words ("s", "m", "xl") and gender words ("men", "women") carry
# meaning in fashion search and are not stopwords.
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
        "your",
        "you",
        "our",
    ]
)

_stemmer = Stemmer.Stemmer(STEMMER_ALGORITHM)


@lru_cache(maxsize=200_000)
def _stem(word: str) -> str:
    stemmed: str = _stemmer.stemWord(word)
    return stemmed


def tokenize(text: str) -> list[str]:
    """Text -> stemmed tokens; order preserved, duplicates kept (BM25 needs term counts)."""
    if not text:
        return []
    norm = unicodedata.normalize("NFKC", text).lower()
    return [_stem(t) for t in _SPLIT.findall(norm) if t not in STOPWORDS]


def stemmer_version() -> str:
    """Installed PyStemmer version and algorithm, recorded in the index manifest."""
    return f"PyStemmer=={version('PyStemmer')}:{STEMMER_ALGORITHM}"
