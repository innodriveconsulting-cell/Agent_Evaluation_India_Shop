"""Save, load and verify the index artifact ``index/<catalog_version>/``."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..errors import StartupCheckError
from .bm25_index import BM25Index, BM25Params
from .manifest import artifact_files, build_manifest, mismatches, read_manifest, write_manifest


def save_artifact(
    index: BM25Index, directory: Path, *, catalog_version: str, docs_hash: str
) -> dict[str, Any]:
    """Write the index and its manifest into a fresh directory; return the manifest."""
    if directory.exists():
        raise FileExistsError(f"{directory} exists; remove it to rebuild")
    staging = directory.with_name(directory.name + ".partial")
    if staging.exists():
        shutil.rmtree(staging)
    index.save(staging)
    manifest = build_manifest(
        index, catalog_version=catalog_version, docs_hash=docs_hash, directory=staging
    )
    write_manifest(staging, manifest)
    staging.rename(directory)
    return manifest


def load_artifact(directory: Path, params: BM25Params) -> tuple[BM25Index, dict[str, Any]]:
    """Load the index after checking every file hash and the recomputed index hash."""
    if not (directory / "manifest.json").exists():
        raise StartupCheckError(f"no index at {directory}; run build-index")
    manifest = read_manifest(directory)
    problems = mismatches({"files": manifest["files"]}, {"files": artifact_files(directory)})
    expected_bm25 = params.as_dict()
    if manifest["bm25"] != expected_bm25:
        problems.append(f"bm25: index has {manifest['bm25']}, settings say {expected_bm25}")
    if problems:
        raise StartupCheckError(
            "index artifact does not match its manifest: " + "; ".join(problems)
        )
    index = BM25Index.load(directory, params)
    if index.index_hash != manifest["index_hash"]:
        raise StartupCheckError(
            f"recomputed index_hash {index.index_hash} != manifest {manifest['index_hash']} "
            "(different library versions or a modified artifact)"
        )
    return index, manifest


def check_against_catalog(
    manifest: dict[str, Any], *, catalog_version: str, docs_hash: str, ids: Sequence[str]
) -> None:
    """Refuse an index that was not built from the catalog currently in the database."""
    problems = mismatches(
        {"catalog_version": manifest["catalog_version"], "docs_hash": manifest["docs_hash"]},
        {"catalog_version": catalog_version, "docs_hash": docs_hash},
    )
    if manifest["doc_count"] != len(ids):
        problems.append(f"doc_count: index {manifest['doc_count']}, database {len(ids)}")
    if problems:
        raise StartupCheckError("index does not match the database: " + "; ".join(problems))
