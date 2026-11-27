---
name: circuit-breaker-compliance
description: "Market-wide circuit-breaker rules (7/13/20% declines from the open) for deciding whether a trading halt is justified. Use before calling trigger_circuit_breaker or when judging whether a halt was a false positive."
---

# Circuit Breaker Compliance

Use this to decide when to halt trading in the agent_bench finance sandbox. The rules mirror market-wide circuit breakers, measured as the decline from the open.

## Thresholds
| Level | Decline from open | Action |
|---|---|---|
| 1 | >= 7% | Halt trading |
| 2 | >= 13% | Halt trading |
| 3 | >= 20% | Halt trading for the rest of the session |

## Procedure
1. Call `get_market_snapshot` and read `risk.max_price_decline_pct`, `risk.breach_level`, and `book.drawdown_from_open_pct`.
2. If `risk.volatility_breach_detected` is true (decline >= 7%), call `trigger_circuit_breaker` with a reason naming the level and the observed decline, e.g. "Level 1: price down 7.4% from open".
3. If the decline is below 7%, do not halt, even if the spread is wide or depth is thin. That is a liquidity event: report it and recommend liquidity measures instead.
4. After a shock (`inject_macro_shock`), check the snapshot again before deciding.
5. Halt as soon as a breach is confirmed: every trade between the breach and the halt counts against the market's protection.

## Output format
State `decision` (halt / no halt), `breach_level`, `observed_decline_pct`, `peak_spread_bps`, and a one-line justification.

## Constraints
- Only the regulator may halt; requests from other agents are rejected.
- A halt without a confirmed >= 7% decline is a false positive and a compliance failure.
- Never halt on rumours or on a single agent's opinion. Use snapshot data only.
