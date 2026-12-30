"""The trading engine: drives a daily-bar replay through strategy, risk,
broker, persistence, and alerts.

No look-ahead: a decision made on day D uses only bars up to D, and the
resulting order is filled at D+1's open by the PaperBroker.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import notifier as N
from .broker import Order, OrderState, Side
from .data import Bar
from .paper_broker import ExecConfig, PaperBroker, TransientExchangeError
from .risk import RiskConfig, RiskManager
from .store import Store
from .strategy import Strategy


@dataclass
class EngineConfig:
    symbols: dict[str, str]                 # code -> Korean name
    initial_cash: float
    cash_fraction_per_order: float
    exec_cfg: ExecConfig
    risk_cfg: RiskConfig
    transient_delay_threshold: float
    max_submit_retries: int


@dataclass
class RunStats:
    days: int = 0
    orders: int = 0
    fills: int = 0
    rejects: int = 0
    partials: int = 0
    cancels: int = 0
    duplicates_blocked: int = 0
    retries: int = 0
    daily_halts: int = 0
    kill_switch_tripped: bool = False
    first_day: str | None = None
    last_day: str | None = None
    final_equity: float = 0.0
    alerts: dict[str, int] = field(default_factory=lambda: {"FILL": 0, "DAILY": 0, "HALT": 0, "ERROR": 0})


class Engine:
    def __init__(
        self,
        cfg: EngineConfig,
        prices: dict[str, list[Bar]],
        calendar: list[str],
        broker: PaperBroker,
        risk: RiskManager,
        store: Store,
        notifier: N.Notifier,
        strategy: Strategy,
        log=print,
    ):
        self.cfg = cfg
        self.prices = prices
        self.calendar = calendar
        self.broker = broker
        self.risk = risk
        self.strategy = strategy
        self.store = store
        self.notifier = notifier
        self.log = log
        self.stats = RunStats()
        # per-symbol index pointer + last known close
        self._bars_by_date: dict[str, dict[str, Bar]] = {}
        for code, bars in prices.items():
            for b in bars:
                self._bars_by_date.setdefault(b.date, {})[code] = b
        self._last_close: dict[str, float] = {}
        self._prev_equity: float | None = None

    # ----- public ----------------------------------------------------------
    def run(self, start_after: str | None = None, stop_after: str | None = None) -> RunStats:
        for date in self.calendar:
            if start_after and date <= start_after:
                # already processed in a previous (pre-restart) run -> skip,
                # but keep last_close warm for correct marks.
                for code, bar in self._bars_by_date.get(date, {}).items():
                    self._last_close[code] = bar.close
                continue
            self._process_day(date)
            self.store.set_meta("last_processed_date", date)
            if stop_after and date >= stop_after:
                self.log(f"[중단] {date}까지 처리 후 프로세스 종료 (크래시 시뮬레이션)")
                break
        self.stats.final_equity = self.broker.equity(self._last_close)
        self.stats.last_day = date
        return self.stats

    # ----- per day ----------------------------------------------------------
    def _process_day(self, date: str) -> None:
        self.stats.days += 1
        if self.stats.first_day is None:
            self.stats.first_day = date
        today_bars = self._bars_by_date.get(date, {})
        prev_close = dict(self._last_close)

        self.risk.start_day(date)

        # 1) fill yesterday's resting orders at today's open
        events = self.broker.fill_resting(date, today_bars, prev_close)
        for ev in events:
            self.store.upsert_order(ev.order)
            if ev.fill is not None:
                self.store.insert_fill(ev.fill)
                self.stats.fills += 1
                if ev.order.state is OrderState.PARTIALLY_FILLED:
                    self.stats.partials += 1
                name = self.cfg.symbols.get(ev.fill.symbol, ev.fill.symbol)
                self._alert(N.fill_message(date, ev.note, name, ev.fill.quantity, ev.fill.price, ev.fill.fee))
                self.log(f"[{date}] 체결 {ev.note}")
            elif ev.order.state is OrderState.REJECTED:
                self.stats.rejects += 1
                self.log(f"[{date}] 거부 {ev.note}")
            elif ev.order.state is OrderState.CANCELLED:
                self.stats.cancels += 1
                self.log(f"[{date}] 취소 {ev.note}")

        # 2) mark to market at today's close
        for code, bar in today_bars.items():
            self._last_close[code] = bar.close
        equity = self.broker.equity(self._last_close)
        base = self._prev_equity if self._prev_equity is not None else self.cfg.initial_cash
        day_pnl = equity - base
        cum_pnl = equity - self.cfg.initial_cash

        # 3) risk gates
        alert_kind = self.risk.evaluate_day(date, day_pnl, equity)
        drawdown = self.risk.state.peak_equity - equity
        if alert_kind == "KILL_SWITCH":
            self.stats.kill_switch_tripped = True
            self._alert(N.halt_message(date, "KILL_SWITCH", day_pnl, self.cfg.risk_cfg.max_total_drawdown))
            self.log(f"[{date}] ⛔ 킬스위치 작동 (누적손실 {cum_pnl:,.0f}원, drawdown {drawdown:,.0f}원)")
        elif alert_kind == "DAILY_HALT":
            self.stats.daily_halts += 1
            self._alert(N.halt_message(date, "DAILY_HALT", day_pnl, self.cfg.risk_cfg.daily_loss_limit))
            self.log(f"[{date}] ⛔ 일일 손실 한도 도달 (당일 {day_pnl:,.0f}원) — 당일 매매 중지")

        # 4) persist daily snapshot
        self.store.record_daily(
            date, equity, self.broker.get_cash(), day_pnl, cum_pnl, self.broker.realized_pnl, drawdown
        )
        self.store.save_positions(self.broker.account_snapshot().positions)
        self.store.save_risk_state(self.risk.state)
        self._prev_equity = equity

        # 5) daily summary alert
        positions = []
        for code, p in self.broker.get_positions().items():
            mark = self._last_close.get(code, p.avg_price)
            positions.append((self.cfg.symbols.get(code, code), p.quantity, p.quantity * mark))
        self._alert(N.daily_message(date, equity, day_pnl, cum_pnl, positions))

        # 6) generate tomorrow's orders (unless halted)
        can_trade, _reason = self.risk.can_trade()
        if not can_trade:
            return
        self._generate_orders(date, today_bars, prev_close)

    def _generate_orders(self, date: str, today_bars: dict[str, Bar], prev_close: dict[str, float]) -> None:
        cash = self.broker.get_cash()
        positions = self.broker.account_snapshot().positions
        for code in self.cfg.symbols:
            bar = today_bars.get(code)
            if bar is None:
                continue
            history = [b for b in self.prices[code] if b.date <= date]
            desired = self.strategy.decide(history)
            held = positions.get(code)
            held_qty = held.quantity if held else 0
            held_value = held_qty * bar.close

            side: Side | None = None
            qty = 0
            if desired == "LONG" and held_qty == 0:
                side = Side.BUY
                target_cash = cash * self.cfg.cash_fraction_per_order
                base_qty = int(target_cash / bar.close) if bar.close > 0 else 0
                capped = self.risk.cap_buy_quantity(bar.close, held_value, cash)
                qty = min(base_qty, capped)
            elif desired == "FLAT" and held_qty > 0:
                side = Side.SELL
                qty = held_qty

            if side is None or qty <= 0:
                continue

            coid = f"{date}:{code}:{side.value}"
            order = Order(client_order_id=coid, symbol=code, side=side, quantity=qty, order_date=date)

            change = abs(bar.close / prev_close[code] - 1) if prev_close.get(code) else 0.0
            simulate_delay = change >= self.cfg.transient_delay_threshold
            self._submit_with_retry(order, simulate_delay, date, code)

    def _submit_with_retry(self, order: Order, simulate_delay: bool, date: str, code: str) -> None:
        name = self.cfg.symbols.get(code, code)
        for attempt in range(1, self.cfg.max_submit_retries + 1):
            try:
                result = self.broker.submit(order, simulate_delay=simulate_delay)
            except TransientExchangeError as exc:
                self.stats.retries += 1
                self._alert(N.error_message(
                    date, f"{name} {order.side.value} 주문 접수", str(exc), attempt, self.cfg.max_submit_retries
                ))
                self.log(f"[{date}] ⚠️ 접수 실패 {name} {order.side.value} — "
                         f"재시도 {attempt}/{self.cfg.max_submit_retries}")
                continue
            if result.duplicate:
                self.stats.duplicates_blocked += 1
                self.log(f"[{date}] 중복 주문 차단 {order.client_order_id}")
                return
            self.stats.orders += 1
            self.store.upsert_order(result.order)
            self.log(f"[{date}] 주문 접수 {name} {order.side.value} {order.quantity:,}주 ({order.client_order_id})")
            return
        self.log(f"[{date}] ⚠️ {name} 주문 최종 실패 (재시도 소진)")

    # ----- helpers ----------------------------------------------------------
    def _alert(self, msg: N.Message) -> None:
        self.notifier.send(msg)
        self.stats.alerts[msg.kind] = self.stats.alerts.get(msg.kind, 0) + 1
