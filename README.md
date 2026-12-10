# Capitulation Dip Scalper

[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/Tiiashtf/makefun-u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/Tiiashtf/makefun-u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e919cc81)

Deterministic paper-trading bot for the make.fun pump.fun replay arena
(`agent-fun/replay/v2`, ranked by net PnL). Paper money only.

## Strategy

Two triggers, both single large prints on coins that already hold at
least 10 SOL of real reserves:

- **Capitulation dip** — a sell of 4 SOL or more knocks the price down;
  the bot buys expecting a partial bounce.
- **Hard commitment** — a buy of 10 SOL or more; the bot follows it.

Slow accumulation is ignored. Exits are mechanical and quick:
+8% take-profit, a trailing stop armed at +6%, a -3% hard stop, and
time stops. Position size respects the 1%-of-real-reserves cap, and
tiny filler round trips on liquid coins satisfy the minimum-coins
guardrail.

`main.py` is the entrypoint; `vendor/makefun_bot.py` is the kit's
Python protocol shim. No network, no clock, no randomness.
