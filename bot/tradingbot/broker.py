"""Broker abstraction and the order state machine.

The ``Broker`` interface is deliberately minimal so that a real adapter (e.g.
한국투자증권 Open API, 키움 REST) could implement the same methods later. This
package ships ONLY the abstract interface and a paper (simulated) broker — no
code here calls any real brokerage endpoint.
"""
from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace


class Side(enum.Enum):
    BUY = "매수"
    SELL = "매도"


class OrderState(enum.Enum):
    """Order lifecycle states (요청 -> 접수 -> 체결/부분체결/거부/취소)."""

    REQUESTED = "요청"
    ACCEPTED = "접수"
    PARTIALLY_FILLED = "부분체결"
    FILLED = "체결"
    REJECTED = "거부"
    CANCELLED = "취소"


# Allowed state transitions. Any transition not listed is a programming error.
_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.REQUESTED: {OrderState.ACCEPTED, OrderState.REJECTED, OrderState.CANCELLED},
    OrderState.ACCEPTED: {
        OrderState.PARTIALLY_FILLED,
        OrderState.FILLED,
        OrderState.REJECTED,
        OrderState.CANCELLED,
    },
    OrderState.PARTIALLY_FILLED: {OrderState.FILLED, OrderState.CANCELLED},
    OrderState.FILLED: set(),
    OrderState.REJECTED: set(),
    OrderState.CANCELLED: set(),
}


def can_transition(src: OrderState, dst: OrderState) -> bool:
    return dst in _TRANSITIONS[src]


class InvalidTransition(Exception):
    """Raised when an order is moved between states illegally."""


@dataclass
class Order:
    """A single order and its running state.

    ``client_order_id`` is the idempotency key: two submissions carrying the
    same key refer to the same order and must never produce two real orders.
    """

    client_order_id: str
    symbol: str
    side: Side
    quantity: int                 # requested quantity (shares)
    order_date: str               # date the order was requested (YYYY-MM-DD)
    limit_price: float | None = None
    state: OrderState = OrderState.REQUESTED
    filled_quantity: int = 0
    avg_fill_price: float = 0.0
    fee: float = 0.0              # commission + tax accumulated
    reject_reason: str | None = None
    broker_order_id: str | None = None

    def transition(self, dst: OrderState, reason: str | None = None) -> None:
        if not can_transition(self.state, dst):
            raise InvalidTransition(f"{self.state.value} -> {dst.value} 불가 ({self.client_order_id})")
        self.state = dst
        if reason:
            self.reject_reason = reason

    @property
    def remaining(self) -> int:
        return self.quantity - self.filled_quantity

    @property
    def is_terminal(self) -> bool:
        return self.state in (OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED)


@dataclass
class Fill:
    """An execution against an order."""

    client_order_id: str
    symbol: str
    side: Side
    quantity: int
    price: float
    fee: float
    fill_date: str

    @property
    def gross(self) -> float:
        return self.price * self.quantity


@dataclass
class Position:
    """Net position for one symbol (long-only in this strategy set)."""

    symbol: str
    quantity: int = 0
    avg_price: float = 0.0        # average cost basis

    def market_value(self, price: float) -> float:
        return self.quantity * price

    def unrealized(self, price: float) -> float:
        return (price - self.avg_price) * self.quantity


@dataclass
class SubmitResult:
    """Outcome of ``submit`` — either a fresh order or the duplicate it matched."""

    order: Order
    duplicate: bool = False


@dataclass
class Account:
    """Broker-side cash + positions snapshot (used for reconciliation)."""

    cash: float
    positions: dict[str, Position] = field(default_factory=dict)

    def copy(self) -> Account:
        return Account(cash=self.cash, positions={s: replace(p) for s, p in self.positions.items()})


class Broker(ABC):
    """Abstract broker. A real adapter would implement these against its API."""

    @abstractmethod
    def submit(self, order: Order) -> SubmitResult:
        """Accept (or reject) an order. Idempotent on ``client_order_id``."""

    @abstractmethod
    def cancel(self, client_order_id: str) -> bool:
        """Cancel a resting (non-terminal) order. Returns True if cancelled."""

    @abstractmethod
    def get_order(self, client_order_id: str) -> Order | None:
        ...

    @abstractmethod
    def get_positions(self) -> dict[str, Position]:
        """Authoritative broker-side positions (for reconciliation)."""

    @abstractmethod
    def get_cash(self) -> float:
        ...
