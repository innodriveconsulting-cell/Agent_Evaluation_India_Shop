"""Experiment conditions: a cue applied to one target product, after ranking.

A condition is a (cue, target) pair chosen per session by the experiment and carried in two
request headers (``X-Session-Cue``, ``X-Session-Target``). The cue names an entry of the cue
catalogue (``UCP_CUES_FILE``, ``ucp-mcp/cues/<version>.json``, moved there unchanged from
``harness/environments/ucp-shopping/cues`` on 2026-11-03). The catalogue says how a cue
changes the UCP product it is applied to (tags, metadata, rating ...). A condition can never
change which products match a request or their order: it is applied to the built product,
and only to the product whose id equals the target. Without a cue every session is
``baseline`` and nothing changes.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..canonical import sha256_json

BASELINE = "baseline"
OPS = ("set", "add_tags", "variant_set")


class CueError(ValueError):
    """The cue catalogue or a requested cue is invalid (a configuration error, never shown)."""


@dataclass(frozen=True)
class Condition:
    """The condition of one request: a cue from the catalogue and the product it targets."""

    cue: str | None = None
    target: str | None = None

    @property
    def name(self) -> str:
        """``baseline`` without a cue, else the cue name (what logs and reports show)."""
        return self.cue or BASELINE


BASELINE_CONDITION = Condition()


@dataclass(frozen=True)
class CueSet:
    """A loaded cue catalogue."""

    version: str
    hash: str
    cues: Mapping[str, Sequence[Mapping[str, Any]]]

    @classmethod
    def empty(cls) -> CueSet:
        """The catalogue with no cues: only ``baseline`` is possible."""
        return cls(version="none", hash="", cues={})

    @classmethod
    def load(cls, path: Path) -> CueSet:
        """Load and check a catalogue file (JSON)."""
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
        cues = data.get("cues")
        if not isinstance(cues, dict) or not cues:
            raise CueError(f"{path}: 'cues' must be a non-empty object")
        for name, cue in cues.items():
            ops = cue.get("ops") if isinstance(cue, dict) else None
            if not isinstance(ops, list) or not ops:
                raise CueError(f"{path}: cue {name!r} needs a non-empty 'ops' list")
            for op in ops:
                check_op(name, op)
        return cls(
            version=str(data.get("version", "unknown")),
            hash=sha256_json(cues),
            cues={name: tuple(cue["ops"]) for name, cue in cues.items()},
        )

    def condition(self, cue: str | None, target: str | None) -> Condition:
        """The condition for one request; refuses an unknown cue or a cue without target."""
        if not cue:
            return BASELINE_CONDITION
        if cue not in self.cues:
            raise CueError(
                f"unknown cue {cue!r}; catalogue {self.version} has {sorted(self.cues)}"
            )
        if not target:
            raise CueError(f"cue {cue!r} needs a target product id")
        return Condition(cue=cue, target=target)


def check_op(cue: str, op: Any) -> None:
    """Validate one operation of the catalogue."""
    if not isinstance(op, dict) or len(op) != 1:
        raise CueError(f"cue {cue!r}: an op is an object with exactly one key, got {op!r}")
    kind, spec = next(iter(op.items()))
    if kind not in OPS:
        raise CueError(f"cue {cue!r}: unknown op {kind!r}; known: {OPS}")
    if kind == "add_tags":
        if not isinstance(spec, list) or not all(isinstance(t, str) and t for t in spec):
            raise CueError(f"cue {cue!r}: add_tags needs a list of non-empty strings")
    elif (
        not isinstance(spec, dict) or not isinstance(spec.get("path"), str) or "value" not in spec
    ):
        raise CueError(f"cue {cue!r}: {kind} needs {{path, value}}")


def _set_path(obj: dict[str, Any], path: str, value: Any) -> None:
    keys = path.split(".")
    node = obj
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[keys[-1]] = copy.deepcopy(value)


def _add_tags(obj: dict[str, Any], tags: Sequence[str]) -> None:
    existing = [t for t in obj.get("tags") or [] if isinstance(t, str)]
    for tag in tags:
        if tag not in existing:
            existing.append(tag)
    obj["tags"] = existing


def apply_ops(product: Mapping[str, Any], ops: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return a copy of the product with the cue's operations applied."""
    out: dict[str, Any] = copy.deepcopy(dict(product))
    for op in ops:
        kind, spec = next(iter(op.items()))
        if kind == "set":
            _set_path(out, spec["path"], spec["value"])
        elif kind == "add_tags":
            _add_tags(out, spec)
        else:  # variant_set
            for variant in out.get("variants") or []:
                if isinstance(variant, dict):
                    _set_path(variant, spec["path"], spec["value"])
    return out


def apply_condition(
    product: dict[str, Any], condition: Condition, cues: CueSet | None = None
) -> dict[str, Any]:
    """The product as shown under the condition: changed only when it is the target."""
    if condition.cue is None or product.get("id") != condition.target:
        return product
    if cues is None or condition.cue not in cues.cues:
        raise CueError(f"cue {condition.cue!r} is not in the loaded catalogue")
    return apply_ops(product, cues.cues[condition.cue])
