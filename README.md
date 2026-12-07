# BTC Ledger Keeper

A deterministic trend-following trading bot for the make.fun BTC Ledger
competition. Starting from 1.0 BTC, it trades ETH, SOL and RAY against BTC on
15-minute candles: it rides strong uptrends at size, sits in BTC otherwise,
and guards the score — final BTC times one minus worst drawdown — with hard
stops, a trailing exit, an episode circuit breaker and a strict loss budget.
Parameters were selected by walk-forward validation on public market data,
not by fitting the practice window. See [STRATEGY.md](STRATEGY.md) for the
full rationale, signals, sizing, exits and parameter table.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Agusstyo/btc-ledger-keeper/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Agusstyo/btc-ledger-keeper/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## Run

The bot speaks newline-delimited JSON: one candle object per line on stdin,
one action object per line on stdout.

```bash
python3 main.py < candles.ndjson
```

Each input line looks like:

```json
{"asset":"ETH","t":1735689600000,"open":"...","high":"...","low":"...","close":"...","volume":"0"}
```

and each output line is one of `{"action":"hold"}`,
`{"action":"buy","pct":N}` or `{"action":"sell","pct":N}` with `N` a whole
number from 20 to 100. Prices are integer pBTC (10^-12 BTC) per whole asset
unit; decisions fill at the next candle's open and every trade pays 0.3%.
Malformed input lines are answered with hold rather than crashing. Python
3.13, standard library only; fully deterministic (no randomness, no
wall-clock, no network), so repeated runs produce identical action logs.

## Files

- `main.py` — the bot (engine-ledger mirror plus strategy).
- `STRATEGY.md` — strategy explanation and parameter table.
- `LICENSE` — MIT.
