"""A small long-only, single-asset backtest engine (pandas/numpy only).

Design choices that keep the test honest:
- Signals are computed from data up to and including the CLOSE of bar t.
- Any resulting position change is executed at the OPEN of bar t+1.
  This removes look-ahead: you can never trade on a price you could not
  have known when the decision was made.
- Costs are explicit parameters with realistic Korean defaults:
    * commission  - brokerage fee charged on both buy and sell notional.
    * sell_tax    - securities transaction tax, charged on sell notional only.
                    KODEX 200 and other listed ETFs are EXEMPT (0%); a single
                    Korean stock would use ~0.15% (2025).
    * slippage    - adverse fill vs. the open price, applied on both sides.
- Position sizing: invest ``target_weight`` of current equity when long.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

TRADING_DAYS = 252


@dataclass
class Costs:
    commission: float = 0.00015  # 0.015% per side (online ETF brokerage)
    sell_tax: float = 0.0        # ETF is STT-exempt; use 0.0015 for a stock (2025)
    slippage: float = 0.001      # 0.1% adverse fill on market-on-open


@dataclass
class Trade:
    entry_date: pd.Timestamp
    exit_date: pd.Timestamp
    entry_price: float
    exit_price: float
    shares: int
    pnl: float            # KRW, net of costs
    ret: float            # net return on the position
    holding_days: int
    cost: float           # total KRW paid in commission+tax+slippage


@dataclass
class Result:
    equity: pd.Series                 # daily mark-to-market equity curve
    trades: list[Trade] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    name: str = ""


def _apply_buy(price: float, costs: Costs) -> float:
    """Effective per-share buy price including slippage and commission."""
    fill = price * (1 + costs.slippage)
    return fill * (1 + costs.commission)


def _apply_sell(price: float, costs: Costs) -> float:
    """Effective per-share sell proceeds after slippage, commission and tax."""
    fill = price * (1 - costs.slippage)
    return fill * (1 - costs.commission - costs.sell_tax)


def run(prices: pd.DataFrame, signal: pd.Series, costs: Costs | None = None,
        initial_cash: float = 10_000_000, target_weight: float = 0.99, name: str = "") -> Result:
    """Run a long-only backtest.

    ``signal`` holds the DESIRED position (1 = long, 0 = flat) decided at each
    bar's close. The engine acts on the next bar's open.
    """
    costs = costs or Costs()
    prices = prices.copy()
    signal = signal.reindex(prices.index).fillna(0).clip(0, 1).astype(int)
    # Decision at close of t becomes the target for the open of t+1.
    target = signal.shift(1).fillna(0).astype(int)

    dates = prices.index
    open_ = prices["Open"].to_numpy(dtype=float)
    close = prices["Close"].to_numpy(dtype=float)
    tgt = target.to_numpy()

    cash = float(initial_cash)
    shares = 0
    entry_price = 0.0
    entry_date = None
    entry_cost = 0.0
    trades: list[Trade] = []
    equity = np.empty(len(dates), dtype=float)

    for i in range(len(dates)):
        want = tgt[i]
        # Execute at today's open based on the target carried in from yesterday.
        if want == 1 and shares == 0:
            buy_px = _apply_buy(open_[i], costs)
            shares = int((cash * target_weight) // buy_px)
            if shares > 0:
                gross = shares * open_[i]
                spent = shares * buy_px
                entry_cost = spent - gross
                cash -= spent
                entry_price = open_[i]
                entry_date = dates[i]
        elif want == 0 and shares > 0:
            sell_px = _apply_sell(open_[i], costs)
            proceeds = shares * sell_px
            gross_out = shares * open_[i]
            exit_cost = gross_out - proceeds
            cash += proceeds
            gross_in = shares * entry_price
            pnl = proceeds - (gross_in + entry_cost)
            trades.append(Trade(
                entry_date=entry_date, exit_date=dates[i],
                entry_price=entry_price, exit_price=open_[i], shares=shares,
                pnl=pnl, ret=pnl / (gross_in + entry_cost),
                holding_days=(dates[i] - entry_date).days,
                cost=entry_cost + exit_cost,
            ))
            shares = 0
            entry_price = 0.0
            entry_cost = 0.0
            entry_date = None
        # Mark to market at today's close.
        equity[i] = cash + shares * close[i]

    # Close any open position at the final close for a complete equity curve.
    if shares > 0:
        sell_px = _apply_sell(close[-1], costs)
        proceeds = shares * sell_px
        gross_in = shares * entry_price
        pnl = proceeds - (gross_in + entry_cost)
        trades.append(Trade(
            entry_date=entry_date, exit_date=dates[-1],
            entry_price=entry_price, exit_price=close[-1], shares=shares,
            pnl=pnl, ret=pnl / (gross_in + entry_cost),
            holding_days=(dates[-1] - entry_date).days,
            cost=entry_cost + (shares * close[-1] - proceeds),
        ))

    eq = pd.Series(equity, index=dates, name="equity")
    res = Result(equity=eq, trades=trades, name=name)
    res.metrics = compute_metrics(eq, trades, initial_cash)
    return res


def buy_and_hold(prices: pd.DataFrame, costs: Costs | None = None,
                 initial_cash: float = 10_000_000, name: str = "매수 후 보유") -> Result:
    """Benchmark: buy at the first open, hold to the last close."""
    costs = costs or Costs()
    sig = pd.Series(1, index=prices.index)
    return run(prices, sig, costs, initial_cash, target_weight=0.99, name=name)


def compute_metrics(equity: pd.Series, trades: list[Trade], initial_cash: float) -> dict:
    """Standard performance statistics computed from the real equity curve."""
    rets = equity.pct_change().dropna()
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    total_return = equity.iloc[-1] / initial_cash - 1
    cagr = (equity.iloc[-1] / initial_cash) ** (1 / years) - 1 if years > 0 else np.nan

    running_max = equity.cummax()
    drawdown = equity / running_max - 1
    mdd = drawdown.min()

    vol = rets.std(ddof=0) * np.sqrt(TRADING_DAYS)
    sharpe = (rets.mean() * TRADING_DAYS) / vol if vol > 0 else np.nan  # rf = 0

    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = -sum(t.pnl for t in losses)
    profit_factor = gross_profit / gross_loss if gross_loss > 0 else np.nan
    win_rate = len(wins) / len(trades) if trades else np.nan
    avg_hold = np.mean([t.holding_days for t in trades]) if trades else np.nan

    return {
        "final_equity": float(equity.iloc[-1]),
        "total_return": float(total_return),
        "cagr": float(cagr),
        "mdd": float(mdd),
        "sharpe": float(sharpe),
        "volatility": float(vol),
        "num_trades": len(trades),
        "win_rate": float(win_rate) if not np.isnan(win_rate) else None,
        "profit_factor": float(profit_factor) if profit_factor == profit_factor else None,
        "avg_holding_days": float(avg_hold) if avg_hold == avg_hold else None,
        "total_cost": float(sum(t.cost for t in trades)),
        "start": str(equity.index[0].date()),
        "end": str(equity.index[-1].date()),
        "years": round(years, 2),
    }
