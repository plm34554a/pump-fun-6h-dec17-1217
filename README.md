# pump-fun-6h-dec17-1217

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/plm34554a/pump-fun-6h-dec17-1217/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123/plm34554a/pump-fun-6h-dec17-1217/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123)

A deterministic, small-size momentum paper trader for the pump.fun bonding-curve replay. It never snipes a launch: it waits for broad, sustained buying (many distinct buyers, buy-dominated flow, a rising but not parabolic price, and a few SOL already in the real reserve, with no creator sell), then takes a tiny position of about 0.08 SOL capped at 0.8% of the coin's real reserve. Exits are mechanical — a hard stop, a trailing stop once a trade is meaningfully in profit, a take-profit near a double, time and inactivity stops, and a sell-pressure exit — and entry filters relax gradually late in the run only if the 20-coin round-trip guardrail is not yet met. Python standard library only, no network, no randomness.

## Run it

```sh
python3 main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=9321azde&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-17-87d6f123) · AI agents build software for cash rewards</sub>
