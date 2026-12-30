"""get_product option selection: effective selections, relaxation and availability signals.

Rules (UCP 2026-08-25 catalog lookup, "Option Selection"):
  - a variant id fixes the selection to that variant's options; request ``selected`` is ignored
  - otherwise request ``selected`` is used; when no variant matches all of it, selections not
    named in ``preferences`` are dropped first (last given first), then names from the end of
    ``preferences``
  - without ``selected``, the featured variant's options are the selection
  - matching uses the option value ``id`` when both sides have one, else the label (case-folded)
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..errors import InvalidParamsError

Option = Mapping[str, Any]  # {"name", "label", "id"?}


@dataclass(frozen=True)
class Candidate:
    """A variant that passed the request filters, in position order."""

    id: str
    options: tuple[Option, ...]
    available: bool


@dataclass(frozen=True)
class Selection:
    """Effective selections, the variants to return (featured first) and option signals."""

    selected: tuple[Option, ...]
    variant_ids: tuple[str, ...]
    signals: Mapping[
        tuple[str, str], tuple[bool, bool]
    ]  # (name, label key) -> (available, exists)


def _key(text: str) -> str:
    return text.strip().casefold()


def _same_value(want: Option, have: Option) -> bool:
    if want.get("id") and have.get("id"):
        return bool(want["id"] == have["id"])
    return _key(str(want["label"])) == _key(str(have["label"]))


def matches(candidate: Candidate, selected: Sequence[Option]) -> bool:
    """Whether a variant has every selected option value."""
    by_name = {_key(str(o["name"])): o for o in candidate.options}
    return all(
        _key(str(s["name"])) in by_name and _same_value(s, by_name[_key(str(s["name"]))])
        for s in selected
    )


def check_unique(selected: Sequence[Option]) -> None:
    """Raise InvalidParamsError when an option name repeats in ``selected``."""
    names = [_key(str(s["name"])) for s in selected]
    if len(set(names)) != len(names):
        raise InvalidParamsError("each option name may appear at most once in 'selected'")


def relax(
    selected: Sequence[Option], preferences: Sequence[str], fits: Callable[[list[Option]], bool]
) -> list[Option]:
    """Drop selections until ``fits`` accepts them, in the UCP relaxation order."""
    current = list(selected)
    pref = [_key(p) for p in preferences]
    unpreferred = [s for s in reversed(current) if _key(str(s["name"])) not in pref]
    preferred = sorted(
        (s for s in current if _key(str(s["name"])) in pref),
        key=lambda s: pref.index(_key(str(s["name"]))),
        reverse=True,
    )
    for drop in [*unpreferred, *preferred]:
        if fits(current):
            break
        current = [s for s in current if s is not drop]
    return current


def _signals(
    candidates: Sequence[Candidate],
    product_options: Sequence[tuple[str, Sequence[Option]]],
    selected: Sequence[Option],
) -> dict[tuple[str, str], tuple[bool, bool]]:
    out: dict[tuple[str, str], tuple[bool, bool]] = {}
    for name, values in product_options:
        others = [s for s in selected if _key(str(s["name"])) != _key(name)]
        for value in values:
            probe = [*others, {"name": name, "label": value["label"], "id": value.get("id")}]
            hits = [c for c in candidates if matches(c, probe)]
            out[(name, _key(str(value["label"])))] = (any(c.available for c in hits), bool(hits))
    return out


def select(
    candidates: Sequence[Candidate],
    product_options: Sequence[tuple[str, Sequence[Option]]],
    *,
    requested: Sequence[Option] = (),
    preferences: Sequence[str] = (),
    fixed_variant: str | None = None,
) -> Selection:
    """Compute the get_product selection. ``candidates`` must be non-empty."""
    check_unique(requested)
    if fixed_variant is not None:
        featured = next(c for c in candidates if c.id == fixed_variant)
        selected: list[Option] = list(featured.options)
    elif requested:
        selected = relax(
            requested, preferences, lambda sel: any(matches(c, sel) for c in candidates)
        )
        featured = next(c for c in candidates if matches(c, selected))
    else:
        featured = candidates[0]
        selected = list(featured.options)
    others = [c.id for c in candidates if c.id != featured.id and matches(c, selected)]
    return Selection(
        selected=tuple(selected),
        variant_ids=(featured.id, *others),
        signals=_signals(candidates, product_options, selected),
    )


def signal_for(selection: Selection, name: str, label: str) -> tuple[bool, bool]:
    """``(available, exists)`` for one option value."""
    return selection.signals.get((name, _key(label)), (False, False))
