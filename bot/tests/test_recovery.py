"""Restart recovery at the engine level: a run split across a simulated crash
must end in exactly the same state as a single uninterrupted run, with no
double ordering. Uses a deterministic synthetic price series as a fixture
(portfolio numbers come from the real run, not from tests)."""
import math

from tradingbot.data import Bar
from tradingbot.engine import Engine, EngineConfig
from tradingbot.notifier import TelegramFileNotifier
from tradingbot.paper_broker import ExecConfig, PaperBroker
from tradingbot.risk import RiskConfig, RiskManager
from tradingbot.store import Store
from tradingbot.strategy import MovingAverageCross


def _bars(n: int) -> list[Bar]:
    """A deterministic oscillating series that triggers MA crosses both ways."""
    out = []
    for i in range(n):
        base = 10_000 + 2_000 * math.sin(i / 6.0) + 15 * i
        o = round(base)
        c = round(base * (1 + 0.004 * math.cos(i / 3.0)))
        hi = max(o, c) + 50
        lo = min(o, c) - 50
        d = f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}"
        out.append(Bar(d, float(o), float(hi), float(lo), float(c), 5_000_000))
    return out


def _make(tmp_path, name):
    symbols = {"TEST": "테스트종목"}
    bars = _bars(80)
    prices = {"TEST": bars}
    calendar = [b.date for b in bars]
    exec_cfg = ExecConfig()
    risk_cfg = RiskConfig(6_000_000, 3_000_000, 700_000, 8_000_000)
    cfg = EngineConfig(symbols, 20_000_000, 0.25, exec_cfg, risk_cfg, 0.08, 3)
    store = Store(tmp_path / name)
    broker = PaperBroker(cfg.initial_cash, exec_cfg)
    risk = RiskManager(risk_cfg)
    notifier = TelegramFileNotifier(tmp_path / f"{name}.msg")
    engine = Engine(cfg, prices, calendar, broker, risk, store, notifier,
                    MovingAverageCross(5, 20), log=lambda *a: None)
    return cfg, prices, calendar, store, broker, risk, engine


def _final(store, broker):
    cash = round(broker.get_cash(), 2)
    pos = {s: p.quantity for s, p in broker.get_positions().items()}
    norders = store.conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    nfills = store.conn.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
    return cash, pos, norders, nfills


def test_split_run_matches_single_run(tmp_path):
    # Single uninterrupted run.
    _, _, _, store_a, broker_a, _, engine_a = _make(tmp_path, "a.db")
    engine_a.run()
    ref = _final(store_a, broker_a)
    store_a.close()

    # Split run: process first half, "crash", rehydrate, resume.
    cfg, prices, calendar, store_b, broker_b, risk_b, engine_b = _make(tmp_path, "b.db")
    midpoint = calendar[len(calendar) // 2]
    for date in calendar:
        if date > midpoint:
            break
        engine_b._process_day(date)
        store_b.set_meta("last_processed_date", date)
    store_b.save_risk_state(risk_b.state)
    store_b.close()

    # Restart: new process rehydrates and resumes from the persisted point.
    store_c = Store(tmp_path / "b.db")
    broker_c = store_c.rehydrate_broker(cfg.initial_cash, cfg.exec_cfg)
    risk_c = RiskManager(cfg.risk_cfg, store_c.load_risk_state())
    notifier_c = TelegramFileNotifier(tmp_path / "c.msg")
    engine_c = Engine(cfg, prices, calendar, broker_c, risk_c, store_c, notifier_c,
                      MovingAverageCross(5, 20), log=lambda *a: None)
    start_after = store_c.get_meta("last_processed_date")
    engine_c.run(start_after=start_after)

    got = _final(store_c, broker_c)
    assert got == ref                     # identical final state, no double orders
    assert engine_c.stats.duplicates_blocked == 0   # clean resume, nothing reprocessed
    store_c.close()
