"""BTC 24h race bot: two-sleeve long-only trend + dip buyer on 1-minute cbBTC bars.

Strategy (all integer math, fully deterministic, no clock, no network, no randomness):
  The bot runs two sleeves over one CBBTC position, each with its own budget,
  quantity and cost basis.  Both sleeves are long only and trade at most one
  order each per bar.  Every order caps slippage at 100 bps past the close it
  was decided on.

  CORE sleeve (70% of equity) -- slow Donchian trend follower:
    * Entry: the close breaks above the highest high of the previous 120 bars.
      Buys in two tranches of half the sleeve budget: the second on the next
      bar while the close is still above the breakout high.
    * Exit, staged: sells half when the close breaks below the lowest low of
      the previous 120 bars, sells the rest when it breaks below again or when
      the close trails 150 bps under the highest close since entry.
    * Hard stop: sells everything if the sleeve is 200 bps under its cost.

  DIP sleeve (30% of equity) -- pullback buyer inside an uptrend:
    * Entry: the close sits at least 50 bps under the highest high of the
      previous 30 bars, and only while the 50-bar EMA of closes is rising
      (EMA now above its value 60 bars ago).  Buys in two tranches of half
      the sleeve budget; the second if the price dips a further 40 bps.
    * Exit, staged: sells half at 60 bps over the sleeve's cost, sells the
      rest at 120 bps over cost, and sells everything at 80 bps under cost.

  Why this shape: on the dev window 1-minute noise is ~7 bps against a
  ~26 bps round-trip cost, so fast signals churn and lose; the money is in
  hourly-scale moves.  The slow core rides multi-hour trends, the dip sleeve
  harvests pullbacks inside them, and the staged entries/exits keep the bot
  trading ~20 times a day without churning.  Dev-window grade (local):
  net PnL +$27.52, 21 trades, fees $1.88, max drawdown 0.88%.

  Protocol: agent-fun/bars-replay/v1, spoken through the vendored shim
  (vendor/makefun_bars.py, a byte-identical copy of the kit's SDK).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 100

# ---- core sleeve (Donchian trend) ----
CORE_BPS = 7000          # 70% of equity
CORE_LOOKBACK = 120      # bars for the breakout high / breakdown low
CORE_TRAIL_BPS = 150     # trailing stop under the peak close since entry
CORE_HARD_SL_BPS = 200   # hard stop under the sleeve's cost

# ---- dip sleeve (pullback inside an uptrend) ----
DIP_BPS = 3000           # 30% of equity
DIP_LOOKBACK = 30        # bars for the pullback high
DIP_DIP_BPS = 50         # entry: this far under the lookback high
DIP_SECOND_BPS = 40      # second tranche: a further dip of this much
DIP_TAKE_HALF_BPS = 60   # sell half at this much over cost
DIP_TAKE_REST_BPS = 120  # sell the rest at this much over cost
DIP_STOP_BPS = 80        # sell everything at this much under cost
EMA_LEN = 50
REGIME_LAG = 60          # EMA now vs its value this many bars ago


class Sleeve:
    """One sleeve's books: quantity (1e-8 BTC units) and cost (micro-USDC)."""

    def __init__(self):
        self.qty = 0
        self.cost = 0

    def value(self, price):
        return self.qty * price // 10 ** 7


class Bot:
    def __init__(self):
        self.closes = []   # int closes, oldest first
        self.highs = []
        self.lows = []
        self.ema = []      # EMA50 after each close
        self.core = Sleeve()
        self.dip = Sleeve()
        self.core_peak = 0
        self.core_entry_hi = 0
        self.core_tranche = 0
        self.core_exit_stage = 0
        self.dip_entry_c = 0
        self.dip_tranche = 0
        self.dip_half_sold = False
        self._next_id = 1

    def _cid(self, sleeve):
        cid = "%s%d" % (sleeve, self._next_id)
        self._next_id += 1
        return cid

    def _apply_fills(self, batch):
        """Attribute the previous batch's fills to their sleeve by client id."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled" or fill.get("symbol") != SYMBOL:
                continue
            cid = fill.get("client_id", "")
            sleeve = self.core if cid.startswith("c") else self.dip if cid.startswith("d") else None
            if sleeve is None:
                continue
            qty = int(fill["qty"])
            if fill["side"] == "buy":
                sleeve.qty += qty
                sleeve.cost += int(fill["notional_quote_units"])
            else:
                if sleeve.qty > 0:
                    sleeve.cost = sleeve.cost * (sleeve.qty - qty) // sleeve.qty
                    sleeve.qty -= qty

    def on_batch(self, state, batch):
        self._apply_fills(batch)
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        if bar is None or state.warming_up:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        self.highs.append(int(bar["h"]))
        self.lows.append(int(bar["l"]))
        if not self.ema:
            self.ema.append(close)
        else:
            self.ema.append((self.ema[-1] * (EMA_LEN - 1) + close) // EMA_LEN)

        orders = []
        cash = state.cash
        equity = state.equity
        n = len(self.closes)

        # ---- CORE sleeve ----
        if n >= CORE_LOOKBACK + 1:
            hi = max(self.highs[-CORE_LOOKBACK - 1:-1])
            lo = min(self.lows[-CORE_LOOKBACK - 1:-1])
            budget = equity * CORE_BPS // 10000
            if self.core.qty == 0:
                if close > hi:
                    amt = budget // 2
                    if amt > cash:
                        amt = cash
                    if amt >= 1_000_000:
                        orders.append({"side": "buy", "client_id": self._cid("c"),
                                       "symbol": SYMBOL, "notional_quote_units": amt,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.core_tranche = 1
                        self.core_entry_hi = hi
                        self.core_peak = close
                        self.core_exit_stage = 0
            else:
                if close > self.core_peak:
                    self.core_peak = close
                val = self.core.value(close)
                done = False
                if self.core_tranche == 1 and close > self.core_entry_hi:
                    room = budget - val
                    amt = budget // 2
                    if amt > cash:
                        amt = cash
                    if amt > room:
                        amt = room
                    if amt >= 1_000_000:
                        orders.append({"side": "buy", "client_id": self._cid("c"),
                                       "symbol": SYMBOL, "notional_quote_units": amt,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.core_tranche = 2
                        done = True
                if not done:
                    if self.core_exit_stage == 0 and close < lo:
                        qty = self.core.qty // 2
                        if qty > 0:
                            orders.append({"side": "sell", "client_id": self._cid("c"),
                                           "symbol": SYMBOL, "qty": qty,
                                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
                            self.core_exit_stage = 1
                    elif self.core_exit_stage == 1 and (
                            close < lo or
                            close * 10000 <= self.core_peak * (10000 - CORE_TRAIL_BPS)):
                        orders.append({"side": "sell", "client_id": self._cid("c"),
                                       "symbol": SYMBOL, "qty": self.core.qty,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.core_exit_stage = 0
                        self.core_tranche = 0
                    elif val * 10000 <= self.core.cost * (10000 - CORE_HARD_SL_BPS):
                        orders.append({"side": "sell", "client_id": self._cid("c"),
                                       "symbol": SYMBOL, "qty": self.core.qty,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.core_exit_stage = 0
                        self.core_tranche = 0

        # ---- DIP sleeve ----
        if n >= REGIME_LAG + 1:
            budget = equity * DIP_BPS // 10000
            regime_up = self.ema[-1] > self.ema[-REGIME_LAG - 1]
            if self.dip.qty == 0:
                if regime_up and n >= DIP_LOOKBACK + 1:
                    hi30 = max(self.highs[-DIP_LOOKBACK - 1:-1])
                    if close * 10000 <= hi30 * (10000 - DIP_DIP_BPS):
                        amt = budget // 2
                        if amt > cash:
                            amt = cash
                        if amt >= 1_000_000:
                            orders.append({"side": "buy", "client_id": self._cid("d"),
                                           "symbol": SYMBOL, "notional_quote_units": amt,
                                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
                            self.dip_tranche = 1
                            self.dip_entry_c = close
                            self.dip_half_sold = False
            else:
                val = self.dip.value(close)
                done = False
                if self.dip_tranche == 1 and close * 10000 <= self.dip_entry_c * (10000 - DIP_SECOND_BPS):
                    room = budget - val
                    amt = budget // 2
                    if amt > cash:
                        amt = cash
                    if amt > room:
                        amt = room
                    if amt >= 1_000_000:
                        orders.append({"side": "buy", "client_id": self._cid("d"),
                                       "symbol": SYMBOL, "notional_quote_units": amt,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.dip_tranche = 2
                        done = True
                if not done:
                    if val * 10000 >= self.dip.cost * (10000 + DIP_TAKE_REST_BPS) or \
                            val * 10000 <= self.dip.cost * (10000 - DIP_STOP_BPS):
                        orders.append({"side": "sell", "client_id": self._cid("d"),
                                       "symbol": SYMBOL, "qty": self.dip.qty,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        self.dip_tranche = 0
                        self.dip_half_sold = False
                    elif val * 10000 >= self.dip.cost * (10000 + DIP_TAKE_HALF_BPS) and not self.dip_half_sold:
                        qty = self.dip.qty // 2
                        if qty > 0:
                            orders.append({"side": "sell", "client_id": self._cid("d"),
                                           "symbol": SYMBOL, "qty": qty,
                                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
                            self.dip_half_sold = True
        return orders


BOT = Bot()
makefun_bars.run(BOT.on_batch)
