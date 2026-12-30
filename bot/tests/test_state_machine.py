"""Order state machine: 요청 -> 접수 -> 체결/부분체결/거부/취소."""
import pytest
from tradingbot.broker import InvalidTransition, Order, OrderState, Side, can_transition


def _order() -> Order:
    return Order(client_order_id="t1", symbol="005930", side=Side.BUY, quantity=10, order_date="2026-01-02")


def test_happy_path_to_filled():
    o = _order()
    assert o.state is OrderState.REQUESTED
    o.transition(OrderState.ACCEPTED)
    o.transition(OrderState.PARTIALLY_FILLED)
    o.transition(OrderState.FILLED)
    assert o.state is OrderState.FILLED
    assert o.is_terminal


def test_reject_from_requested():
    o = _order()
    o.transition(OrderState.REJECTED, reason="테스트 거부")
    assert o.state is OrderState.REJECTED
    assert o.reject_reason == "테스트 거부"
    assert o.is_terminal


@pytest.mark.parametrize(
    "src,dst",
    [
        (OrderState.FILLED, OrderState.CANCELLED),      # terminal cannot move
        (OrderState.REJECTED, OrderState.ACCEPTED),
        (OrderState.REQUESTED, OrderState.FILLED),      # must be accepted first
        (OrderState.REQUESTED, OrderState.PARTIALLY_FILLED),
        (OrderState.PARTIALLY_FILLED, OrderState.REJECTED),
    ],
)
def test_illegal_transitions_blocked(src, dst):
    assert not can_transition(src, dst)
    o = _order()
    o.state = src
    with pytest.raises(InvalidTransition):
        o.transition(dst)


def test_terminal_states_have_no_exits():
    for terminal in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED):
        o = _order()
        o.state = terminal
        for dst in OrderState:
            assert not can_transition(terminal, dst)
