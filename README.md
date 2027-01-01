# octo-pulse

[![CI](https://github.com/mueezahmed455/octo-pulse/actions/workflows/ci.yml/badge.svg)](https://github.com/mueezahmed455/octo-pulse/actions/workflows/ci.yml)

Synchronous, event-driven paper-trading core in pure Python 3 stdlib (3.10+).

Proves exact bit-for-bit backtest-to-paper parity on a single deterministic `EventBus`:

- **`octo_pulse/events.py`**: validated `Candle`, `Signal`, `OrderIntent`, `Fill` events and a FIFO `EventBus`.
- **`octo_pulse/evaluators.py`**: `Evaluator` protocol with warm-up-gated, NaN-safe `EmaCrossEvaluator` and `RsiRegimeEvaluator` (scores in `[-1.0, 1.0]`).
- **`octo_pulse/consensus.py`**: `ConsensusRouter` combining weighted scores with a minimum agreement quorum to filter single-indicator flips.
- **`octo_pulse/broker.py`**: `PaperBroker` simulating market and limit orders with exact `Decimal` money math, bps slippage, maker/taker fees, position caps, and stop-loss triggers.
- **`octo_pulse/demo.py`**: runs a synthetic history in batch replay mode vs. incremental candle-by-candle mode and asserts exact equality.

## Run

```bash
python3 -m unittest discover -v
python3 -m octo_pulse.demo
```

## Scope

This repository is a synchronous event-driven paper-trading core proving backtest-to-paper parity on a single event bus. Live exchange WebSockets, async I/O, and Postgres/Parquet storage are future adapters. Nothing here guarantees trading profitability.
