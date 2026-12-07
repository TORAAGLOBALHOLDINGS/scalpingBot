"""Registry of built-in strategies. Users choose a strategy and parameters; they can never
supply code."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from scalper.strategies.base import Strategy
from scalper.strategies.ema_scalper import EmaScalper, EmaScalperParams, TradeSettings


@dataclass(frozen=True, slots=True)
class StrategySpec:
    code: str
    version: int
    name: str
    params_model: type[BaseModel]
    build: Callable[[Any, TradeSettings], Strategy]

    def params_schema(self) -> dict[str, Any]:
        return self.params_model.model_json_schema()

    def validate_params(self, raw_params: dict[str, Any]) -> dict[str, Any]:
        return self.params_model.model_validate(raw_params).model_dump()

    def create(self, raw_params: dict[str, Any], settings: TradeSettings) -> Strategy:
        params = self.params_model.model_validate(raw_params)
        return self.build(params, settings)


STRATEGIES: dict[str, StrategySpec] = {
    "ema_scalper": StrategySpec(
        code="ema_scalper",
        version=1,
        name="EMA/RSI/VWAP Scalper (long-only spot)",
        params_model=EmaScalperParams,
        build=lambda p, s: EmaScalper(p, s),
    )
}


def get_strategy(code: str) -> StrategySpec:
    try:
        return STRATEGIES[code]
    except KeyError:
        raise LookupError(f"unknown strategy {code!r}") from None
