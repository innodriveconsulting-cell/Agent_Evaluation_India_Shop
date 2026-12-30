"""Index manifest: what was built, from which catalog, with which code and libraries.

The manifest has sorted keys and no timestamp, so rebuilding the same index produces the
same bytes.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..canonical import dumps_pretty, sha256_bytes
from ..constants import INDEX_FIELDS
from .bm25_index import BM25Index

MANIFEST_NAME = "manifest.json"


def artifact_files(directory: Path) -> dict[str, str]:
    """sha256 of every artifact file except the manifest, keyed by relative POSIX path."""
    files = sorted(p for p in directory.rglob("*") if p.is_file() and p.name != MANIFEST_NAME)
    return {p.relative_to(directory).as_posix(): sha256_bytes(p.read_bytes()) for p in files}


def build_manifest(
    index: BM25Index, *, catalog_version: str, docs_hash: str, directory: Path
) -> dict[str, Any]:
    """Assemble the manifest for an index already saved in directory."""
    config = index.config()
    return {
        "bm25": config["bm25"],
        "catalog_version": catalog_version,
        "doc_count": config["num_docs"],
        "docs_hash": docs_hash,
        "fields": {name: source for name, source in INDEX_FIELDS},
        "files": artifact_files(directory),
        "index_hash": index.index_hash,
        "libraries": config["libraries"],
        "stemmer": config["stemmer"],
        "tokenizer": config["tokenizer"],
        "vocab_size": config["vocab_size"],
    }


def write_manifest(directory: Path, manifest: Mapping[str, Any]) -> None:
    """Write manifest.json in canonical pretty form."""
    (directory / MANIFEST_NAME).write_text(dumps_pretty(dict(manifest)), encoding="utf-8")


def read_manifest(directory: Path) -> dict[str, Any]:
    """Read manifest.json from an artifact directory."""
    data: dict[str, Any] = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    return data


def mismatches(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> list[str]:
    """Keys whose values differ between two manifests (or partial manifests)."""
    return [
        f"{key}: expected {expected[key]!r}, got {actual.get(key)!r}"
        for key in sorted(expected)
        if expected[key] != actual.get(key)
    ]
