from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable

from octo_pulse.broker import PaperBroker
from octo_pulse.consensus import ConsensusRouter
from octo_pulse.evaluators import EmaCrossEvaluator, RsiRegimeEvaluator
from octo_pulse.events import Candle, EventBus, Fill, OrderIntent, Signal


@dataclass(slots=True)
class Engine:
    bus: EventBus
    broker: PaperBroker
    trace: list[Any]

    def step(self, candle: Candle) -> None:
        self.bus.publish(candle)

    def replay(self, candles: Iterable[Candle]) -> None:
        for candle in candles:
            self.bus.publish(candle)


def build_engine(initial_cash: Decimal = Decimal("10000")) -> Engine:
    bus = EventBus()
    trace: list[Any] = []

    ema = EmaCrossEvaluator(fast=4, slow=9, scale_pct=0.01)
    rsi = RsiRegimeEvaluator(period=8)
    router = ConsensusRouter(
        weights={ema.name: 0.6, rsi.name: 0.4},
        min_quorum=2,
        threshold=0.2,
        order_qty=Decimal("1"),
        order_type="market",
        stop_loss_bps=Decimal("150"),
        bus=bus,
    )
    broker = PaperBroker(
        initial_cash=initial_cash,
        max_position_qty=Decimal("2"),
        slippage_bps=Decimal("5"),
        maker_fee_bps=Decimal("2"),
        taker_fee_bps=Decimal("5"),
        bus=bus,
    )

    for event_type in (Candle, Signal, OrderIntent, Fill):
        bus.subscribe(event_type, trace.append)

    bus.subscribe(Candle, broker.on_candle)
    bus.subscribe(Candle, router.on_candle)

    def _run_ema(candle: Candle) -> None:
        sig = ema.on_candle(candle)
        if sig is not None:
            bus.publish(sig)

    def _run_rsi(candle: Candle) -> None:
        sig = rsi.on_candle(candle)
        if sig is not None:
            bus.publish(sig)

    bus.subscribe(Candle, _run_ema)
    bus.subscribe(Candle, _run_rsi)
    bus.subscribe(Signal, router.on_signal)
    bus.subscribe(OrderIntent, broker.on_order_intent)

    return Engine(bus=bus, broker=broker, trace=trace)


def synthetic_candles(symbol: str = "OCTO-USD") -> list[Candle]:
    closes = [
        "100", "100.5", "101", "100.8", "101.2",
        "101.8", "102.5", "103.4", "104.2", "105.0",
        "105.8", "106.5", "107.2", "107.8", "106.0",
        "103.5", "101.8", "100.2", "99.0", "98.2",
        "97.5", "97.0", "96.8", "97.2", "98.1",
        "99.4", "100.8", "102.0", "103.2", "104.5",
    ]
    candles: list[Candle] = []
    prev = Decimal("100")
    for idx, raw_close in enumerate(closes):
        close = Decimal(raw_close)
        high = max(prev, close) + Decimal("0.6")
        low = min(prev, close) - Decimal("0.6")
        candles.append(
            Candle(
                symbol=symbol,
                ts=1_700_000_000 + idx * 60,
                open=prev,
                high=high,
                low=low,
                close=close,
                volume=Decimal("100"),
            )
        )
        prev = close
    return candles


def verify_parity(candles: list[Candle]) -> tuple[Engine, Engine]:
    replay_engine = build_engine()
    replay_engine.replay(candles)

    paper_engine = build_engine()
    for candle in candles:
        paper_engine.step(candle)

    assert replay_engine.trace == paper_engine.trace, "event trace mismatch"
    assert replay_engine.broker.fills == paper_engine.broker.fills, "fills mismatch"
    assert replay_engine.broker.cash == paper_engine.broker.cash, "cash mismatch"
    assert replay_engine.broker.positions == paper_engine.broker.positions, "positions mismatch"
    assert replay_engine.broker.equity() == paper_engine.broker.equity(), "equity mismatch"
    return replay_engine, paper_engine


def main() -> None:
    candles = synthetic_candles()
    replay_engine, _ = verify_parity(candles)

    signals = sum(1 for e in replay_engine.trace if isinstance(e, Signal))
    intents = sum(1 for e in replay_engine.trace if isinstance(e, OrderIntent))
    print(f"candles={len(candles)} signals={signals} intents={intents} fills={len(replay_engine.broker.fills)}")
    print(f"rejections={len(replay_engine.broker.rejections)}")
    print(f"cash={replay_engine.broker.cash}")
    print(f"positions={replay_engine.broker.positions}")
    print(f"equity={replay_engine.broker.equity()}")
    print("parity=EXACT_MATCH")


if __name__ == "__main__":
    main()
