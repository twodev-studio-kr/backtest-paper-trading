"""Risk controls: position/order caps, daily loss limit, and a kill switch.

These are evaluated by the engine BEFORE any order is submitted, so an order
that would breach a limit is sized down or blocked rather than sent.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class RiskConfig:
    max_position_value: float
    max_order_value: float
    daily_loss_limit: float
    max_total_drawdown: float


@dataclass
class RiskState:
    """Mutable, persistable risk state."""

    halted_today: bool = False          # daily loss limit tripped for today
    kill_switch: bool = False           # global halt (persists across restart)
    halt_date: str | None = None        # the date the daily halt applies to
    peak_equity: float = 0.0            # high-water mark for drawdown


class RiskDecision:
    BLOCK_KILL = "킬스위치 작동 중 — 신규 매매 불가"
    BLOCK_DAILY = "일일 손실 한도 도달 — 당일 매매 중지"
    OK = "통과"


class RiskManager:
    def __init__(self, cfg: RiskConfig, state: RiskState | None = None):
        self.cfg = cfg
        self.state = state or RiskState()

    # ----- daily / global gates -------------------------------------------
    def start_day(self, date: str) -> None:
        """Reset the per-day halt at the start of each trading day."""
        if self.state.halt_date != date:
            self.state.halted_today = False
            self.state.halt_date = date

    def evaluate_day(self, date: str, day_pnl: float, equity: float) -> str | None:
        """Update high-water mark and trip limits. Returns an alert kind or None.

        kind is one of: "DAILY_HALT", "KILL_SWITCH".
        """
        self.state.peak_equity = max(self.state.peak_equity, equity)
        drawdown = self.state.peak_equity - equity

        if not self.state.kill_switch and drawdown >= self.cfg.max_total_drawdown:
            self.state.kill_switch = True
            return "KILL_SWITCH"

        if not self.state.halted_today and day_pnl <= -self.cfg.daily_loss_limit:
            self.state.halted_today = True
            self.state.halt_date = date
            return "DAILY_HALT"
        return None

    def can_trade(self) -> tuple[bool, str]:
        if self.state.kill_switch:
            return False, RiskDecision.BLOCK_KILL
        if self.state.halted_today:
            return False, RiskDecision.BLOCK_DAILY
        return True, RiskDecision.OK

    # ----- per-order sizing ------------------------------------------------
    def cap_buy_quantity(self, price: float, current_position_value: float, cash: float) -> int:
        """Largest buy quantity that respects per-order and per-position caps."""
        if price <= 0:
            return 0
        by_order = self.cfg.max_order_value / price
        headroom = max(0.0, self.cfg.max_position_value - current_position_value)
        by_position = headroom / price
        by_cash = cash / price
        return max(0, int(min(by_order, by_position, by_cash)))
