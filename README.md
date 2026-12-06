# BTC Ledger Keeper

A deterministic paper-trading bot for the make.fun "BTC Ledger" competition: it trades ETH, SOL and RAY against BTC on 15-minute candles, riding strong BTC-relative trends with volatility-scaled size while a hard loss budget and drawdown breaker keep the worst peak-to-trough fall — half of the score — under control. When no trend is worth the fees, it simply holds BTC.

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Agusstyo/btc-ledger-keeper/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Agusstyo/btc-ledger-keeper/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

## How to run

The bot reads one JSON candle per line on stdin and answers each line with one JSON action line (`hold`, `buy` or `sell`, with a whole-number `pct` of 20–100 for trades):

```sh
python3 main.py < candles.ndjson
```

Example input line:

```json
{"asset":"ETH","t":1735689600000,"open":"10000000000","high":"10100000000","low":"9900000000","close":"10050000000","volume":"0"}
```

Example output lines:

```json
{"action":"hold"}
{"action":"buy","pct":70}
{"action":"sell","pct":100}
```

Python 3.13, standard library only. The bot is fully deterministic — the same candle stream always produces the same action log — and exits promptly when stdin closes.

## Files

- `main.py` — the bot: an exact integer mirror of the harness ledger plus the trend-following strategy.
- `STRATEGY.md` — the strategy write-up required by the competition.
- `LICENSE` — MIT, written by the make.fun kit init.

## Protocol notes

- Input: 288 steps of 15-minute candles, one line per asset per step in ETH, SOL, RAY order; prices are integer pBTC (10^-12 BTC) per whole asset unit.
- Decisions fill at the next candle's open of the same asset; every trade pays 0.3%.
- Score = final BTC x (1 - worst drawdown), so the bot treats avoiding drawdown as worth more than chasing the last percent of a move.

## Strategy

See [STRATEGY.md](STRATEGY.md) for the full description: the scoring formula, signals, sizing, exits, drawdown controls, the eligibility probe, the parameter table, and the backtest methodology.
