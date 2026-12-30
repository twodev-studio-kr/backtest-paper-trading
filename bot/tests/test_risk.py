"""Risk controls: order/position caps, daily loss limit (kill switch), and the
cumulative-drawdown kill switch."""
from tradingbot.risk import RiskConfig, RiskManager


def _rm(**over) -> RiskManager:
    cfg = RiskConfig(
        max_position_value=6_000_000,
        max_order_value=3_000_000,
        daily_loss_limit=700_000,
        max_total_drawdown=8_000_000,
    )
    for k, v in over.items():
        setattr(cfg, k, v)
    return RiskManager(cfg)


def test_order_value_cap():
    rm = _rm()
    # price 100k, no existing position, plenty of cash -> capped by max_order_value.
    qty = rm.cap_buy_quantity(price=100_000, current_position_value=0, cash=100_000_000)
    assert qty == 30                      # 3,000,000 / 100,000


def test_position_value_cap():
    rm = _rm()
    # already holding 5,000,000 of a 6,000,000 cap -> only 1,000,000 headroom.
    qty = rm.cap_buy_quantity(price=100_000, current_position_value=5_000_000, cash=100_000_000)
    assert qty == 10                      # 1,000,000 / 100,000


def test_cash_cap():
    rm = _rm()
    qty = rm.cap_buy_quantity(price=100_000, current_position_value=0, cash=450_000)
    assert qty == 4                       # limited by cash


def test_daily_loss_limit_trips_and_blocks():
    rm = _rm()
    rm.start_day("2026-02-02")
    kind = rm.evaluate_day("2026-02-02", day_pnl=-800_000, equity=19_000_000)
    assert kind == "DAILY_HALT"
    ok, _ = rm.can_trade()
    assert ok is False                    # halted for the day


def test_daily_halt_resets_next_day():
    rm = _rm()
    rm.start_day("2026-02-02")
    rm.evaluate_day("2026-02-02", day_pnl=-800_000, equity=19_000_000)
    assert rm.can_trade()[0] is False
    rm.start_day("2026-02-03")            # new day
    assert rm.can_trade()[0] is True      # daily halt lifted


def test_daily_limit_not_tripped_within_budget():
    rm = _rm()
    rm.start_day("2026-02-02")
    kind = rm.evaluate_day("2026-02-02", day_pnl=-500_000, equity=19_500_000)
    assert kind is None
    assert rm.can_trade()[0] is True


def test_kill_switch_on_cumulative_drawdown_persists():
    rm = _rm(max_total_drawdown=2_000_000)
    rm.start_day("2026-03-02")
    rm.evaluate_day("2026-03-02", day_pnl=100_000, equity=20_100_000)   # new peak
    rm.start_day("2026-03-03")
    kind = rm.evaluate_day("2026-03-03", day_pnl=-2_500_000, equity=17_600_000)  # dd 2.5M > 2M
    assert kind == "KILL_SWITCH"
    assert rm.state.kill_switch is True
    # kill switch is global and survives a day roll-over.
    rm.start_day("2026-03-04")
    assert rm.can_trade()[0] is False
