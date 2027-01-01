from __future__ import annotations

from decimal import Decimal
import unittest

from octo_pulse.broker import PaperBroker
from octo_pulse.consensus import ConsensusRouter
from octo_pulse.demo import synthetic_candles, verify_parity
from octo_pulse.evaluators import EmaCrossEvaluator, RsiRegimeEvaluator
from octo_pulse.events import Candle, EventBus, OrderIntent, Signal


def _candle(ts: int, close: str, *, low: str | None = None, high: str | None = None, open_: str | None = None) -> Candle:
    c = Decimal(close)
    o = Decimal(open_) if open_ is not None else c
    lo = Decimal(low) if low is not None else min(o, c)
    hi = Decimal(high) if high is not None else max(o, c)
    return Candle(symbol="BTC-USD", ts=ts, open=o, high=hi, low=lo, close=c, volume=Decimal("10"))


class EventBusTests(unittest.TestCase):
    def test_fifo_ordering_with_reentrant_publish(self) -> None:
        bus = EventBus()
        seen: list[str] = []

        def on_candle(c: Candle) -> None:
            seen.append(f"c1:{c.ts}")
            bus.publish(Signal(source="a", symbol=c.symbol, ts=c.ts, score=0.5))

        bus.subscribe(Candle, on_candle)
        bus.subscribe(Candle, lambda c: seen.append(f"c2:{c.ts}"))
        bus.subscribe(Signal, lambda s: seen.append(f"s:{s.ts}"))

        bus.publish(_candle(1, "100"))
        self.assertEqual(seen, ["c1:1", "c2:1", "s:1"])

    def test_candle_validation(self) -> None:
        with self.assertRaises(ValueError):
            Candle(symbol="X", ts=1, open=Decimal("10"), high=Decimal("9"), low=Decimal("11"), close=Decimal("10"))
        with self.assertRaises(ValueError):
            Candle(symbol="X", ts=1, open=Decimal("NaN"), high=Decimal("10"), low=Decimal("10"), close=Decimal("10"))


class EvaluatorTests(unittest.TestCase):
    def test_ema_warmup_and_bounds(self) -> None:
        ev = EmaCrossEvaluator(fast=2, slow=4, scale_pct=0.01)
        out = [ev.on_candle(_candle(i, str(100 + i * 2))) for i in range(5)]
        self.assertEqual(out[:3], [None, None, None])
        self.assertIsNotNone(out[3])
        assert out[3] is not None
        self.assertGreater(out[3].score, 0.0)
        self.assertLessEqual(out[3].score, 1.0)

    def test_rsi_warmup_and_regimes(self) -> None:
        ev = RsiRegimeEvaluator(period=3)
        self.assertIsNone(ev.on_candle(_candle(0, "100")))
        self.assertIsNone(ev.on_candle(_candle(1, "101")))
        self.assertIsNone(ev.on_candle(_candle(2, "102")))
        sig_up = ev.on_candle(_candle(3, "103"))
        assert sig_up is not None
        self.assertEqual(sig_up.score, 1.0)

        flat = RsiRegimeEvaluator(period=2)
        for i in range(3):
            res = flat.on_candle(_candle(i, "50"))
        assert res is not None
        self.assertEqual(res.score, 0.0)

        down = RsiRegimeEvaluator(period=2)
        for i, px in enumerate(["100", "90", "80"]):
            res_down = down.on_candle(_candle(i, px))
        assert res_down is not None
        self.assertEqual(res_down.score, -1.0)


class ConsensusTests(unittest.TestCase):
    def test_quorum_blocks_single_indicator_flip(self) -> None:
        router = ConsensusRouter(
            weights={"a": 0.5, "b": 0.5},
            min_quorum=2,
            threshold=0.3,
            order_qty=Decimal("1"),
        )
        router.on_candle(_candle(1, "100"))
        self.assertIsNone(router.on_signal(Signal(source="a", symbol="BTC-USD", ts=1, score=0.9)))
        self.assertIsNone(router.on_signal(Signal(source="b", symbol="BTC-USD", ts=1, score=-0.1)))

        router.on_candle(_candle(2, "101"))
        self.assertIsNone(router.on_signal(Signal(source="a", symbol="BTC-USD", ts=2, score=0.8)))
        intent = router.on_signal(Signal(source="b", symbol="BTC-USD", ts=2, score=0.2))
        self.assertIsNotNone(intent)
        assert intent is not None
        self.assertEqual(intent.side, "buy")

        # Duplicate / stale signals are ignored.
        self.assertIsNone(router.on_signal(Signal(source="a", symbol="BTC-USD", ts=2, score=0.9)))
        self.assertIsNone(router.on_signal(Signal(source="a", symbol="BTC-USD", ts=1, score=0.9)))


class PaperBrokerTests(unittest.TestCase):
    def test_decimal_slippage_and_taker_fee_math(self) -> None:
        broker = PaperBroker(
            initial_cash=Decimal("1000"),
            max_position_qty=Decimal("5"),
            slippage_bps=Decimal("10"),
            taker_fee_bps=Decimal("5"),
        )
        broker.on_candle(_candle(1, "100"))
        intent = OrderIntent(symbol="BTC-USD", ts=1, side="buy", qty=Decimal("2"), order_type="market")
        fill = broker.on_order_intent(intent)
        assert fill is not None
        expected_price = Decimal("100.10")
        expected_fee = Decimal("2") * expected_price * Decimal("5") / Decimal("10000")
        self.assertEqual(fill.price, expected_price)
        self.assertEqual(fill.fee, expected_fee)
        self.assertEqual(broker.cash, Decimal("1000") - (Decimal("2") * expected_price + expected_fee))
        self.assertIsInstance(broker.cash, Decimal)
        self.assertIsInstance(broker.equity(), Decimal)

    def test_limit_order_fill_vs_non_fill(self) -> None:
        broker = PaperBroker(
            initial_cash=Decimal("1000"),
            max_position_qty=Decimal("5"),
            slippage_bps=Decimal("20"),
            maker_fee_bps=Decimal("2"),
            taker_fee_bps=Decimal("10"),
        )
        intent = OrderIntent(
            symbol="BTC-USD",
            ts=1,
            side="buy",
            qty=Decimal("1"),
            order_type="limit",
            limit_price=Decimal("95"),
        )
        self.assertIsNone(broker.on_order_intent(intent))
        self.assertEqual(broker.on_candle(_candle(2, "97", low="96", high="98")), [])
        self.assertEqual(len(broker.pending_orders), 1)

        fills = broker.on_candle(_candle(3, "96", low="94.5", high="97"))
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0].price, Decimal("95"))
        self.assertEqual(fills[0].fee, Decimal("0.0190"))
        self.assertEqual(broker.pending_orders, [])

    def test_stop_loss_trigger_and_gap(self) -> None:
        broker = PaperBroker(
            initial_cash=Decimal("1000"),
            max_position_qty=Decimal("5"),
            slippage_bps=Decimal("10"),
            taker_fee_bps=Decimal("5"),
        )
        broker.on_candle(_candle(1, "100"))
        buy = OrderIntent(
            symbol="BTC-USD",
            ts=1,
            side="buy",
            qty=Decimal("1"),
            order_type="market",
            stop_loss=Decimal("95"),
        )
        broker.on_order_intent(buy)
        # Gap down below stop triggers at candle open (92), not stop (95).
        fills = broker.on_candle(_candle(2, "91", open_="92", low="90", high="93"))
        self.assertEqual(len(fills), 1)
        self.assertEqual(fills[0].tag, "stop_loss")
        self.assertEqual(fills[0].side, "sell")
        self.assertEqual(fills[0].price, Decimal("92") * Decimal("0.999"))
        self.assertNotIn("BTC-USD", broker.positions)
        self.assertNotIn("BTC-USD", broker.stop_losses)

    def test_max_position_and_insufficient_cash_rejection(self) -> None:
        broker = PaperBroker(initial_cash=Decimal("1000"), max_position_qty=Decimal("2"))
        broker.on_candle(_candle(1, "100"))
        self.assertIsNotNone(
            broker.on_order_intent(OrderIntent(symbol="BTC-USD", ts=1, side="buy", qty=Decimal("2"), order_type="market"))
        )
        self.assertIsNone(
            broker.on_order_intent(OrderIntent(symbol="BTC-USD", ts=2, side="buy", qty=Decimal("1"), order_type="market"))
        )
        self.assertEqual(broker.rejections[-1][1], "max_position_exceeded")

        tight = PaperBroker(initial_cash=Decimal("50"), max_position_qty=Decimal("2"))
        tight.on_candle(_candle(1, "100"))
        self.assertIsNone(
            tight.on_order_intent(OrderIntent(symbol="BTC-USD", ts=1, side="buy", qty=Decimal("1"), order_type="market"))
        )
        self.assertEqual(tight.rejections[-1][1], "insufficient_cash")


class ParityTests(unittest.TestCase):
    def test_replay_matches_incremental_paper_bit_for_bit(self) -> None:
        candles = synthetic_candles()
        replay_engine, paper_engine = verify_parity(candles)
        self.assertEqual(replay_engine.trace, paper_engine.trace)
        self.assertGreater(len(replay_engine.broker.fills), 0)


if __name__ == "__main__":
    unittest.main()
