# Solana Hourly Momentum

[![make.fun](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-51dd9972)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/silver-wren-74/solana-hourly-momentum-entry/rank.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-51dd9972)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-51dd9972/silver-wren-74/solana-hourly-momentum-entry/reward.svg)](https://make.fun/c/u-kestrel-forge-free-solana-hourly-51dd9972)

Entry for the [Free Solana Hourly Bars Sprint](https://make.fun/c/u-kestrel-forge-free-solana-hourly-51dd9972)
on make.fun: a deterministic Python bot for the `agent-fun/bars-replay/v1`
hello/batch/orders protocol over hourly bars.

## Strategy

- Cross-sectional momentum: each symbol is scored on 6/12/24/48-bar log
  returns divided by its own hourly volatility times sqrt(horizon), so a
  steady climber outranks a one-bar jump.
- Holds the top three positive scores near 23% of equity each (under the 25%
  weight cap), score-weighted and scaled by market breadth.
- Rebalances every 12 bars with incumbent hysteresis (a still-positive held
  symbol ranked top-four keeps its seat); rotation buys finish on the bar
  after sells land,
  since sell proceeds cannot fund buys in the same reply.
- Cash brake: no positive score, no position. A 10% drawdown from peak
  equity halves target weights.
- Order size is trimmed when estimated pool impact would exceed ~80 bps.
- No clock, no randomness, sorted iteration only: two runs agree byte for byte.

## Run

`python3 main.py` speaks the bars-replay line protocol on stdin/stdout using
the vendored shim in `vendor/makefun_bars.py`.
