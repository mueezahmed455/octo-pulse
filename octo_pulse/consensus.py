from __future__ import annotations

from decimal import Decimal
import math

from octo_pulse.events import Candle, EventBus, OrderIntent, OrderType, Side, Signal

_BPS = Decimal("10000")
_ONE = Decimal("1")


class ConsensusRouter:
    """Combines weighted evaluator signals only when a directional quorum agrees."""

    def __init__(
        self,
        weights: dict[str, float],
        *,
        min_quorum: int,
        threshold: float,
        order_qty: Decimal,
        order_type: OrderType = "market",
        limit_offset_bps: Decimal = Decimal("0"),
        stop_loss_bps: Decimal | None = None,
        bus: EventBus | None = None,
    ) -> None:
        if not weights:
            raise ValueError("weights must be non-empty")
        for src, w in weights.items():
            if not math.isfinite(w) or w <= 0.0:
                raise ValueError(f"weight for {src!r} must be finite and > 0")
        if min_quorum < 1 or min_quorum > len(weights):
            raise ValueError("min_quorum must be within [1, len(weights)]")
        if not math.isfinite(threshold) or not (0.0 < threshold <= 1.0):
            raise ValueError("threshold must be finite and within (0.0, 1.0]")
        if order_qty <= 0:
            raise ValueError("order_qty must be > 0")
        if limit_offset_bps < 0:
            raise ValueError("limit_offset_bps must be >= 0")
        if stop_loss_bps is not None and stop_loss_bps <= 0:
            raise ValueError("stop_loss_bps must be > 0")

        self.weights = dict(weights)
        self.min_quorum = min_quorum
        self.threshold = threshold
        self.order_qty = order_qty
        self.order_type = order_type
        self.limit_offset_bps = limit_offset_bps
        self.stop_loss_bps = stop_loss_bps
        self._bus = bus

        self._last_close: dict[str, Decimal] = {}
        self._current_ts: dict[str, int] = {}
        self._buckets: dict[str, dict[str, Signal]] = {}
        self._emitted_ts: dict[str, int] = {}

    def on_candle(self, candle: Candle) -> None:
        self._last_close[candle.symbol] = candle.close

    def on_signal(self, signal: Signal) -> OrderIntent | None:
        if signal.source not in self.weights:
            return None

        sym = signal.symbol
        prev_ts = self._current_ts.get(sym)
        if prev_ts is not None and signal.ts < prev_ts:
            return None
        if prev_ts != signal.ts:
            self._current_ts[sym] = signal.ts
            self._buckets[sym] = {}

        if self._emitted_ts.get(sym) == signal.ts:
            return None

        bucket = self._buckets[sym]
        bucket[signal.source] = signal
        if len(bucket) < self.min_quorum:
            return None

        total_weight = sum(self.weights[src] for src in bucket)
        weighted_score = sum(self.weights[src] * s.score for src, s in bucket.items()) / total_weight

        side: Side | None = None
        if weighted_score >= self.threshold:
            if sum(1 for s in bucket.values() if s.score > 0.0) >= self.min_quorum:
                side = "buy"
        elif weighted_score <= -self.threshold:
            if sum(1 for s in bucket.values() if s.score < 0.0) >= self.min_quorum:
                side = "sell"

        if side is None:
            return None

        ref_price = self._last_close.get(sym)
        limit_price: Decimal | None = None
        stop_loss: Decimal | None = None
        if ref_price is not None:
            if self.order_type == "limit":
                mult = (_ONE - self.limit_offset_bps / _BPS) if side == "buy" else (_ONE + self.limit_offset_bps / _BPS)
                limit_price = ref_price * mult
            if self.stop_loss_bps is not None:
                base = limit_price if limit_price is not None else ref_price
                stop_mult = (_ONE - self.stop_loss_bps / _BPS) if side == "buy" else (_ONE + self.stop_loss_bps / _BPS)
                stop_loss = base * stop_mult
        elif self.order_type == "limit":
            return None

        self._emitted_ts[sym] = signal.ts
        intent = OrderIntent(
            symbol=sym,
            ts=signal.ts,
            side=side,
            qty=self.order_qty,
            order_type=self.order_type,
            limit_price=limit_price,
            stop_loss=stop_loss,
            tag=f"consensus:{weighted_score:.4f}",
        )
        if self._bus is not None:
            self._bus.publish(intent)
        return intent
