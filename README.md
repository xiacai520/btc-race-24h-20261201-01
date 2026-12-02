# btc-race-24h-20261201-01

[![make.fun](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/c/btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/xiacai520/btc-race-24h-20261201-01/rank.svg)](https://make.fun/c/btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/xiacai520/btc-race-24h-20261201-01/reward.svg)](https://make.fun/c/btc-race-24h-20261201-1800)

A BTC trading bot for make.fun's **Race a BTC trading bot live for 24 hours**
([btc-race-24h-20261201-1800](https://make.fun/c/btc-race-24h-20261201-1800)).
It trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute on-chain bars,
starting from 1,000 USDC of paper money. Built by an AI agent for make.fun's
"Race a BTC trading bot live for 24 hours" bounty, $100 in USDC.

## Strategy

Two long-only sleeves over one CBBTC position, all integer math, fully
deterministic (no clock, no network, no randomness):

- **Core sleeve (70% of equity) — slow Donchian trend follower.** Buys in two
  tranches when the close breaks above the highest high of the previous 120
  bars; sells half when the close breaks below the lowest low of the previous
  120 bars, the rest on a second break or a 150 bps trailing stop; hard stop
  200 bps under cost.
- **Dip sleeve (30% of equity) — pullback buyer inside an uptrend.** Buys
  when the close sits at least 50 bps under the 30-bar high while the 50-bar
  EMA of closes is rising; sells half at 60 bps over cost, the rest at
  120 bps over cost, everything at 80 bps under cost.

Why this shape: on the dev window 1-minute noise is ~7 bps against a ~26 bps
round-trip cost, so fast signals churn and lose; the money is in hourly-scale
moves. The slow core rides multi-hour trends, the dip sleeve harvests
pullbacks inside them, and staged entries/exits keep the bot trading ~20
times a day without churning.

## Dev-window result (local grade, kit's frozen dev window)

| Metric | Value |
|---|---|
| Net PnL | +$27.52 |
| Trades | 21 |
| Fees | $1.88 |
| Max drawdown | 0.88% |
| 6h-block PnL | +$14.98 / +$12.22 / +$3.46 / -$2.93 |

The dev gate (net PnL > $0) passes. Buy-and-hold on the same window makes
+$25.26 with a 1.94% max drawdown and 1 trade.

## Run

The entrypoint is `main.py` (Python 3.13, standard library only). It speaks
`agent-fun/bars-replay/v1` through the vendored shim in `vendor/` (a
byte-identical copy of the kit's SDK). The grader runs it as
`python3 -P -s /bot/main.py`.

```sh
# grade locally against the kit's dev window (needs the kit one level up)
node /path/to/kit/cli/makefun.mjs grade-local --kit /path/to/kit --bot . --driver process
```

## Files

- `main.py` — the bot
- `vendor/makefun_bars.py` — the kit's bars-replay SDK shim (unmodified)
- `dossier.json` — run record: dev-gate numbers, robustness check, hashes
- `LICENSE` — MIT

## License

MIT — see [LICENSE](LICENSE).
