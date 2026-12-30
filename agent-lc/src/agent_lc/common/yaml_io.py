# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/yaml_io.py
"""Strict YAML loading shared by experiment specs and environment manifests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node


class SpecError(ValueError):
    """A spec or manifest file could not be read or failed validation.

    The message lists every problem, one per line, with the field path first.
    """


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last one."""

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise ConstructorError(None, None, f"duplicate key {key!r}", key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _construct(loader: _UniqueKeyLoader, node: Node) -> dict[Any, Any]:
    assert isinstance(node, MappingNode)
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct)


def load_mapping(path: str | Path) -> dict[str, Any]:
    """Read a YAML file whose top level must be a mapping.

    Args:
        path: File to read (UTF-8).

    Returns:
        The parsed mapping.

    Raises:
        SpecError: The file is missing, is not valid YAML, has duplicate keys, or its top
            level is not a mapping.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SpecError(f"{path}: cannot read file ({exc.strerror})") from exc
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 (SafeLoader subclass)
    except yaml.YAMLError as exc:
        raise SpecError(f"{path}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise SpecError(f"{path}: top level must be a mapping, got {type(data).__name__}")
    return data


def format_validation_error(source: str, exc: Exception) -> str:
    """Turn a pydantic ValidationError into one readable line per problem.

    Args:
        source: Where the data came from (a file path), used as the prefix.
        exc: The pydantic ValidationError.

    Returns:
        Lines like ``spec.yaml: agents.0.model: floating alias 'x-latest' ...``.
    """
    errors = getattr(exc, "errors", None)
    if errors is None:
        return f"{source}: {exc}"
    lines = []
    for error in errors():
        where = ".".join(str(part) for part in error["loc"]) or "(top level)"
        lines.append(f"{source}: {where}: {error['msg']}")
    return "\n".join(lines)
