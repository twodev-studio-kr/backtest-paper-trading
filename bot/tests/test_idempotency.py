"""Duplicate-order prevention via the client_order_id idempotency key,
including after a simulated restart (rehydrate from SQLite)."""
from tradingbot.broker import Order, Side
from tradingbot.data import Bar
from tradingbot.paper_broker import ExecConfig, PaperBroker
from tradingbot.store import Store


def _broker() -> PaperBroker:
    return PaperBroker(initial_cash=10_000_000, cfg=ExecConfig())


def _order(coid="d1") -> Order:
    return Order(client_order_id=coid, symbol="005930", side=Side.BUY, quantity=5, order_date="2026-01-02")


def test_same_key_submitted_twice_is_single_order():
    broker = _broker()
    r1 = broker.submit(_order())
    r2 = broker.submit(_order())          # same client_order_id
    assert r1.duplicate is False
    assert r2.duplicate is True
    assert r2.order is r1.order           # same underlying order object
    assert len(broker._orders) == 1       # no second order created
    assert len(broker._resting) == 1


def test_duplicate_not_filled_twice():
    broker = _broker()
    broker.submit(_order())
    broker.submit(_order())               # duplicate blocked
    bar = Bar("2026-01-03", open=1000, high=1100, low=990, close=1050, volume=1_000_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 1000})
    pos = broker.get_positions()["005930"]
    assert pos.quantity == 5              # filled once, not ten


def test_restart_recovery_no_double_order(tmp_path):
    """After a crash+restart, resubmitting the same order must not re-order."""
    db = tmp_path / "t.db"
    store = Store(db)

    # First process: submit + fill, persist everything.
    broker = PaperBroker(initial_cash=10_000_000, cfg=ExecConfig())
    res = broker.submit(_order("2026-01-02:005930:매수"))
    store.upsert_order(res.order)
    bar = Bar("2026-01-03", open=1000, high=1100, low=990, close=1050, volume=1_000_000)
    for ev in broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 1000}):
        store.upsert_order(ev.order)
        if ev.fill:
            store.insert_fill(ev.fill)
    store.save_positions(broker.get_positions())
    cash_before = broker.get_cash()
    qty_before = broker.get_positions()["005930"].quantity
    store.close()

    # Second process: rehydrate and replay the SAME order id.
    store2 = Store(db)
    broker2 = store2.rehydrate_broker(initial_cash=10_000_000, cfg=ExecConfig())
    assert broker2.get_cash() == cash_before                 # state restored
    assert broker2.get_positions()["005930"].quantity == qty_before
    again = broker2.submit(_order("2026-01-02:005930:매수"))  # same key
    assert again.duplicate is True
    assert broker2.get_positions()["005930"].quantity == qty_before  # no double buy
    store2.close()
