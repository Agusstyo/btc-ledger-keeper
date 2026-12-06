# BTC Ledger Keeper — strategy

## What is being scored

The bot starts with 1.0 BTC and trades ETH, SOL and RAY against BTC on
15-minute candles (288 steps, three candles per step) inside the make.fun
paper-trading harness. Every trade pays a 0.3% fee and fills at the next
candle's open. At the end, open positions are liquidated at their latest
close, again minus the fee.

The score is:

    score = final BTC x (1 - worst drawdown)

where the drawdown is the worst peak-to-trough fall of the equity curve
(holdings valued at each step's closes). Entries with at least one filled
trade rank above entries with none.

That formula shapes everything. A strategy that makes +10% but suffers a
9% drawdown on the way scores 1.10 x 0.91 = 1.001 — barely better than
doing nothing. A strategy that makes +6% with a 1% worst drawdown scores
1.06 x 0.99 = 1.0494. Gains are worth less than avoided drawdowns, so the
bot is deliberately asymmetric: it only risks capital when the trend is
strong and measurable, sizes down as drawdown grows, and sits in BTC the
rest of the time.

## Posture

- **Ride strong trends with size.** When an asset is in a clear uptrend
  against BTC, the bot buys a large fraction of equity (scaled by
  volatility) and lets a trailing stop, not a profit target, end the trade.
- **Sit in BTC otherwise.** BTC is the numeraire; holding it scores exactly
  1.0 with zero drawdown. Cash is the default position, not a failure.
- **Hard loss budget.** Once total drawdown from the all-time equity peak
  reaches 2%, new entries are blocked except for the strongest signals at
  capped size. A sharper 4% episode drawdown trips a circuit breaker that
  flattens everything and enforces a 12-step cooldown.

## Signals

Per asset, from its own close history (all in BTC terms, so a signal means
"this asset is beating BTC"):

- **EMAs** of span 16, 32 and 96 closes, seeded with the first close.
- **Momentum**: `ret(16)` (4 hours) and `ret(128)` (32 hours).
- **Volatility**: population standard deviation of log returns over the
  last 48 closes, with a 0.004 fallback for thin or flat history.

Two trend states:

- **strong**: `ret(128) >= 3.5%`, price above the 96-EMA, and
  `ret(16) >= 0.8%` — a durable trend that is still moving.
- **up**: `ret(128) >= 1%` and price above the 96-EMA.

Entries require one of:

- a **strong entry** (strong state), or
- an **up entry**: up state with price at or below the 32-EMA minus 0.2% —
  buying a shallow dip inside an uptrend rather than chasing the top, or
- the **eligibility probe** (below).

The asset must also be the strongest of the three by `ret(128)`, unless it
is itself strong — capital follows relative strength instead of spreading
across correlated altcoins. Entries additionally need 24 warmup closes,
an 8-step cooldown after the last exit in that asset, total exposure under
98% of equity, and no entry after step 270 (the window is 288 steps; a
late entry cannot pay for its two fees).

## Sizing

Base size is 70% of equity for a strong entry, 55% for an up entry. It is
then scaled:

- **Volatility scaling**: `size *= 0.005 / max(vol, 0.004)` — quiet assets
  get more size, violent ones less, keeping the BTC-at-risk roughly
  constant.
- **Drawdown scaling**: `size *= clamp(1 - 6 * max(0, dd - 0.01), 0.4, 1)`
  — the deeper the current drawdown past 1%, the smaller new risk.
- The result is rounded and clamped to [20, 92], capped by the remaining
  exposure room under 98%, and capped so the spend never exceeds 98% of
  the BTC actually available after pending buys. Below 20% the trade is
  skipped: a trade that small cannot beat its fees.

When the 2% loss budget is spent, size is additionally capped at 40%.

## Exits

Any exit sells 100% of the position. First match wins:

- **Stop loss**: gain since entry at or below
  `-max(1.5%, 4.5 x vol)`.
- **Trailing stop**: drawdown from the position's peak close at or above
  `max(2.4%, 4.0 x vol)`.
- **Shock exit**: a single-candle fall of 3% or more.
- **Episode breaker**: episode drawdown of 4% or more (also trips the
  entry cooldown).
- **Peak lock**: total drawdown of 1.5% or more while 4-hour momentum is
  negative — protect a profitable run from giving it back.
- **Trend break**: 5 consecutive closes below the 96-EMA with negative
  32-hour momentum.
- **Rotation**: another asset's 32-hour momentum beats this one's by 3.5
  points or more and this asset is not strong — capital moves to the
  leader (the freed BTC can re-enter the leader on its next candle).
- **Time exits**: flatten everything at step 284, and never hold longer
  than 280 steps.

## Drawdown controls

Three layers, from soft to hard:

1. **Sizing shrinks** as drawdown deepens (above), so the bot automatically
   risks less while it is losing.
2. **Loss budget (2%)**: past 2% total drawdown, only strong signals (or
   the probe) may enter, at most 40% size. This bounds how much worse a
   bad window can get from new trades.
3. **Episode breaker (4%)**: a 4% peak-to-trough fall within the current
   episode flattens all positions and blocks entries for 12 steps (3
   hours), then resets the episode peak. This stops a single bad regime
   from compounding.

## Eligibility probe

Entries with at least one filled trade rank above entries with none, so a
bot that never trades in a quiet window finishes behind every bot that
traded and merely broke even. To avoid that trap: if no trade has filled
by step 190, the bot buys the strongest asset by 32-hour momentum (which
must still be positive) at a small probe size (base 20%, volatility
scaled). The usual exits then manage it, and the step-284 flatten closes
it in time. The probe trades a small, bounded fee cost for eligibility in
the ranked field.

## Ledger mirror

The bot keeps an exact integer mirror of the harness ledger: BTC balance
in pBTC, quantities in 10^-12 units, pending orders filled at the next
candle's open, `value(q,p) = floor(q*p/10^12)`,
`afterFee(x) = floor(x*9970/10000)`. Buy sizes are computed from mirrored
equity and capped against BTC available after pending buys, so the engine
never rejects an order the bot expects to fill. Sell orders liquidate the
full position (a 100% sell always covers the held quantity). The mirror is
what makes the sizing and drawdown math honest: every decision uses the
same numbers the scorer will.

## Parameters

| parameter | value |
|---|---|
| ema_fast / ema_mid / ema_slow spans | 16 / 32 / 96 |
| mom_m / mom_l horizons | 16 / 128 |
| vol window | 48 |
| warmup (min closes) | 24 |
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
| episode_dd_cap / dd_cooldown | 0.04 / 12 |
| dd_size_slope / dd_size_floor | 6.0 / 0.4 |
| peak_lock_dd | 0.015 |
| no_entry_after / flatten_at / force_trade_at | 270 / 284 / 190 |
| size clamp | [20, 92]; budget-spent cap 40; sizing vol floor 0.004 |

## Backtest methodology

Parameters were tuned walk-forward, never on the graded window: public
15-minute candles for ETH, SOL and RAY were converted to BTC-quoted
candles (asset price divided by BTC price, scaled to pBTC) and split into
72-hour folds matching the competition window length. The bot was run
against an offline replica of the harness engine (same integer accounting,
fees, next-open fills and drawdown scoring), parameters were selected on
earlier folds and checked on later ones, and the replica's output was
validated against the kit's `grade-local` on the published dataset before
the final parameters were frozen. The emphasis throughout was the score
itself — final BTC times (1 - worst drawdown) — not raw return: several
higher-return parameter sets were rejected because their worst-fold
drawdown cost more score than the extra return bought.

## Worked example

Suppose the bot buys the strongest asset at 70% size and the trend runs
+8% before the trailing stop exits it, with the equity curve never falling
more than 0.8% peak-to-trough along the way. Final BTC is about
1 + 0.70 x 8% minus two 0.3% fees on the traded amount, roughly 1.052, and
the score is 1.052 x (1 - 0.008) = 1.0436.

Contrast a bot that trades twice as often for +12% gross but eats a 6%
drawdown in a whipsaw: 1.12 x 0.94 = 1.0528 before its extra fees — the
extra activity bought almost nothing, and one more bad leg would put it
under water. This is why the entry bar (a 3.5% 32-hour trend, still rising
over 4 hours) is set where it is: in a 72-hour window, only a handful of
moves are large enough to pay two fees and still add score, and the bot
would rather miss a mediocre move than finance a drawdown.

## Failure modes

- **Whipsaw regime**: trends repeatedly start and fail. The stop and
  trend-break exits keep each loss near 1.5–2.5% of the position, the
  entry cooldown slows re-entry, and the loss budget caps total damage;
  the expected outcome is a score slightly below 1.0 rather than a blowup.
- **One asset moons while another is held**: the rotation exit frees the
  capital within a step or two of the momentum gap opening.
- **Gap-down through the stop**: fills happen at the next open, so a
  violent candle can fill below the stop level. Volatility-scaled sizing
  and the 3% shock exit bound, but cannot eliminate, this slippage.
- **Silent window**: if nothing trends, the eligibility probe makes one
  small trade so the entry ranks with the traded field; the cost is
  roughly two fees on a ~20% position.

## Determinism

The bot is a pure function of its input: no randomness, no wall clock, no
network, standard library only. Two runs over the same candle stream
produce byte-identical action logs, which the harness requires. Malformed
input lines are answered with `hold` rather than crashing, so one bad line
never desynchronizes the reply stream.
