"""Backtest engine invariants: next-bar-open execution (no look-ahead) and the
explicit cost model. Uses a tiny deterministic synthetic price frame as a test
fixture; it is never used for any reported result."""
import engine
import pandas as pd


def _frame(opens, closes=None):
    """Build a synthetic OHLC frame indexed by business days (test fixture)."""
    closes = closes if closes is not None else opens
    idx = pd.date_range("2026-01-05", periods=len(opens), freq="B")
    return pd.DataFrame(
        {
            "Open": opens,
            "High": [max(o, c) for o, c in zip(opens, closes, strict=True)],
            "Low": [min(o, c) for o, c in zip(opens, closes, strict=True)],
            "Close": closes,
            "Volume": [1_000_000] * len(opens),
        },
        index=idx,
    )


def test_fill_is_next_bar_open_not_signal_bar():
    """A signal decided at the close of day t must execute at day t+1's open.
    The engine must never fill on the bar whose close produced the signal."""
    prices = _frame([100_000, 110_000, 120_000, 130_000, 140_000])
    # Long decided at the close of index 1; back to flat at the close of index 2.
    signal = pd.Series([0, 1, 0, 0, 0], index=prices.index)

    res = engine.run(prices, signal, costs=engine.Costs(), initial_cash=10_000_000)

    assert len(res.trades) == 1
    trade = res.trades[0]
    # Entry executes at index 2's open (the bar AFTER the signal), not index 1.
    assert trade.entry_date == prices.index[2]
    assert trade.entry_price == 120_000
    # Exit executes at index 3's open (the bar after the flat signal at index 2).
    assert trade.exit_date == prices.index[3]
    assert trade.exit_price == 130_000


def test_round_trip_cost_drag_equals_negative_pnl():
    """With a flat price and no move, a round trip loses exactly its costs:
    slippage + commission on the buy, slippage + commission + tax on the sell."""
    prices = _frame([100_000] * 5)
    signal = pd.Series([0, 1, 0, 0, 0], index=prices.index)
    costs = engine.Costs(commission=0.001, sell_tax=0.002, slippage=0.005)

    res = engine.run(prices, signal, costs=costs, initial_cash=10_000_000)

    assert len(res.trades) == 1
    trade = res.trades[0]
    assert trade.cost > 0
    # No price move, so the only P&L is the cost drag: pnl == -cost.
    assert abs(trade.pnl + trade.cost) < 1e-6
    assert res.metrics["final_equity"] < 10_000_000


def test_buy_and_hold_metrics_on_rising_series():
    """A monotonically rising series yields a positive buy-and-hold return and a
    non-positive max drawdown (drawdown is measured as equity/peak - 1)."""
    prices = _frame([100_000 + 1_000 * i for i in range(300)])
    res = engine.buy_and_hold(prices, costs=engine.Costs())

    assert res.metrics["total_return"] > 0
    assert res.metrics["mdd"] <= 0
    assert res.metrics["num_trades"] == 1
