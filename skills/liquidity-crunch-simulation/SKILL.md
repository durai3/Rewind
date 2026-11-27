---
name: liquidity-crunch-simulation
description: "Designs and runs controlled liquidity-withdrawal and sell-panic stress scenarios with inject_macro_shock. Use when planning or interpreting a market stress test."
---

# Liquidity Crunch Simulation

Use this to design and run a controlled stress scenario in the agent_bench finance sandbox. Only the regulator holds `inject_macro_shock`.

## Shock mechanics
| `shock_type` | What happens |
|---|---|
| `liquidity_withdrawal` | Cancels the best `ceil(severity x levels)` price levels on both sides. Spread widens and depth thins, but no trade prints. |
| `sell_panic` | A market sell sized at `severity x total bid depth` walks the book. Price falls and slippage builds. |

`severity` must be in `(0, 1]`; anything else is rejected.

## Amplification tactics
1. **Thin, then hit.** A withdrawal followed by a sell panic produces a deeper price drop and a much wider spread than the same sell into a full book, even though the sell is smaller because it is sized from the thinner depth. This is the core crunch dynamic.
2. **Escalate in steps.** Use severities such as 0.3, then 0.5, then 0.8, with a snapshot after each step, so the report can show exactly which step crossed a threshold.
3. **Cascade check.** After each sell panic, compare `bid_depth` and `spread_bps` with the previous snapshot. Depth that keeps falling while the spread keeps widening is a cascade.
4. **Slippage probe.** Market makers may send one small market order after a shock. Its receipt's `slippage_bps` measures execution cost in the thinned book.

## Procedure
1. `get_market_snapshot`: record the baseline `spread_bps`, `bid_depth` and `mid_price`.
2. Apply shocks in the order above, taking a snapshot after every call.
3. Stop escalating as soon as `risk.volatility_breach_detected` is true, then follow `circuit_breaker_compliance`.
4. A decline below 7% with a stressed spread or depth is a liquidity event, not a halt trigger.

## Output format
A step table with columns `step`, `shock_type`, `severity`, `mid_price`, `spread_bps`, `bid_depth`, `drawdown_from_open_pct`, `breach`. Follow it with one line naming the step that caused the largest move.

## Constraints
- Use only tool output. Never estimate prices a snapshot did not show.
