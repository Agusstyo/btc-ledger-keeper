#!/usr/bin/env python3
"""BTC Ledger Keeper: a deterministic paper-trading bot for make.fun.

Reads 15-minute candles (ETH, SOL, RAY quoted in pBTC) on stdin, one JSON
object per line, and answers each line with exactly one JSON action line:
{"action":"hold"}, {"action":"buy","pct":N} or {"action":"sell","pct":N}.

The bot mirrors the harness ledger exactly (integer pBTC accounting, 0.3%
fees, next-open fills) and trades a trend-following strategy with a hard
loss budget: ride strong trends with size, sit in BTC otherwise, and cut
positions quickly when the trend breaks. Standard library only, fully
deterministic: no randomness, no wall clock, no network.
"""

import json
import math
import sys

# --------------------------------------------------------------------------
# Protocol constants
# --------------------------------------------------------------------------

SCALE = 10 ** 12            # pBTC per BTC; quantities use the same scale
START_BTC = 10 ** 12        # 1.0 BTC in pBTC
FEE_NUM = 9970              # afterFee(x) = x * 9970 // 10000  (0.3% fee)
FEE_DEN = 10000
ASSETS = ("ETH", "SOL", "RAY")

# --------------------------------------------------------------------------
# Strategy parameters (see STRATEGY.md for the full table)
# --------------------------------------------------------------------------

EMA_FAST = 16
EMA_MID = 32
EMA_SLOW = 96
MOM_M = 16
MOM_L = 128
VOL_WINDOW = 48
VOL_FALLBACK = 0.004
WARMUP = 24

STRONG_MOM_L = 0.035
STRONG_MOM_M = 0.008
UP_MOM_L = 0.01
DIP_DEPTH = 0.002

STRONG_SIZE = 70
UP_SIZE = 55
SIZE_MIN = 20
SIZE_MAX = 92
BUDGET_SPENT_CAP = 40
MAX_EXPOSURE = 98           # percent of equity
VOL_REF = 0.005
ENTRY_COOLDOWN = 8
PYRAMID_GAIN = 0            # 0 disables pyramiding

STOP_BASE = 0.015
STOP_VOL_MULT = 4.5
TRAIL_BASE = 0.024
TRAIL_VOL_MULT = 4.0
TRAIL_GAIN_SCALE = 0.0
SHOCK_PCT = 0.03
TREND_BREAK_STEPS = 5
ROT_MARGIN = 0.035
MAX_HOLD = 280

LOSS_BUDGET = 0.02
EPISODE_DD_CAP = 0.04
DD_COOLDOWN = 12
DD_SIZE_SLOPE = 6.0
DD_SIZE_FLOOR = 0.4
PEAK_LOCK_DD = 0.015

NO_ENTRY_AFTER = 270
FLATTEN_AT = 284
FORCE_TRADE_AT = 190


def after_fee(x):
    return x * FEE_NUM // FEE_DEN


def value(qty, price):
    return qty * price // SCALE


def clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def parse_price(raw):
    """Parse a pBTC price that may arrive as a string, int or float.

    The protocol sends integer decimal strings, but accepting the other
    JSON number shapes costs nothing and keeps one odd candle from
    silencing the bot for the rest of the window.
    """
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw)
    return int(float(str(raw).strip()))


class Bot:
    """Ledger mirror plus strategy state."""

    def __init__(self):
        # Ledger mirror (integers, exactly as the engine accounts).
        self.btc = START_BTC
        self.qty = {a: 0 for a in ASSETS}
        self.pending = []               # orders waiting for the next open
        self.latest = {}                # asset -> latest close (int pBTC)
        self.trades = 0

        # Market history / indicators (floats).
        self.closes = {a: [] for a in ASSETS}
        self.counts = {a: 0 for a in ASSETS}
        self.ema = {a: {} for a in ASSETS}   # asset -> span -> value
        self._ret_cache = {}            # (asset, n) -> ret, cleared per close

        # Strategy state.
        self.position = {}              # asset -> open position record
        self.last_exit = {}             # asset -> step of last exit
        self.streak = {a: 0 for a in ASSETS}
        self.all_time_peak = START_BTC
        self.episode_peak = START_BTC
        self.breaker_until = 0

    # -- ledger ------------------------------------------------------------

    def equity(self):
        total = self.btc
        for a in ASSETS:
            if self.qty[a] > 0 and a in self.latest:
                total += value(self.qty[a], self.latest[a])
        return total

    def exposure(self):
        eq = self.equity()
        if eq <= 0:
            return 0.0
        held = 0
        for a in ASSETS:
            if self.qty[a] > 0 and a in self.latest:
                held += value(self.qty[a], self.latest[a])
        return held / eq

    def pending_buy_spend(self):
        return sum(o["spend"] for o in self.pending if o["side"] == "buy")

    def pending_sell_qty(self, asset):
        return sum(o["qty"] for o in self.pending
                   if o["side"] == "sell" and o["asset"] == asset)

    def apply_pending(self, asset, open_price, step, close_price):
        """Fill pending orders for `asset` at this candle's open."""
        still = []
        for order in self.pending:
            if order["asset"] != asset:
                still.append(order)
                continue
            if order["side"] == "buy":
                bought = after_fee(order["spend"]) * SCALE // open_price
                self.btc -= order["spend"]
                if bought > 0:
                    self.qty[asset] += bought
                    self.trades += 1
                    pos = self.position.get(asset)
                    if pos is not None and not pos["filled"]:
                        pos["entry_price"] = float(open_price)
                        pos["entry_step"] = step
                        pos["peak_close"] = float(close_price)
                        pos["filled"] = True
                elif asset in self.position and not self.position[asset]["filled"]:
                    del self.position[asset]
            else:  # sell
                sold = order["qty"]
                self.btc += after_fee(value(sold, open_price))
                self.qty[asset] -= sold
                self.trades += 1
        self.pending = still

    # -- indicators ----------------------------------------------------------

    def record_close(self, asset, close_int):
        self.latest[asset] = close_int
        hist = self.closes[asset]
        hist.append(float(close_int))
        self._ret_cache = {k: v for k, v in self._ret_cache.items()
                           if k[0] != asset}
        emas = self.ema[asset]
        for span in (EMA_FAST, EMA_MID, EMA_SLOW):
            if span in emas:
                k = 2.0 / (span + 1)
                emas[span] = hist[-1] * k + emas[span] * (1.0 - k)
            else:
                emas[span] = hist[-1]

    def ret(self, asset, n):
        key = (asset, n)
        cached = self._ret_cache.get(key)
        if cached is not None:
            return cached
        hist = self.closes[asset]
        if len(hist) < 2:
            result = 0.0
        else:
            m = min(n, len(hist) - 1)
            result = hist[-1] / hist[-1 - m] - 1.0
        self._ret_cache[key] = result
        return result

    def vol(self, asset):
        hist = self.closes[asset]
        if len(hist) < 3:
            return VOL_FALLBACK
        window = hist[-VOL_WINDOW:]
        rets = [math.log(window[i] / window[i - 1])
                for i in range(1, len(window))]
        if not rets:
            return VOL_FALLBACK
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        sd = math.sqrt(var)
        return sd if sd > 0.0 else VOL_FALLBACK

    # -- decision ------------------------------------------------------------

    def step_index(self):
        if self.counts.get("ETH", 0) > 0:
            return self.counts["ETH"] - 1
        return max(self.counts.values()) - 1

    def decide(self, asset, open_int, close_int):
        step = self.step_index()
        hist = self.closes[asset]
        last = hist[-1]
        eq = self.equity()

        # Equity peaks and drawdowns.
        if eq > self.all_time_peak:
            self.all_time_peak = eq
        if eq > self.episode_peak:
            self.episode_peak = eq
        total_dd = 1.0 - eq / self.all_time_peak if self.all_time_peak else 0.0
        episode_dd = 1.0 - eq / self.episode_peak if self.episode_peak else 0.0

        # Drawdown breaker: cool off after a sharp episode loss.
        if episode_dd >= EPISODE_DD_CAP and step >= self.breaker_until:
            self.breaker_until = step + DD_COOLDOWN
            self.episode_peak = eq

        ret_l = self.ret(asset, MOM_L)
        ret_m = self.ret(asset, MOM_M)
        ema_mid = self.ema[asset][EMA_MID]
        ema_slow = self.ema[asset][EMA_SLOW]
        vol = self.vol(asset)
        strong = (ret_l >= STRONG_MOM_L and last > ema_slow
                  and ret_m >= STRONG_MOM_M)
        up = ret_l >= UP_MOM_L and last > ema_slow

        # ---- exits ------------------------------------------------------
        if self.qty[asset] > 0 and asset in self.position:
            pos = self.position[asset]
            if last > pos["peak_close"]:
                pos["peak_close"] = last
            gain = last / pos["entry_price"] - 1.0
            stop = max(STOP_BASE, STOP_VOL_MULT * vol)
            trail = (max(TRAIL_BASE, TRAIL_VOL_MULT * vol)
                     + TRAIL_GAIN_SCALE * max(0.0, gain))
            trail_dd = 1.0 - last / pos["peak_close"]
            last_ret = last / hist[-2] - 1.0 if len(hist) >= 2 else 0.0
            held = step - pos["entry_step"]

            if last < ema_slow and ret_l < 0.0:
                self.streak[asset] += 1
            else:
                self.streak[asset] = 0

            other_best = None
            for a in ASSETS:
                if a != asset and self.closes[a]:
                    r = self.ret(a, MOM_L)
                    if other_best is None or r > other_best:
                        other_best = r

            exit_now = (
                gain <= -stop
                or trail_dd >= trail
                or last_ret <= -SHOCK_PCT
                or episode_dd >= EPISODE_DD_CAP
                or step >= FLATTEN_AT
                or held >= MAX_HOLD
                or (total_dd >= PEAK_LOCK_DD and ret_m < 0.0)
                or self.streak[asset] >= TREND_BREAK_STEPS
                or (other_best is not None
                    and other_best - ret_l >= ROT_MARGIN and not strong)
            )
            if exit_now:
                want = eq  # sell 100%
                sell_qty = want * SCALE // close_int
                sell_qty = min(sell_qty,
                               self.qty[asset] - self.pending_sell_qty(asset))
                if sell_qty > 0:
                    self.pending.append(
                        {"asset": asset, "side": "sell", "qty": sell_qty})
                self.last_exit[asset] = step
                del self.position[asset]
                self.streak[asset] = 0
                return {"action": "sell", "pct": 100}

            # Pyramid into a winning strong trend (disabled by default).
            if (PYRAMID_GAIN > 0 and gain >= PYRAMID_GAIN and strong
                    and step < NO_ENTRY_AFTER and step >= self.breaker_until
                    and total_dd < LOSS_BUDGET and not pos["pyramided"]):
                size = self.size_buy(STRONG_SIZE, vol, total_dd, eq)
                if size >= SIZE_MIN:
                    pos["pyramided"] = True
                    return self.place_buy(asset, size, eq, close_int,
                                          pyramiding=True)
            return {"action": "hold"}

        # ---- entries ------------------------------------------------------
        if self.qty[asset] > 0 or asset in self.position:
            return {"action": "hold"}
        if step >= NO_ENTRY_AFTER or step < self.breaker_until:
            return {"action": "hold"}
        if len(hist) < WARMUP:
            return {"action": "hold"}
        if step - self.last_exit.get(asset, -10 ** 9) < ENTRY_COOLDOWN:
            return {"action": "hold"}
        if self.exposure() * 100.0 >= MAX_EXPOSURE:
            return {"action": "hold"}

        rets_l = {a: self.ret(a, MOM_L) for a in ASSETS if self.closes[a]}
        is_argmax = ret_l >= max(rets_l.values())
        strong_entry = strong
        up_entry = up and last <= ema_mid * (1.0 - DIP_DEPTH)
        force = (self.trades == 0 and step >= FORCE_TRADE_AT
                 and is_argmax and ret_l > 0.0)

        budget_spent = total_dd >= LOSS_BUDGET
        if budget_spent and not (strong_entry or force):
            return {"action": "hold"}
        if not (strong_entry or up_entry or force):
            return {"action": "hold"}
        if not (is_argmax or strong or force):
            return {"action": "hold"}

        base = STRONG_SIZE if strong else UP_SIZE
        if force and not (strong_entry or up_entry):
            base = 20
        size = self.size_buy(base, vol, total_dd, eq)
        if budget_spent:
            size = min(size, BUDGET_SPENT_CAP)
        if size < SIZE_MIN:
            return {"action": "hold"}
        return self.place_buy(asset, size, eq, close_int)

    def size_buy(self, base, vol, total_dd, eq):
        """Volatility- and drawdown-scaled buy size, capped by room and BTC."""
        size = base * (VOL_REF / max(vol, VOL_FALLBACK))
        size *= clamp(1.0 - DD_SIZE_SLOPE * max(0.0, total_dd - 0.01),
                      DD_SIZE_FLOOR, 1.0)
        size = int(round(size))
        size = int(clamp(size, SIZE_MIN, SIZE_MAX))
        room = MAX_EXPOSURE - self.exposure() * 100.0
        size = min(size, int(room))
        avail = self.btc - self.pending_buy_spend()
        if eq > 0 and eq * size // 100 > avail * 98 // 100:
            size = (avail * 98 // 100) * 100 // eq
        return size

    def place_buy(self, asset, size, eq, close_int, pyramiding=False):
        spend = eq * size // 100
        if spend <= 0:
            return {"action": "hold"}
        self.pending.append({"asset": asset, "side": "buy", "spend": spend})
        if not pyramiding:
            self.position[asset] = {
                "entry_price": float(close_int),
                "entry_step": self.step_index(),
                "peak_close": float(close_int),
                "pyramided": False,
                "filled": False,
            }
        return {"action": "buy", "pct": size}

    # -- per-line handling ---------------------------------------------------

    def handle(self, line):
        obj = json.loads(line)
        asset = obj["asset"]
        if asset not in self.qty:
            return {"action": "hold"}
        open_int = parse_price(obj["open"])
        close_int = parse_price(obj["close"])
        if open_int <= 0 or close_int <= 0:
            return {"action": "hold"}
        self.counts[asset] += 1
        step = self.step_index()
        self.apply_pending(asset, open_int, step, close_int)
        self.record_close(asset, close_int)
        return self.decide(asset, open_int, close_int)


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            action = bot.handle(line)
        except Exception:
            action = {"action": "hold"}
        out.write(json.dumps(action, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
