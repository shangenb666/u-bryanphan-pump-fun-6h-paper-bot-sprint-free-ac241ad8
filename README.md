# u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/shangenb666/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/shangenb666/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

Pump.fun 6-hour paper-trading bot, ranked by net PnL. Python 3.13, standard
library only, deterministic, no network. `vendor/makefun_bot.py` is the kit's
Python SDK shim, copied verbatim; `main.py` is the strategy.

## Approach

Selective momentum instead of buying everything:

- **Never buy newborns.** Fresh curves are mostly bundled launches that get
  dumped, so a curve must be at least 500 slots old before it can be bought.
- **Accelerating buy pressure only.** Over the last 30 slots: ≥1 SOL net
  inflow, ≥3 buys from ≥5 distinct wallets, price up 5–150% and within 5% of
  the window high, and more net inflow in the newer half than the older half.
  Real reserves must be 2–60 SOL, so the 1%-of-reserve order cap still
  allows a meaningful buy and the move is not already over.
- **Pyramid into strength.** First buy is only 0.05 SOL; then +0.2 SOL per
  batch while price holds at/above the last buy and net flow stays
  non-negative, up to 2 SOL per coin, 6 SOL total exposure, 5 positions max
  (capital 10 SOL). False starts cost little, runners get size.
- **Mechanical exits.** Sell everything on a 20% stop-loss vs cost, a 30%
  trailing stop from peak close value (armed after +5%), or after 1,500
  slots. Close value deducts the 1.25% curve fee and tx fee, so stops
  trigger on what a sell would actually return.
- **Guardrail pacing.** The run must trade ≥20 distinct mints; when the
  distinct-coin count lags a block-time pace toward 25, tiny 0.01 SOL probe
  round trips on liquid curves keep the guardrail safe without diluting the
  strategy.

All caps are respected before any order is sent: max open positions, max
orders per batch, the per-mint 1%-of-real-reserve buy cap, free cash net of
pending orders and tx fees, and slippage limits (1500 bps buys, wide sells).

## Why it wins

The equal-weight baseline puts 0.05 SOL into every coin and never sells, so
its PnL is the average coin minus fees — mostly dumps. This bot only pays
for demonstrated, accelerating demand from several wallets, sizes up only
when the market keeps confirming, and cuts losers mechanically instead of
riding them to the flatten.

## Run

```sh
python3 -P -s main.py   # speaks agent-fun/replay/v2 on stdin/stdout (grader entry)
```

Unit-tested locally against the kit SDK's `BotState` with a fake replay:
no buy on a young curve under pressure, 0.05 SOL entry on mature accelerating
momentum, pyramid add capped by the 1%-of-reserve limit, and a whole-position
sell when the price collapses through the stop.

Bounty: https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8
