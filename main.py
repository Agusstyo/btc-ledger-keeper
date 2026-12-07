#!/usr/bin/env python3
"""BTC Ledger Keeper: deterministic trend-following bot for make.fun BTC Ledger.

Reads 15-minute candles (ETH/SOL/RAY, BTC-quoted pBTC prices) on stdin, one JSON
object per line, and answers every line with exactly one JSON action line:
{"action":"hold"} or {"action":"buy","pct":N} or {"action":"sell","pct":N}.

The bot mirrors the engine ledger exactly (integer pBTC accounting, 0.3% fees,
next-open fills) and trades an asymmetric trend strategy: ride strong trends at
size, sit in BTC otherwise, with hard drawdown controls because the score is
final BTC x (1 - worst drawdown). Fully deterministic: no randomness, no
wall-clock, no network. Python 3.13 standard library only.
"""

import json
import math
import sys

SCALE = 10 ** 12
START_BTC = 10 ** 12
ASSET_ORDER = ("ETH", "SOL", "RAY")

# --- parameters (see STRATEGY.md) ---
EMA_FAST = 16
EMA_MID = 32
EMA_SLOW = 96
MOM_M = 16
MOM_L = 128
VOL_WINDOW = 48
WARMUP = 12
STRONG_MOM_L = 0.035
STRONG_MOM_M = 0.008
UP_MOM_L = 0.01
DIP_DEPTH = 0.002
STRONG_SIZE = 70
UP_SIZE = 55
MAX_EXPOSURE = 98.0
VOL_REF = 0.005
VOL_FLOOR = 0.004
ENTRY_COOLDOWN = 8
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
EPISODE_DD_CAP = 0.03
DD_COOLDOWN = 12
DD_SIZE_SLOPE = 6.0
DD_SIZE_FLOOR = 0.4
PEAK_LOCK_DD = 0.015
NO_ENTRY_AFTER = 270
FLATTEN_AT = 284
FORCE_TRADE_AT = 190
SIZE_MIN = 20
SIZE_MAX = 92
BUDGET_SPENT_CAP = 40
PYRAMID_ENABLED = False


def after_fee(x):
    return (x * 9970) // 10000


def value(qty, price):
    return (qty * price) // SCALE


def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


class Bot:
    def __init__(self):
        self.btc = START_BTC
        self.qty = {}
        self.pending = []  # dicts: asset, kind ("buy"/"sell"), spend, qty
        self.latest = {}  # asset -> int close (pBTC)
        self.history = {}  # asset -> list of float closes
        self.ema = {}  # asset -> {span: float}
        self.counts = {}  # asset -> candles seen
        self.trades = 0
        self.positions = {}  # asset -> dict or None
        self.last_exit = {}
        self.streak = {}
        self.all_time_peak = float(START_BTC)
        self.episode_peak = float(START_BTC)
        self.breaker_until = 0

    # ---------- ledger helpers ----------
    def equity(self):
        total = self.btc
        for asset, q in self.qty.items():
            if q > 0 and asset in self.latest:
                total += value(q, self.latest[asset])
        return total

    def pending_buy_spend(self):
        return sum(p["spend"] for p in self.pending if p["kind"] == "buy")

    def pending_sell_qty(self, asset):
        return sum(
            p["qty"] for p in self.pending
            if p["kind"] == "sell" and p["asset"] == asset
        )

    def has_pending_buy(self, asset):
        return any(
            p["kind"] == "buy" and p["asset"] == asset for p in self.pending
        )

    def exposure(self, eq):
        if eq <= 0:
            return 0.0
        held = 0
        for asset, q in self.qty.items():
            if q > 0 and asset in self.latest:
                held += value(q, self.latest[asset])
        return held / eq

    # ---------- indicators ----------
    def ret(self, asset, n):
        closes = self.history.get(asset) or []
        if len(closes) < 2:
            return 0.0
        k = min(n, len(closes) - 1)
        base = closes[-1 - k]
        if base == 0:
            return 0.0
        return closes[-1] / base - 1.0

    def vol(self, asset):
        closes = (self.history.get(asset) or [])[-VOL_WINDOW:]
        if len(closes) < 3:
            return VOL_FLOOR
        rets = []
        for i in range(1, len(closes)):
            prev = closes[i - 1]
            cur = closes[i]
            if prev > 0 and cur > 0:
                rets.append(math.log(cur / prev))
        if len(rets) < 2:
            return VOL_FLOOR
        mean = math.fsum(rets) / len(rets)
        var = math.fsum((r - mean) ** 2 for r in rets) / len(rets)
        sd = math.sqrt(var)
        if sd == 0.0:
            return VOL_FLOOR
        return sd

    def argmax_ret_l(self):
        best_asset = None
        best_val = None
        ordered = [a for a in ASSET_ORDER if a in self.history]
        ordered += [a for a in self.history if a not in ASSET_ORDER]
        for asset in ordered:
            if len(self.history[asset]) < 2:
                continue
            r = self.ret(asset, MOM_L)
            if best_val is None or r > best_val:
                best_val = r
                best_asset = asset
        return best_asset

    # ---------- main per-candle step ----------
    def on_candle(self, asset, open_px, close_px):
        self.counts[asset] = self.counts.get(asset, 0) + 1
        eth_count = self.counts.get("ETH", 0)
        if eth_count > 0:
            step = eth_count - 1
        else:
            step = max(self.counts.values()) - 1

        # 1. apply pending orders for this asset at this open
        remaining = []
        for order in self.pending:
            if order["asset"] != asset:
                remaining.append(order)
                continue
            if order["kind"] == "buy":
                spend = order["spend"]
                gained = 0
                if open_px > 0:
                    gained = (after_fee(spend) * SCALE) // open_px
                self.btc -= spend
                self.qty[asset] = self.qty.get(asset, 0) + gained
                if gained > 0:
                    self.trades += 1
                    pos = self.positions.get(asset)
                    if pos is not None and not pos["filled"]:
                        pos["entry_price"] = float(open_px)
                        pos["entry_step"] = step
                        pos["filled"] = True
                else:
                    pos = self.positions.get(asset)
                    if pos is not None and not pos["filled"]:
                        self.positions[asset] = None
            else:  # sell
                sold = min(order["qty"], self.qty.get(asset, 0))
                if sold > 0:
                    self.btc += after_fee(value(sold, open_px))
                    self.qty[asset] = self.qty.get(asset, 0) - sold
                    self.trades += 1
        self.pending = remaining

        # 2. record close + indicators
        self.latest[asset] = close_px
        hist = self.history.setdefault(asset, [])
        close_f = float(close_px)
        hist.append(close_f)
        spans = self.ema.setdefault(asset, {})
        for span in (EMA_FAST, EMA_MID, EMA_SLOW):
            if span in spans:
                k = 2.0 / (span + 1)
                spans[span] += k * (close_f - spans[span])
            else:
                spans[span] = close_f

        pos = self.positions.get(asset)
        if pos is not None and pos["filled"]:
            if pos["peak_close"] is None:
                pos["peak_close"] = close_f
            elif close_f > pos["peak_close"]:
                pos["peak_close"] = close_f

        # 3. equity, peaks, breaker
        eq = self.equity()
        eq_f = float(eq)
        if eq_f > self.all_time_peak:
            self.all_time_peak = eq_f
        if eq_f > self.episode_peak:
            self.episode_peak = eq_f
        total_dd = 0.0
        if self.all_time_peak > 0:
            total_dd = 1.0 - eq_f / self.all_time_peak
        episode_dd = 0.0
        if self.episode_peak > 0:
            episode_dd = 1.0 - eq_f / self.episode_peak
        if episode_dd >= EPISODE_DD_CAP and step >= self.breaker_until:
            self.breaker_until = step + DD_COOLDOWN
            self.episode_peak = eq_f

        # 4. signals for this asset
        last = close_f
        ema_mid = spans[EMA_MID]
        ema_slow = spans[EMA_SLOW]
        ret_m = self.ret(asset, MOM_M)
        ret_l = self.ret(asset, MOM_L)
        vol = self.vol(asset)
        strong = (
            ret_l >= STRONG_MOM_L and last > ema_slow and ret_m >= STRONG_MOM_M
        )
        up = ret_l >= UP_MOM_L and last > ema_slow

        holding = self.qty.get(asset, 0) > 0

        if holding:
            return self._exit_decision(
                asset, step, eq, last, ret_m, ret_l, vol, strong,
                ema_slow, total_dd, episode_dd,
            )
        return self._entry_decision(
            asset, step, eq, last, ret_m, ret_l, vol, strong, up,
            ema_mid, total_dd,
        )

    def _exit_decision(self, asset, step, eq, last, ret_m, ret_l, vol,
                       strong, ema_slow, total_dd, episode_dd):
        pos = self.positions.get(asset)
        if pos is None or not pos["filled"]:
            pos = {
                "entry_price": last,
                "entry_step": step,
                "peak_close": last,
                "pyramided": False,
                "filled": True,
            }
            self.positions[asset] = pos
        entry_price = pos["entry_price"]
        peak_close = pos["peak_close"] if pos["peak_close"] is not None else last
        gain = (last / entry_price - 1.0) if entry_price > 0 else 0.0
        stop = max(STOP_BASE, STOP_VOL_MULT * vol)
        trail = max(TRAIL_BASE, TRAIL_VOL_MULT * vol) + TRAIL_GAIN_SCALE * max(0.0, gain)
        trail_dd = (1.0 - last / peak_close) if peak_close > 0 else 0.0
        closes = self.history[asset]
        last_ret = 0.0
        if len(closes) >= 2 and closes[-2] > 0:
            last_ret = closes[-1] / closes[-2] - 1.0

        if last < ema_slow and ret_l < 0:
            self.streak[asset] = self.streak.get(asset, 0) + 1
        else:
            self.streak[asset] = 0

        exit_now = False
        if gain <= -stop:
            exit_now = True
        elif trail_dd >= trail:
            exit_now = True
        elif last_ret <= -SHOCK_PCT:
            exit_now = True
        elif episode_dd >= EPISODE_DD_CAP:
            exit_now = True
        elif step >= FLATTEN_AT:
            exit_now = True
        elif step - pos["entry_step"] >= MAX_HOLD:
            exit_now = True
        elif total_dd >= PEAK_LOCK_DD and ret_m < 0:
            exit_now = True
        elif self.streak.get(asset, 0) >= TREND_BREAK_STEPS:
            exit_now = True
        elif not strong:
            # rotation: leave a fading position for a clearly stronger asset.
            # Iterate in the fixed engine order so the scan is deterministic
            # regardless of dict insertion order.
            best_other = None
            ordered = [a for a in ASSET_ORDER if a in self.history]
            ordered += [a for a in self.history if a not in ASSET_ORDER]
            for other in ordered:
                if other == asset or len(self.history[other]) < 2:
                    continue
                r = self.ret(other, MOM_L)
                if best_other is None or r > best_other:
                    best_other = r
            if best_other is not None and best_other - ret_l >= ROT_MARGIN:
                exit_now = True

        if exit_now:
            close_int = self.latest[asset]
            want = eq  # sell 100%
            qty_sell = 0
            if close_int > 0:
                qty_sell = (want * SCALE) // close_int
            room = self.qty.get(asset, 0) - self.pending_sell_qty(asset)
            qty_sell = min(qty_sell, max(room, 0))
            self.pending.append(
                {"asset": asset, "kind": "sell", "spend": 0, "qty": qty_sell}
            )
            self.last_exit[asset] = step
            self.positions[asset] = None
            self.streak[asset] = 0
            return {"action": "sell", "pct": 100}

        # Pyramiding is disabled in the shipped parameters: walk-forward
        # validation showed adds on strength raised drawdown more than final
        # BTC, so a winning position is simply held until an exit fires.
        if not PYRAMID_ENABLED:
            return {"action": "hold"}
        return {"action": "hold"}

    def _entry_decision(self, asset, step, eq, last, ret_m, ret_l, vol,
                        strong, up, ema_mid, total_dd):
        hold = {"action": "hold"}
        if eq <= 0:
            return hold
        if self.has_pending_buy(asset):
            return hold
        if step >= NO_ENTRY_AFTER:
            return hold
        if step < self.breaker_until:
            return hold
        if len(self.history.get(asset, [])) < WARMUP:
            return hold
        if step - self.last_exit.get(asset, -10 ** 9) < ENTRY_COOLDOWN:
            return hold
        expo = self.exposure(eq)
        if expo * 100.0 >= MAX_EXPOSURE:
            return hold

        strong_entry = strong
        up_entry = up and last <= ema_mid * (1.0 - DIP_DEPTH)
        best = self.argmax_ret_l()
        force = (
            self.trades == 0
            and step >= FORCE_TRADE_AT
            and asset == best
            and ret_l > 0
        )

        budget_spent = total_dd >= LOSS_BUDGET
        if budget_spent and not (strong_entry or force):
            return hold
        if not (strong_entry or up_entry or force):
            return hold
        if not (asset == best or strong or force):
            return hold

        if force and not (strong_entry or up_entry):
            size = 20.0
        else:
            size = float(STRONG_SIZE if strong else UP_SIZE)
        size *= VOL_REF / max(vol, VOL_FLOOR)
        size *= clamp(1.0 - DD_SIZE_SLOPE * max(0.0, total_dd - 0.01),
                      DD_SIZE_FLOOR, 1.0)
        size = int(round(size))
        size = int(clamp(size, SIZE_MIN, SIZE_MAX))
        if budget_spent:
            size = min(size, BUDGET_SPENT_CAP)

        room = MAX_EXPOSURE - expo * 100.0
        if size > room:
            size = int(room)

        avail = self.btc - self.pending_buy_spend()
        if eq * size // 100 > 0.98 * avail:
            if avail <= 0:
                return hold
            size = int((0.98 * avail * 100) // eq)

        if size < SIZE_MIN:
            return hold

        spend = eq * size // 100
        if spend <= 0:
            return hold
        self.pending.append(
            {"asset": asset, "kind": "buy", "spend": spend, "qty": 0}
        )
        self.positions[asset] = {
            "entry_price": last,
            "entry_step": step,
            "peak_close": None,
            "pyramided": False,
            "filled": False,
        }
        self.streak[asset] = 0
        return {"action": "buy", "pct": size}


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            data = json.loads(line)
            asset = str(data["asset"])
            open_px = int(str(data["open"]))
            close_px = int(str(data["close"]))
            action = bot.on_candle(asset, open_px, close_px)
        except Exception:
            action = {"action": "hold"}
        out.write(json.dumps(action) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
