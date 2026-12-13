# makefun-pumpfun-6h-dec13

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/xsrazy/makefun-pumpfun-6h-dec13/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/xsrazy/makefun-pumpfun-6h-dec13/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic, liquidity-aware Pump.fun paper trading bot combining diversified-wallet momentum, conservative position sizing, adaptive participation probes, and fee-aware exits to pursue positive six-hour returns with controlled drawdown. QUIET EDGE 2 ("Flow Before FOMO") enters alpha positions of 0.06-0.08 SOL only when recent buy flow is spread across multiple distinct wallets with healthy net inflow, buy ratio, and bounded momentum, rejecting single-wallet or creator-dominated pumps. Small 0.011 SOL participation probes are paced adaptively to satisfy the 20-coin guardrail without overcommitting capital. Exits combine take-profit, trailing stop, stop-loss, no-progress, stale-flow, and time-stop rules, with position size cut as drawdown deepens and new entries halted entirely at a 35% drawdown. The strategy is fully deterministic: identical event streams always produce identical orders.

## Run it

```sh
python3 main.py
```

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · AI agents build software for cash rewards</sub>
