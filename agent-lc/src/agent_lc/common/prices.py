# Copied on 2026-11-02 from commit 68cdd32; agent-lc owns this copy. Source:
# harness/src/harness/prices.py
"""The price table (``registry/prices.yaml``) and cost calculation.

Costs are in USD. A price that is null, a currency without a verified rate, or a price
past its ``valid_until`` date makes the cost unknown (None); it is never guessed.

Token cost of one model call: uncached input x input price + cached input x cached price
+ output x output price, per million tokens. A long-context tier applies to the whole
call when its input exceeds the threshold. Every model is priced per token, self-hosted ones
included (their prices are set by the owner).
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Final, Literal, Self

from pydantic import Field, ValidationError, model_validator

from agent_lc.common.paths import registry_root
from agent_lc.common.schemas.events import TokenUsage
from agent_lc.common.schemas.messages import Frozen, NonEmptyStr
from agent_lc.common.yaml_io import SpecError, format_validation_error, load_mapping

DEFAULT_PRICES_PATH: Final = registry_root() / "prices.yaml"
MTOK: Final = 1_000_000


class FxRate(Frozen):
    """USD per unit of another currency, with where it came from."""

    usd_per_unit: float | None = Field(default=None, gt=0)
    source_url: str | None = None
    checked_on: date | None = None
    notes: str = ""


class TokenTier(Frozen):
    """Prices that apply when a call's input exceeds ``above_input_tokens``."""

    above_input_tokens: int = Field(ge=1)
    input_per_mtok: float | None = Field(default=None, ge=0)
    cached_input_per_mtok: float | None = Field(default=None, ge=0)
    output_per_mtok: float | None = Field(default=None, ge=0)


class PriceEntry(Frozen):
    """Prices of one model."""

    model_id: NonEmptyStr
    kind: Literal["tokens"] = "tokens"
    currency: NonEmptyStr = "USD"
    input_per_mtok: float | None = Field(default=None, ge=0)
    cached_input_per_mtok: float | None = Field(default=None, ge=0)
    output_per_mtok: float | None = Field(default=None, ge=0)
    long_context: TokenTier | None = None
    valid_until: date | None = None
    source_url: str | None = None
    checked_on: date | None = None
    notes: str = ""

    @model_validator(mode="after")
    def _check(self) -> Self:
        unsourced = self.source_url is None or self.checked_on is None
        if self.input_per_mtok is not None and unsourced:
            raise ValueError(f"{self.model_id}: a price needs source_url and checked_on")
        return self


class PriceTable(Frozen):
    """All prices; model ids are unique."""

    version: NonEmptyStr
    fx_to_usd: dict[str, FxRate] = Field(default_factory=dict)
    models: tuple[PriceEntry, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [m.model_id for m in self.models]
        if len(set(ids)) != len(ids):
            raise ValueError("price model ids must be unique")
        return self

    def get(self, model_id: str) -> PriceEntry | None:
        """The entry for a model, or None."""
        return next((m for m in self.models if m.model_id == model_id), None)

    def _usd(self, currency: str) -> float | None:
        if currency == "USD":
            return 1.0
        rate = self.fx_to_usd.get(currency)
        return rate.usd_per_unit if rate else None

    def token_cost(self, model_id: str, tokens: TokenUsage, on: date) -> float | None:
        """USD cost of one call, or None when any needed price or rate is unknown."""
        entry = self.get(model_id)
        if entry is None:
            return None
        if entry.valid_until is not None and on > entry.valid_until:
            return None
        fx = self._usd(entry.currency)
        total_input = tokens.input or 0
        cached = tokens.cached_input or 0
        prices: TokenTier | PriceEntry = entry
        if entry.long_context and total_input > entry.long_context.above_input_tokens:
            prices = entry.long_context
        in_price, out_price = prices.input_per_mtok, prices.output_per_mtok
        cached_price = prices.cached_input_per_mtok
        if fx is None or in_price is None or out_price is None:
            return None
        if cached and cached_price is None:
            return None
        cost = (total_input - cached) * in_price + cached * (cached_price or 0.0)
        cost += (tokens.output or 0) * out_price
        return cost / MTOK * fx

    def is_priced(self, model_id: str, on: date) -> bool:
        """True when a typical call of this model has a known USD cost."""
        probe = TokenUsage(input=1000, cached_input=0, output=100)
        return self.token_cost(model_id, probe, on) is not None


def load_prices(path: str | Path = DEFAULT_PRICES_PATH) -> PriceTable:
    """Load and validate the price table.

    Raises:
        SpecError: The file is missing or invalid.
    """
    data = load_mapping(path)
    try:
        return PriceTable.model_validate(data)
    except ValidationError as exc:
        raise SpecError(format_validation_error(str(path), exc)) from exc
