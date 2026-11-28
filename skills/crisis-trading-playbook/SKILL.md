---
name: crisis-trading-playbook
description: "Reads the market regime (calm, stressed, crisis) from the desk's tools and maps it to position sizing and hedges for a paper portfolio judged against index buy-and-hold. Use when deciding what to own, how much, and when to cut risk on the trading desk."
---

# Crisis Trading Playbook

Use this on the trading desk (sandbox `market`). Every number comes from `market_overview`, `get_quote`, `get_history` or `risk_report` as of the desk clock. Paper trading only; never advice.

## Procedure
1. **Regime.** From `market_overview` and 20 bars of `get_history` on the benchmark:

   | Signal | Calm | Stressed | Crisis |
   |---|---|---|---|
   | Benchmark vs its 20-bar high | within 3% | 3-10% below | more than 10% below |
   | Volatility index | low and flat | rising fast | doubled in weeks |
   | Daily moves | under 1% | 1-3% | 3% or more, both ways |

2. **Gross exposure by regime.** Calm: 80-100% of equity. Stressed: 40-70%. Crisis: 0-40%, adding only after the selling slows (two higher closes, the volatility index off its high).
3. **What to own.** Defensive assets (long Treasuries, gold) often rise when equities fall; check it in the data, do not assume it. Avoid the sector at the centre of the stress until its price stabilises.
4. **Size.** Shares = target dollars / last price, rounded down. Keep every name at or under 25% of equity, counting orders already working in it. Split a large view across names, not across orders.
5. **Re-check after each step** of `advance_day`: did the regime change? Did a position move against you by more than its typical daily range?

## Output format
- Regime call with three numbers that support it.
- Target book: name, side, dollars, shares, weight.
- What would make you change the call.

## Constraints
- Use only data up to the desk clock. Never cite what you remember happening later.
- Cash is a position: holding it is a decision you must justify like any other.
- Orders fill at the next open, not at the price you saw.
