"""SQLite persistence for orders, fills, positions, daily PnL, and risk state.

The store is also what makes restart recovery possible: a fresh process can
rehydrate the broker and risk manager from here and resume without re-ordering.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .broker import Order, OrderState, Position, Side
from .paper_broker import ExecConfig, PaperBroker
from .risk import RiskState

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    client_order_id TEXT PRIMARY KEY,
    broker_order_id TEXT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    order_date TEXT NOT NULL,
    state TEXT NOT NULL,
    filled_quantity INTEGER NOT NULL,
    avg_fill_price REAL NOT NULL,
    fee REAL NOT NULL,
    reject_reason TEXT
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    price REAL NOT NULL,
    fee REAL NOT NULL,
    fill_date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY,
    quantity INTEGER NOT NULL,
    avg_price REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_pnl (
    date TEXT PRIMARY KEY,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    day_pnl REAL NOT NULL,
    cum_pnl REAL NOT NULL,
    realized_pnl REAL NOT NULL,
    drawdown REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS risk_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    halted_today INTEGER NOT NULL,
    kill_switch INTEGER NOT NULL,
    halt_date TEXT,
    peak_equity REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Store:
    def __init__(self, db_file: str | Path):
        self.db_file = str(db_file)
        Path(self.db_file).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_file)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ----- meta ------------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    # ----- orders / fills --------------------------------------------------
    def upsert_order(self, o: Order) -> None:
        self.conn.execute(
            """INSERT INTO orders(client_order_id, broker_order_id, symbol, side, quantity, order_date,
                                  state, filled_quantity, avg_fill_price, fee, reject_reason)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(client_order_id) DO UPDATE SET
                 broker_order_id=excluded.broker_order_id, state=excluded.state,
                 filled_quantity=excluded.filled_quantity, avg_fill_price=excluded.avg_fill_price,
                 fee=excluded.fee, reject_reason=excluded.reject_reason""",
            (o.client_order_id, o.broker_order_id, o.symbol, o.side.value, o.quantity, o.order_date,
             o.state.value, o.filled_quantity, o.avg_fill_price, o.fee, o.reject_reason),
        )
        self.conn.commit()

    def insert_fill(self, f) -> None:
        self.conn.execute(
            "INSERT INTO fills(client_order_id, symbol, side, quantity, price, fee, fill_date) VALUES(?,?,?,?,?,?,?)",
            (f.client_order_id, f.symbol, f.side.value, f.quantity, f.price, f.fee, f.fill_date),
        )
        self.conn.commit()

    def save_positions(self, positions: dict[str, Position]) -> None:
        self.conn.execute("DELETE FROM positions")
        self.conn.executemany(
            "INSERT INTO positions(symbol, quantity, avg_price) VALUES(?,?,?)",
            [(p.symbol, p.quantity, p.avg_price) for p in positions.values() if p.quantity != 0],
        )
        self.conn.commit()

    def record_daily(self, date, equity, cash, day_pnl, cum_pnl, realized_pnl, drawdown) -> None:
        self.conn.execute(
            """INSERT INTO daily_pnl(date, equity, cash, day_pnl, cum_pnl, realized_pnl, drawdown)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(date) DO UPDATE SET equity=excluded.equity, cash=excluded.cash,
                 day_pnl=excluded.day_pnl, cum_pnl=excluded.cum_pnl,
                 realized_pnl=excluded.realized_pnl, drawdown=excluded.drawdown""",
            (date, equity, cash, day_pnl, cum_pnl, realized_pnl, drawdown),
        )
        self.conn.commit()

    def save_risk_state(self, s: RiskState) -> None:
        self.conn.execute(
            """INSERT INTO risk_state(id, halted_today, kill_switch, halt_date, peak_equity)
               VALUES(1,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET halted_today=excluded.halted_today,
                 kill_switch=excluded.kill_switch, halt_date=excluded.halt_date,
                 peak_equity=excluded.peak_equity""",
            (int(s.halted_today), int(s.kill_switch), s.halt_date, s.peak_equity),
        )
        self.conn.commit()

    def record_message(self, ts: str, kind: str, title: str, body: str) -> None:
        self.conn.execute(
            "INSERT INTO messages(ts, kind, title, body) VALUES(?,?,?,?)", (ts, kind, title, body)
        )
        self.conn.commit()

    # ----- recovery --------------------------------------------------------
    def load_risk_state(self) -> RiskState | None:
        row = self.conn.execute("SELECT * FROM risk_state WHERE id=1").fetchone()
        if not row:
            return None
        return RiskState(
            halted_today=bool(row["halted_today"]),
            kill_switch=bool(row["kill_switch"]),
            halt_date=row["halt_date"],
            peak_equity=row["peak_equity"],
        )

    def rehydrate_broker(self, initial_cash: float, cfg: ExecConfig) -> PaperBroker:
        """Rebuild a PaperBroker from persisted orders/fills so a restarted
        process holds the exact same state and will not double-order."""
        broker = PaperBroker(initial_cash=initial_cash, cfg=cfg)
        # Replay fills to rebuild cash/positions/realized PnL.
        for row in self.conn.execute("SELECT * FROM fills ORDER BY id"):
            side = Side.BUY if row["side"] == Side.BUY.value else Side.SELL
            price, qty, fee = row["price"], row["quantity"], row["fee"]
            if side is Side.BUY:
                broker._cash -= price * qty + fee
                broker._apply_buy(row["symbol"], qty, price)
            else:
                broker._cash += price * qty - fee
                broker._apply_sell(row["symbol"], qty, price)
        # Restore orders (so duplicate client_order_ids are recognised).
        max_seq = 0
        for row in self.conn.execute("SELECT * FROM orders"):
            o = Order(
                client_order_id=row["client_order_id"],
                symbol=row["symbol"],
                side=Side.BUY if row["side"] == Side.BUY.value else Side.SELL,
                quantity=row["quantity"],
                order_date=row["order_date"],
                state=OrderState(row["state"]),
                filled_quantity=row["filled_quantity"],
                avg_fill_price=row["avg_fill_price"],
                fee=row["fee"],
                reject_reason=row["reject_reason"],
                broker_order_id=row["broker_order_id"],
            )
            broker._orders[o.client_order_id] = o
            if o.broker_order_id and o.broker_order_id.startswith("PB"):
                max_seq = max(max_seq, int(o.broker_order_id[2:]))
            if not o.is_terminal:
                broker._resting.append(o.client_order_id)
        broker._seq = max_seq
        return broker
