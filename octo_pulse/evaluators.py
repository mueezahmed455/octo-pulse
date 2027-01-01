from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Protocol

from octo_pulse.events import Candle, Signal


def _clamp_unit(value: float) -> float:
    if not math.isfinite(value):
        return 0.0
    if value > 1.0:
        return 1.0
    if value < -1.0:
        return -1.0
    return value


def _safe_price(candle: Candle) -> float | None:
    try:
        price = float(candle.close)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(price) or price <= 0.0:
        return None
    return price


class Evaluator(Protocol):
    name: str

    def on_candle(self, candle: Candle) -> Signal | None: ...


@dataclass(slots=True)
class _EmaState:
    count: int = 0
    fast_sum: float = 0.0
    slow_sum: float = 0.0
    fast_ema: float | None = None
    slow_ema: float | None = None


class EmaCrossEvaluator:
    """Fast/slow EMA spread normalized via tanh into [-1.0, 1.0]."""

    def __init__(
        self,
        fast: int = 5,
        slow: int = 12,
        scale_pct: float = 0.01,
        name: str = "ema_cross",
    ) -> None:
        if fast < 1 or slow <= fast:
            raise ValueError("require 1 <= fast < slow")
        if not math.isfinite(scale_pct) or scale_pct <= 0.0:
            raise ValueError("scale_pct must be finite and > 0")
        self.fast = fast
        self.slow = slow
        self.scale_pct = scale_pct
        self.name = name
        self._fast_k = 2.0 / (fast + 1.0)
        self._slow_k = 2.0 / (slow + 1.0)
        self._states: dict[str, _EmaState] = {}

    def on_candle(self, candle: Candle) -> Signal | None:
        price = _safe_price(candle)
        if price is None:
            return None

        state = self._states.setdefault(candle.symbol, _EmaState())
        state.count += 1

        if state.fast_ema is None:
            state.fast_sum += price
            if state.count == self.fast:
                state.fast_ema = state.fast_sum / self.fast
        else:
            state.fast_ema = price * self._fast_k + state.fast_ema * (1.0 - self._fast_k)

        if state.slow_ema is None:
            state.slow_sum += price
            if state.count == self.slow:
                state.slow_ema = state.slow_sum / self.slow
            else:
                return None
        else:
            state.slow_ema = price * self._slow_k + state.slow_ema * (1.0 - self._slow_k)

        if state.fast_ema is None or state.slow_ema <= 0.0:
            return None

        spread = (state.fast_ema - state.slow_ema) / state.slow_ema
        if not math.isfinite(spread):
            return None
        score = _clamp_unit(math.tanh(spread / self.scale_pct))
        return Signal(
            source=self.name,
            symbol=candle.symbol,
            ts=candle.ts,
            score=score,
            reason=f"ema({self.fast},{self.slow})={spread:.5f}",
        )


@dataclass(slots=True)
class _RsiState:
    prev_close: float | None = None
    deltas: int = 0
    gain_sum: float = 0.0
    loss_sum: float = 0.0
    avg_gain: float | None = None
    avg_loss: float | None = None


class RsiRegimeEvaluator:
    """Wilder RSI mapped linearly from [0, 100] into [-1.0, 1.0]."""

    def __init__(self, period: int = 14, name: str = "rsi_regime") -> None:
        if period < 1:
            raise ValueError("period must be >= 1")
        self.period = period
        self.name = name
        self._states: dict[str, _RsiState] = {}

    def on_candle(self, candle: Candle) -> Signal | None:
        price = _safe_price(candle)
        if price is None:
            return None

        state = self._states.setdefault(candle.symbol, _RsiState())
        if state.prev_close is None:
            state.prev_close = price
            return None

        delta = price - state.prev_close
        state.prev_close = price
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        state.deltas += 1

        if state.avg_gain is None or state.avg_loss is None:
            state.gain_sum += gain
            state.loss_sum += loss
            if state.deltas < self.period:
                return None
            state.avg_gain = state.gain_sum / self.period
            state.avg_loss = state.loss_sum / self.period
        else:
            state.avg_gain = (state.avg_gain * (self.period - 1) + gain) / self.period
            state.avg_loss = (state.avg_loss * (self.period - 1) + loss) / self.period

        if not (math.isfinite(state.avg_gain) and math.isfinite(state.avg_loss)):
            return None

        if state.avg_gain == 0.0 and state.avg_loss == 0.0:
            rsi = 50.0
        elif state.avg_loss == 0.0:
            rsi = 100.0
        elif state.avg_gain == 0.0:
            rsi = 0.0
        else:
            rs = state.avg_gain / state.avg_loss
            rsi = 100.0 - (100.0 / (1.0 + rs))

        score = _clamp_unit((rsi - 50.0) / 50.0)
        return Signal(
            source=self.name,
            symbol=candle.symbol,
            ts=candle.ts,
            score=score,
            reason=f"rsi({self.period})={rsi:.2f}",
        )
