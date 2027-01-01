from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from octo_pulse.events import Candle, EventBus, Fill, OrderIntent, OrderType, Side

_BPS = Decimal("10000")
_ZERO = Decimal("0")
_ONE = Decimal("1")


def _require_decimal(name: str, value: Decimal, *, positive: bool = False) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if positive and value <= _ZERO:
        raise ValueError(f"{name} must be > 0")
    if not positive and value < _ZERO:
        raise ValueError(f"{name} must be >= 0")


@dataclass(frozen=True, slots=True)
class _PendingOrder:
    order_id: int
    intent: OrderIntent


class PaperBroker:
    """Exact Decimal paper broker with market/limit fills, bps fees/slippage, caps, and stops."""

    def __init__(
        self,
        initial_cash: Decimal,
        max_position_qty: Decimal,
        *,
        slippage_bps: Decimal = _ZERO,
        maker_fee_bps: Decimal = _ZERO,
        taker_fee_bps: Decimal = _ZERO,
        bus: EventBus | None = None,
    ) -> None:
        _require_decimal("initial_cash", initial_cash, positive=True)
        _require_decimal("max_position_qty", max_position_qty, positive=True)
        _require_decimal("slippage_bps", slippage_bps)
        _require_decimal("maker_fee_bps", maker_fee_bps)
        _require_decimal("taker_fee_bps", taker_fee_bps)

        self.cash: Decimal = initial_cash
        self.max_position_qty: Decimal = max_position_qty
        self.slippage_bps: Decimal = slippage_bps
        self.maker_fee_bps: Decimal = maker_fee_bps
        self.taker_fee_bps: Decimal = taker_fee_bps
        self._bus = bus

        self.positions: dict[str, Decimal] = {}
        self.stop_losses: dict[str, Decimal] = {}
        self.last_prices: dict[str, Decimal] = {}
        self.pending_orders: list[_PendingOrder] = []
        self.fills: list[Fill] = []
        self.rejections: list[tuple[OrderIntent, str]] = []
        self._next_order_id = 1

    def on_candle(self, candle: Candle) -> list[Fill]:
        sym = candle.symbol
        self.last_prices[sym] = candle.close
        created: list[Fill] = []

        pos = self.positions.get(sym, _ZERO)
        stop = self.stop_losses.get(sym)
        if stop is not None and pos != _ZERO:
            if pos > _ZERO and candle.low <= stop:
                base = candle.open if candle.open < stop else stop
                fill = self._execute(
                    order_id=self._alloc_id(),
                    symbol=sym,
                    ts=candle.ts,
                    side="sell",
                    order_type="market",
                    qty=pos,
                    raw_price=base,
                    slippage_bps=self.slippage_bps,
                    fee_bps=self.taker_fee_bps,
                    stop_loss=None,
                    tag="stop_loss",
                    intent=None,
                )
                if fill is not None:
                    created.append(fill)
            elif pos < _ZERO and candle.high >= stop:
                base = candle.open if candle.open > stop else stop
                fill = self._execute(
                    order_id=self._alloc_id(),
                    symbol=sym,
                    ts=candle.ts,
                    side="buy",
                    order_type="market",
                    qty=-pos,
                    raw_price=base,
                    slippage_bps=self.slippage_bps,
                    fee_bps=self.taker_fee_bps,
                    stop_loss=None,
                    tag="stop_loss",
                    intent=None,
                )
                if fill is not None:
                    created.append(fill)

        remaining: list[_PendingOrder] = []
        for pending in self.pending_orders:
            intent = pending.intent
            if intent.symbol != sym or intent.limit_price is None:
                remaining.append(pending)
                continue
            triggered = (
                (intent.side == "buy" and candle.low <= intent.limit_price)
                or (intent.side == "sell" and candle.high >= intent.limit_price)
            )
            if not triggered:
                remaining.append(pending)
                continue
            fill = self._execute(
                order_id=pending.order_id,
                symbol=sym,
                ts=candle.ts,
                side=intent.side,
                order_type="limit",
                qty=intent.qty,
                raw_price=intent.limit_price,
                slippage_bps=_ZERO,
                fee_bps=self.maker_fee_bps,
                stop_loss=intent.stop_loss,
                tag=intent.tag,
                intent=intent,
            )
            if fill is not None:
                created.append(fill)

        self.pending_orders = remaining
        return created

    def on_order_intent(self, intent: OrderIntent) -> Fill | None:
        if not self._within_position_cap(intent.symbol, intent.side, intent.qty):
            self.rejections.append((intent, "max_position_exceeded"))
            return None

        if intent.order_type == "limit":
            self.pending_orders.append(_PendingOrder(self._alloc_id(), intent))
            return None

        price = self.last_prices.get(intent.symbol)
        if price is None:
            self.rejections.append((intent, "no_market_price"))
            return None

        return self._execute(
            order_id=self._alloc_id(),
            symbol=intent.symbol,
            ts=intent.ts,
            side=intent.side,
            order_type="market",
            qty=intent.qty,
            raw_price=price,
            slippage_bps=self.slippage_bps,
            fee_bps=self.taker_fee_bps,
            stop_loss=intent.stop_loss,
            tag=intent.tag,
            intent=intent,
        )

    def equity(self, mark_prices: dict[str, Decimal] | None = None) -> Decimal:
        prices = self.last_prices if mark_prices is None else mark_prices
        total = self.cash
        for sym, qty in self.positions.items():
            if qty != _ZERO:
                if sym not in prices:
                    raise KeyError(f"missing mark price for {sym!r}")
                total += qty * prices[sym]
        return total

    def _alloc_id(self) -> int:
        oid = self._next_order_id
        self._next_order_id += 1
        return oid

    def _within_position_cap(self, symbol: str, side: Side, qty: Decimal) -> bool:
        current = self.positions.get(symbol, _ZERO)
        projected = current + qty if side == "buy" else current - qty
        return abs(projected) <= self.max_position_qty

    def _execute(
        self,
        *,
        order_id: int,
        symbol: str,
        ts: int,
        side: Side,
        order_type: OrderType,
        qty: Decimal,
        raw_price: Decimal,
        slippage_bps: Decimal,
        fee_bps: Decimal,
        stop_loss: Decimal | None,
        tag: str,
        intent: OrderIntent | None,
    ) -> Fill | None:
        if intent is not None and not self._within_position_cap(symbol, side, qty):
            self.rejections.append((intent, "max_position_exceeded"))
            return None

        slip_mult = (_ONE + slippage_bps / _BPS) if side == "buy" else (_ONE - slippage_bps / _BPS)
        fill_price = raw_price * slip_mult
        if fill_price <= _ZERO:
            if intent is not None:
                self.rejections.append((intent, "invalid_fill_price"))
            return None

        notional = qty * fill_price
        fee = notional * fee_bps / _BPS

        if side == "buy":
            total_cost = notional + fee
            if total_cost > self.cash:
                if intent is not None:
                    self.rejections.append((intent, "insufficient_cash"))
                return None
            self.cash -= total_cost
            new_pos = self.positions.get(symbol, _ZERO) + qty
        else:
            self.cash += notional - fee
            new_pos = self.positions.get(symbol, _ZERO) - qty

        if new_pos == _ZERO:
            self.positions.pop(symbol, None)
            self.stop_losses.pop(symbol, None)
        else:
            self.positions[symbol] = new_pos
            if stop_loss is not None:
                self.stop_losses[symbol] = stop_loss

        fill = Fill(
            order_id=order_id,
            symbol=symbol,
            ts=ts,
            side=side,
            order_type=order_type,
            qty=qty,
            price=fill_price,
            fee=fee,
            tag=tag,
        )
        self.fills.append(fill)
        if self._bus is not None:
            self._bus.publish(fill)
        return fill
