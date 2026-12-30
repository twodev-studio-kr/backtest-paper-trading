"""Rule-based strategies. Each returns a position series (1 = long, 0 = flat)
decided at each bar's close, using only information available up to that close.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ma_crossover(prices: pd.DataFrame, short: int = 20, long: int = 60) -> pd.Series:
    """Moving-average crossover trend following.

    Long while the short SMA is above the long SMA, flat otherwise.
    """
    close = prices["Close"]
    sma_s = close.rolling(short).mean()
    sma_l = close.rolling(long).mean()
    pos = (sma_s > sma_l).astype(int)
    pos[sma_l.isna()] = 0  # no signal until both SMAs exist
    return pos.rename("signal")


def volatility_breakout(prices: pd.DataFrame, k: float = 0.5, exit_days: int = 1) -> pd.Series:
    """Larry Williams volatility breakout (daily).

    Range = yesterday's (High - Low). Enter long at the close of a day whose
    High rose at least ``k * range`` above today's Open (i.e. a breakout
    happened intraday). Hold ``exit_days`` bars, then go flat.

    Signals use only same-or-prior-bar data; the engine still executes on the
    next open, so there is no look-ahead.
    """
    rng = (prices["High"] - prices["Low"]).shift(1)
    target = prices["Open"] + k * rng
    broke_out = prices["High"] >= target
    raw = broke_out.astype(int)
    # Hold for exit_days bars after a breakout.
    pos = raw.copy()
    if exit_days > 1:
        held = raw.copy()
        for d in range(1, exit_days):
            held = held | raw.shift(d).fillna(0).astype(int)
        pos = held.astype(int)
    pos.iloc[0] = 0
    return pos.rename("signal")


def rsi_mean_reversion(prices: pd.DataFrame, period: int = 14, low: float = 30, high: float = 55) -> pd.Series:
    """RSI mean reversion.

    Go long when RSI closes below ``low`` (oversold); exit when RSI closes
    back above ``high``. Positions are held between those two events.
    """
    close = prices["Close"]
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    # Wilder's smoothing.
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)

    pos = np.zeros(len(close), dtype=int)
    holding = 0
    rsi_v = rsi.to_numpy()
    for i in range(len(close)):
        if np.isnan(rsi_v[i]):
            pos[i] = 0
            continue
        if holding == 0 and rsi_v[i] < low:
            holding = 1
        elif holding == 1 and rsi_v[i] > high:
            holding = 0
        pos[i] = holding
    return pd.Series(pos, index=close.index, name="signal")
