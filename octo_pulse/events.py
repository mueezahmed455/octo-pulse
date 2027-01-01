from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
import math
from typing import Any, Callable, Literal, TypeVar

Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]

T = TypeVar("T")
Handler = Callable[[Any], None]


def _require_finite_decimal(name: str, value: Decimal, *, positive: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if positive and value <= 0:
        raise ValueError(f"{name} must be > 0")
    if not positive and value < 0:
        raise ValueError(f"{name} must be >= 0")


@dataclass(frozen=True, slots=True)
class Candle:
    symbol: str
    ts: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol must be non-empty")
        _require_finite_decimal("open", self.open, positive=True)
        _require_finite_decimal("high", self.high, positive=True)
        _require_finite_decimal("low", self.low, positive=True)
        _require_finite_decimal("close", self.close, positive=True)
        _require_finite_decimal("volume", self.volume)
        if self.low > self.high:
            raise ValueError("low must be <= high")
        if not (self.low <= self.open <= self.high and self.low <= self.close <= self.high):
            raise ValueError("open and close must be within [low, high]")


@dataclass(frozen=True, slots=True)
class Signal:
    source: str
    symbol: str
    ts: int
    score: float
    reason: str = ""

    def __post_init__(self) -> None:
        if not self.source or not self.symbol:
            raise ValueError("source and symbol must be non-empty")
        if not math.isfinite(self.score) or not (-1.0 <= self.score <= 1.0):
            raise ValueError("score must be finite and within [-1.0, 1.0]")


@dataclass(frozen=True, slots=True)
class OrderIntent:
    symbol: str
    ts: int
    side: Side
    qty: Decimal
    order_type: OrderType
    limit_price: Decimal | None = None
    stop_loss: Decimal | None = None
    tag: str = ""

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol must be non-empty")
        if self.side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        if self.order_type not in ("market", "limit"):
            raise ValueError("order_type must be 'market' or 'limit'")
        _require_finite_decimal("qty", self.qty, positive=True)
        if self.order_type == "limit":
            if self.limit_price is None:
                raise ValueError("limit_price is required for limit orders")
            _require_finite_decimal("limit_price", self.limit_price, positive=True)
        elif self.limit_price is not None:
            raise ValueError("limit_price is only valid for limit orders")
        if self.stop_loss is not None:
            _require_finite_decimal("stop_loss", self.stop_loss, positive=True)


@dataclass(frozen=True, slots=True)
class Fill:
    order_id: int
    symbol: str
    ts: int
    side: Side
    order_type: OrderType
    qty: Decimal
    price: Decimal
    fee: Decimal
    tag: str = ""

    def __post_init__(self) -> None:
        _require_finite_decimal("qty", self.qty, positive=True)
        _require_finite_decimal("price", self.price, positive=True)
        _require_finite_decimal("fee", self.fee)


class EventBus:
    """Deterministic synchronous FIFO pub/sub shared by replay and paper modes."""

    def __init__(self) -> None:
        self._handlers: dict[type[Any], list[Handler]] = {}
        self._queue: deque[Any] = deque()
        self._dispatching = False

    def subscribe(self, event_type: type[T], handler: Callable[[T], None]) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    def publish(self, event: Any) -> None:
        self._queue.append(event)
        if self._dispatching:
            return
        self._dispatching = True
        try:
            while self._queue:
                current = self._queue.popleft()
                for handler in self._handlers.get(type(current), ()):
                    handler(current)
        finally:
            self._dispatching = False
