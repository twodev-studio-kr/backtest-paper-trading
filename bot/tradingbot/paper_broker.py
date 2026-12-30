"""PaperBroker: a simulated broker that fills orders against REAL historical bars.

Fills are fully deterministic (no randomness) so every run is reproducible:
  * buy  fill price = reference * (1 + slippage)
  * sell fill price = reference * (1 - slippage)
  * commission on both sides, securities tax on sells
  * PARTIAL fill when the order exceeds a per-bar liquidity cap
  * REJECT when the buy fill price gaps up beyond the configured limit
    (simulating an upper price-limit / 상한가 lockout)

No method in this class contacts a real brokerage.
"""
from __future__ import annotations

from dataclasses import dataclass

from .broker import (
    Account,
    Broker,
    Fill,
    Order,
    OrderState,
    Position,
    Side,
    SubmitResult,
)
from .data import Bar


@dataclass
class ExecConfig:
    commission_rate: float = 0.00015
    sell_tax_rate: float = 0.0018
    slippage_rate: float = 0.001
    max_volume_fraction: float = 0.0005
    reject_gap_up: float = 0.14


class TransientExchangeError(Exception):
    """Modelled transient exchange-side fault (e.g. 접수 지연). Clears on retry."""


@dataclass
class FillEvent:
    """What happened to one order during a fill pass (for logging/alerts)."""

    order: Order
    fill: Fill | None
    note: str


class PaperBroker(Broker):
    def __init__(self, initial_cash: float, cfg: ExecConfig):
        self._cash = float(initial_cash)
        self._cfg = cfg
        self._positions: dict[str, Position] = {}
        self._orders: dict[str, Order] = {}
        self._resting: list[str] = []      # client_order_ids awaiting fill
        self.realized_pnl = 0.0
        self._seq = 0
        self._transient_seen: set[str] = set()

    # ----- Broker interface ------------------------------------------------
    def submit(self, order: Order, simulate_delay: bool = False) -> SubmitResult:
        existing = self._orders.get(order.client_order_id)
        if existing is not None:
            # Idempotency: same key -> no new order, return what we already have.
            return SubmitResult(order=existing, duplicate=True)

        if simulate_delay and order.client_order_id not in self._transient_seen:
            # First attempt on a volatile day is modelled as a transient reject.
            self._transient_seen.add(order.client_order_id)
            raise TransientExchangeError("거래소 접수 지연 (일시적)")

        if order.quantity <= 0:
            order.transition(OrderState.REJECTED, "수량이 0 이하")
            self._orders[order.client_order_id] = order
            return SubmitResult(order=order)

        self._seq += 1
        order.broker_order_id = f"PB{self._seq:06d}"
        order.transition(OrderState.ACCEPTED)
        self._orders[order.client_order_id] = order
        self._resting.append(order.client_order_id)
        return SubmitResult(order=order)

    def cancel(self, client_order_id: str) -> bool:
        order = self._orders.get(client_order_id)
        if order is None or order.is_terminal:
            return False
        order.transition(OrderState.CANCELLED, "취소 요청")
        if client_order_id in self._resting:
            self._resting.remove(client_order_id)
        return True

    def get_order(self, client_order_id: str) -> Order | None:
        return self._orders.get(client_order_id)

    def get_positions(self) -> dict[str, Position]:
        return {s: p for s, p in self._positions.items() if p.quantity != 0}

    def get_cash(self) -> float:
        return self._cash

    # ----- Simulation helpers ---------------------------------------------
    def account_snapshot(self) -> Account:
        return Account(
            cash=self._cash,
            positions={s: Position(s, p.quantity, p.avg_price) for s, p in self._positions.items()},
        )

    def fill_resting(self, fill_date: str, bars: dict[str, Bar], prev_close: dict[str, float]) -> list[FillEvent]:
        """Fill every resting order against the given bars. Returns events."""
        events: list[FillEvent] = []
        still_resting: list[str] = []
        for coid in self._resting:
            order = self._orders[coid]
            bar = bars.get(order.symbol)
            if bar is None:
                still_resting.append(coid)          # no market this day; keep waiting
                continue
            event = self._fill_one(order, bar, prev_close.get(order.symbol), fill_date)
            events.append(event)
            if not order.is_terminal:
                still_resting.append(coid)
        self._resting = still_resting
        return events

    def _fill_one(self, order: Order, bar: Bar, prev_close: float | None, fill_date: str) -> FillEvent:
        cfg = self._cfg
        ref = bar.open
        if order.side is Side.BUY:
            price = ref * (1 + cfg.slippage_rate)
            # Chase-protection: do not buy into a runaway overnight gap up.
            if prev_close and price > prev_close * (1 + cfg.reject_gap_up):
                pct = cfg.reject_gap_up * 100
                order.transition(OrderState.REJECTED, f"급등 갭 추격매수 거부 (전일 종가 +{pct:.0f}% 초과)")
                return FillEvent(order, None, f"{order.symbol} 매수 거부 (급등 갭 추격 방지)")
        else:
            price = ref * (1 - cfg.slippage_rate)

        price = round(price)   # KRW is integer-priced

        # Liquidity cap -> partial fills.
        cap = max(1, int(bar.volume * cfg.max_volume_fraction))
        want = order.remaining
        if order.side is Side.SELL:
            # cannot sell more than held
            held = self._positions.get(order.symbol, Position(order.symbol)).quantity
            want = min(want, held)
            if want <= 0:
                order.transition(OrderState.CANCELLED, "보유 수량 없음")
                return FillEvent(order, None, f"{order.symbol} 매도 취소 (보유 없음)")
        fill_qty = min(want, cap)

        if order.side is Side.BUY:
            # clip to affordable cash (fee-inclusive)
            affordable = self._max_affordable(price)
            fill_qty = min(fill_qty, affordable)
            if fill_qty <= 0:
                order.transition(OrderState.CANCELLED, "현금 부족")
                return FillEvent(order, None, f"{order.symbol} 매수 취소 (현금 부족)")

        gross = price * fill_qty
        if order.side is Side.BUY:
            fee = round(gross * cfg.commission_rate)
            self._cash -= gross + fee
            self._apply_buy(order.symbol, fill_qty, price)
        else:
            fee = round(gross * (cfg.commission_rate + cfg.sell_tax_rate))
            self._cash += gross - fee
            self._apply_sell(order.symbol, fill_qty, price)

        order.filled_quantity += fill_qty
        order.fee += fee
        # volume-weighted average fill price
        prev_notional = order.avg_fill_price * (order.filled_quantity - fill_qty)
        order.avg_fill_price = (prev_notional + price * fill_qty) / order.filled_quantity

        if order.remaining <= 0:
            order.transition(OrderState.FILLED)
            note = f"{order.symbol} {order.side.value} 전량 체결 {fill_qty:,}주 @ {price:,.0f}"
        else:
            if order.state is OrderState.ACCEPTED:
                order.transition(OrderState.PARTIALLY_FILLED)
            note = f"{order.symbol} {order.side.value} 부분 체결 {fill_qty:,}/{order.quantity:,}주 @ {price:,.0f}"

        fill = Fill(
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=fill_qty,
            price=price,
            fee=fee,
            fill_date=fill_date,
        )
        return FillEvent(order, fill, note)

    def _max_affordable(self, price: float) -> int:
        unit = price * (1 + self._cfg.commission_rate)
        if unit <= 0:
            return 0
        return max(0, int(self._cash / unit))

    def _apply_buy(self, symbol: str, qty: int, price: float) -> None:
        pos = self._positions.setdefault(symbol, Position(symbol))
        new_qty = pos.quantity + qty
        pos.avg_price = (pos.avg_price * pos.quantity + price * qty) / new_qty if new_qty else 0.0
        pos.quantity = new_qty

    def _apply_sell(self, symbol: str, qty: int, price: float) -> None:
        pos = self._positions.setdefault(symbol, Position(symbol))
        self.realized_pnl += (price - pos.avg_price) * qty
        pos.quantity -= qty
        if pos.quantity <= 0:
            pos.quantity = 0
            pos.avg_price = 0.0

    def equity(self, marks: dict[str, float]) -> float:
        """Total account equity = cash + mark-to-market of open positions."""
        mv = sum(p.quantity * marks.get(s, p.avg_price) for s, p in self._positions.items())
        return self._cash + mv
