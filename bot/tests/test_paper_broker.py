"""PaperBroker fill simulation: slippage, commission, sell tax, partial fills,
rejects, and sell clipping."""
from tradingbot.broker import Order, OrderState, Side
from tradingbot.data import Bar
from tradingbot.paper_broker import ExecConfig, PaperBroker, TransientExchangeError


def _cfg(**over) -> ExecConfig:
    cfg = ExecConfig(commission_rate=0.00015, sell_tax_rate=0.0018, slippage_rate=0.001,
                     max_volume_fraction=0.0005, reject_gap_up=0.09)
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


def _buy(qty, coid="b"):
    return Order(client_order_id=coid, symbol="005930", side=Side.BUY, quantity=qty, order_date="2026-01-02")


def test_buy_fill_applies_slippage_and_commission():
    broker = PaperBroker(10_000_000, _cfg())
    broker.submit(_buy(10))
    bar = Bar("2026-01-03", open=100_000, high=101_000, low=99_000, close=100_500, volume=10_000_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 100_000})
    o = broker.get_order("b")
    assert o.state is OrderState.FILLED
    # buy price = round(100000 * 1.001) = 100100
    assert o.avg_fill_price == 100_100
    assert o.fee == round(100_100 * 10 * 0.00015)     # commission only on buy
    # cash reduced by gross + fee
    assert broker.get_cash() == 10_000_000 - (100_100 * 10) - o.fee


def test_sell_applies_tax_plus_commission():
    broker = PaperBroker(10_000_000, _cfg())
    # seed a position by buying first
    broker.submit(_buy(10, "b1"))
    bar = Bar("2026-01-03", open=100_000, high=101_000, low=99_000, close=100_500, volume=10_000_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 100_000})
    sell = Order("s1", "005930", Side.SELL, 10, "2026-01-05")
    broker.submit(sell)
    bar2 = Bar("2026-01-06", open=110_000, high=111_000, low=109_000, close=110_500, volume=10_000_000)
    broker.fill_resting("2026-01-06", {"005930": bar2}, {"005930": 100_500})
    o = broker.get_order("s1")
    sell_price = round(110_000 * (1 - 0.001))          # 109890
    assert o.avg_fill_price == sell_price
    assert o.fee == round(sell_price * 10 * (0.00015 + 0.0018))   # commission + tax
    assert broker.get_positions().get("005930") is None   # flat


def test_partial_fill_when_exceeding_volume_cap():
    # cap = int(volume * max_volume_fraction) = int(2000 * 0.01) = 20
    broker = PaperBroker(10_000_000_000, _cfg(max_volume_fraction=0.01))
    broker.submit(_buy(100))
    bar = Bar("2026-01-03", open=1_000, high=1_010, low=990, close=1_005, volume=2_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 1_000})
    o = broker.get_order("b")
    assert o.state is OrderState.PARTIALLY_FILLED
    assert o.filled_quantity == 20
    assert o.remaining == 80
    # resting remainder fills on the next bar
    bar2 = Bar("2026-01-04", open=1_000, high=1_010, low=990, close=1_005, volume=2_000)
    broker.fill_resting("2026-01-04", {"005930": bar2}, {"005930": 1_005})
    assert broker.get_order("b").filled_quantity == 40


def test_reject_on_gap_up():
    broker = PaperBroker(10_000_000, _cfg(reject_gap_up=0.09))
    broker.submit(_buy(5))
    # open 120000 vs prev close 100000 -> +20% gap, fill price > +9% -> reject
    bar = Bar("2026-01-03", open=120_000, high=121_000, low=119_000, close=120_500, volume=10_000_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 100_000})
    o = broker.get_order("b")
    assert o.state is OrderState.REJECTED
    assert "급등 갭" in o.reject_reason


def test_sell_cannot_exceed_holdings():
    broker = PaperBroker(10_000_000, _cfg())
    broker.submit(_buy(3, "b1"))
    bar = Bar("2026-01-03", open=100_000, high=101_000, low=99_000, close=100_500, volume=10_000_000)
    broker.fill_resting("2026-01-03", {"005930": bar}, {"005930": 100_000})
    sell = Order("s1", "005930", Side.SELL, 10, "2026-01-05")   # try to sell more than held
    broker.submit(sell)
    bar2 = Bar("2026-01-06", open=100_000, high=101_000, low=99_000, close=100_500, volume=10_000_000)
    broker.fill_resting("2026-01-06", {"005930": bar2}, {"005930": 100_500})
    o = broker.get_order("s1")
    assert o.filled_quantity == 3                       # clipped to holdings
    assert broker.get_positions().get("005930") is None


def test_transient_error_then_success_on_retry():
    broker = PaperBroker(10_000_000, _cfg())
    order = _buy(5, "r1")
    # first attempt raises, modelling a transient exchange delay
    try:
        broker.submit(order, simulate_delay=True)
        raised = False
    except TransientExchangeError:
        raised = True
    assert raised
    # retry succeeds and creates exactly one order
    res = broker.submit(order, simulate_delay=True)
    assert res.duplicate is False
    assert res.order.state is OrderState.ACCEPTED
    assert len(broker._orders) == 1
