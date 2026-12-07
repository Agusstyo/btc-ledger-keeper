# BTC Ledger Keeper — strategy

## What is being scored

The competition hands the bot 1.0 BTC and 288 fifteen-minute steps of
BTC-quoted candles for ETH, SOL and RAY. Every trade pays a 0.3% fee, fills
happen at the next candle's open, and any position still open at the end is
sold at the last close minus the fee. The score is

    score = final BTC x (1 - worst drawdown)

where worst drawdown is the largest peak-to-trough fall of the equity curve.
Entries with at least one filled trade rank above entries with none.

That formula shapes everything below. A strategy that ends at 1.05 BTC after a
10% drawdown scores 0.945 — worse than doing nothing (1.0). Upside only counts
if it is kept. The fee arithmetic points the same way: a round trip costs
about 0.6% before any market move, so a trade needs a real trend behind it,
not a coin-flip wiggle. So the bot is deliberately asymmetric: it takes large
positions only in clearly established uptrends, sits in BTC the rest of the
time, cuts losses quickly, and treats a small loss budget as a hard wall
rather than a suggestion. Concretely, the design target is a handful of
trades per 72-hour window, each with a defined exit, and a worst drawdown
kept in the low single digits so that modest trend gains survive the
`(1 - drawdown)` multiplier instead of being taxed away by it.

## Posture

- **Ride strong trends big, otherwise hold BTC.** Cash (BTC) is the default
  state, not a missed opportunity. In a 72-hour window most 15-minute noise is
  untradeable after a 0.3% fee each way.
- **Hard loss budget.** Once total drawdown from the all-time equity peak
  reaches 2%, new entries are blocked except for the strongest signals (and
  those are size-capped). A separate episode breaker flattens everything and
  pauses entries after a 3% fall from the recent equity peak.
- **One leader at a time.** Entries normally require the asset to be the
  strongest of the three on long-horizon momentum, so capital concentrates in
  the asset actually moving instead of spreading across laggards.

## Signals

Per asset, from its BTC-quoted close history:

- EMAs with spans 16 / 32 / 96 (4h / 8h / 24h), seeded on the first close.
- Momentum: `ret(16)` (4h) and `ret(128)` (32h) close-to-close returns.
- Volatility: population standard deviation of log returns over the last 48
  closes (0.004 fallback when there is too little data or zero variance).

Two trend states:

- **strong**: `ret(128) >= 3.5%`, price above the 96-EMA, and
  `ret(16) >= 0.8%` — a durable uptrend that is still pushing.
- **up**: `ret(128) >= 1.0%` and price above the 96-EMA.

## Entries

An entry needs all of: before step 270, outside the breaker cooldown, at least
12 closes of warmup, at least 8 steps since the last exit in that asset, and
total exposure below 98% of equity. Then one of:

- **strong entry** — the asset is strong;
- **dip entry** — the asset is up and price has pulled back to at most
  `EMA32 x (1 - 0.2%)`, buying the dip inside an uptrend;
- **eligibility probe** — if no trade has filled by step 190, the strongest
  asset with positive long momentum gets a minimal entry so the run qualifies
  as a traded entry instead of an idle one.

Except for strong signals and the probe, the asset must also be the momentum
leader of the three.

## Sizing

Base size is 70% of equity for strong entries, 55% for dip entries, 20% for
the probe. Size is then scaled by `0.005 / max(vol, 0.004)` so quiet assets
get more capital than jumpy ones, and shrunk as drawdown grows:
`clamp(1 - 6 x max(0, drawdown - 1%), 0.4, 1)`. The result is rounded and
clamped to [20, 92], capped at 40 when the loss budget is spent, capped by
remaining exposure room, and capped so the spend never exceeds 98% of
available BTC (the engine rejects overspends). Below 20% the bot holds.

## Exits

Exits are full liquidations (sell 100%), first match wins:

- **Stop**: loss from entry reaches `max(1.5%, 4.5 x vol)`.
- **Trailing stop**: fall from the position's peak close reaches
  `max(2.4%, 4.0 x vol)`.
- **Shock**: a single-candle drop of 3% or more.
- **Episode breaker**: episode drawdown reaches 3% (also trips the cooldown).
- **Trend break**: 5 consecutive closes below the 96-EMA with negative
  32h momentum.
- **Peak lock**: total drawdown at least 1.5% with negative 4h momentum —
  protect a banked peak instead of giving it back.
- **Rotation**: another asset's 32h momentum beats this one's by 3.5 points
  or more and this asset is no longer strong.
- **Time**: position held 280 steps, or step 284 reached (flatten before the
  end so the forced final sale never happens at a bad print).

Pyramiding (adding to winners) is disabled: in validation it raised drawdown
more than final BTC.

## Drawdown controls, together

The controls layer: per-position stops bound single-trade damage; the peak
lock defends accumulated gains; the episode breaker stops trading after a
sharp equity fall and resets the reference peak; the 2% loss budget blocks
fresh risk once the run is meaningfully underwater; and drawdown-scaled
sizing makes every later trade smaller than the last while recovering. The
goal is that no single bad regime can produce the kind of drawdown that
erases the run's gains in the score formula.

## Backtest methodology

Parameters were chosen by walk-forward validation, not by fitting the graded
practice window. Public 15-minute USD candles (BTC, ETH, SOL, RAY) were
converted to BTC-quoted candles (asset USD price divided by BTC USD price,
scaled to pBTC integers) and replayed through a local replica of the
competition engine — same integer accounting, fees, next-open fills and
scoring. The replica was validated by reproducing the local grader's practice
result exactly. Candidate parameters were scored on rolling 72-hour folds
across several months of data with a composite that floors each fold at 0.985
(so one lucky fold cannot dominate) and rewards performance in up-regime
folds, where a trend strategy must earn its keep. Only parameter sets that
improved the composite without breaching a 6% maximum drawdown, and without
giving back more than 1% on the practice window, were shipped. The final
window is future data, so only behaviour that generalises across folds —
trend following with strict loss control — was kept.

## Parameters

| parameter | value |
|---|---|
| ema_fast / ema_mid / ema_slow spans | 16 / 32 / 96 |
| mom_m / mom_l horizons | 16 / 128 |
| vol window | 48 |
| warmup (min closes) | 12 |
| strong_mom_l | 0.035 |
| strong_mom_m | 0.008 |
| up_mom_l | 0.01 |
| dip_depth | 0.002 |
| strong_size / up_size | 70 / 55 |
| max_exposure | 98 |
| vol_ref | 0.005 |
| entry_cooldown | 8 |
| pyramid | disabled (pyramid_gain = 0) |
| stop_base / stop_vol_mult | 0.015 / 4.5 |
| trail_base / trail_vol_mult / trail_gain_scale | 0.024 / 4.0 / 0.0 |
| shock_pct | 0.03 |
| trend_break_steps | 5 |
| rot_margin | 0.035 |
| max_hold | 280 |
| loss_budget | 0.02 |
| episode_dd_cap / dd_cooldown | 0.03 / 12 |
| dd_size_slope / dd_size_floor | 6.0 / 0.4 |
| peak_lock_dd | 0.015 |
| no_entry_after / flatten_at / force_trade_at | 270 / 284 / 190 |
| size clamp | [20, 92]; budget-spent cap 40; sizing vol floor 0.004 |

## Implementation notes

`main.py` is a single standard-library Python file. It mirrors the engine
ledger exactly (integer pBTC, floor division, pending orders filled at the
next open) so its equity, exposure and spend calculations match the grader's.
It is fully deterministic — no randomness, no wall-clock, no network — answers
every input line with exactly one JSON action line, and answers hold on any
malformed line instead of crashing.
