"""Trading strategies, selected and parameterised from config.

A strategy looks only at bars up to and including the decision day (no
look-ahead) and emits a desired exposure per symbol: ``"LONG"`` (want to hold)
or ``"FLAT"`` (want to be out). The engine turns that into actual orders.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from .data import Bar

Signal = str  # "LONG" | "FLAT"


class Strategy(ABC):
    name: str

    @abstractmethod
    def decide(self, history: list[Bar]) -> Signal:
        """Return desired exposure given bars up to (and including) today."""


class MovingAverageCross(Strategy):
    """Golden/dead cross of a short and long simple moving average."""

    def __init__(self, short_window: int, long_window: int):
        if short_window >= long_window:
            raise ValueError("short_window must be < long_window")
        self.short_window = short_window
        self.long_window = long_window
        self.name = f"이동평균 교차 ({short_window}/{long_window})"

    def decide(self, history: list[Bar]) -> Signal:
        if len(history) < self.long_window:
            return "FLAT"
        closes = [b.close for b in history]
        short_ma = sum(closes[-self.short_window:]) / self.short_window
        long_ma = sum(closes[-self.long_window:]) / self.long_window
        return "LONG" if short_ma > long_ma else "FLAT"


class VolatilityBreakout(Strategy):
    """Larry Williams style breakout with a trend (MA) filter."""

    def __init__(self, k: float, ma_filter: int):
        self.k = k
        self.ma_filter = ma_filter
        self.name = f"변동성 돌파 (k={k})"

    def decide(self, history: list[Bar]) -> Signal:
        if len(history) < max(2, self.ma_filter):
            return "FLAT"
        prev, today = history[-2], history[-1]
        target = prev.close + self.k * (prev.high - prev.low)
        closes = [b.close for b in history]
        ma = sum(closes[-self.ma_filter:]) / self.ma_filter
        broke_out = today.high >= target
        in_uptrend = today.close >= ma
        return "LONG" if (broke_out and in_uptrend) else "FLAT"


def build_strategy(cfg: dict) -> Strategy:
    kind = cfg["type"]
    if kind == "ma_cross":
        p = cfg["ma_cross"]
        return MovingAverageCross(p["short_window"], p["long_window"])
    if kind == "volatility_breakout":
        p = cfg["volatility_breakout"]
        return VolatilityBreakout(p["k"], p["ma_filter"])
    raise ValueError(f"알 수 없는 전략: {kind}")
